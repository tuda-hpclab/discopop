# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Shared pytest fixtures of the optimizer.

- shared_state (automatic): Experiment keeps its state in class attributes, which all instances share. Every test gets
  empty ones.
- explored_program: the .discopop directory of a small program, as left behind by the explorer of the checkout
- optimize: runs the optimizer on such a directory and returns its experiment
- experiment: an experiment without a program, for optimization graphs built by hand
- program: such a graph with two loops and a function call
- add_option: imports a suggestion into such a graph
"""

import itertools
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

import networkx as nx  # type: ignore
import pytest
from sympy import Integer  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.Dependency import Dependency
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_library.discopop_optimizer import optimizer
from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.classes.nodes.Workload import Workload
from discopop_library.discopop_optimizer.classes.system.System import System
from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration
from discopop_library.discopop_optimizer.optimization.symbolic_evaluation import SymbolicEvaluator
from discopop_library.discopop_optimizer.suggestions.importers import do_all, reduction
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    add_child_edge,
    add_successor_edge,
    get_all_loop_nodes,
)

_TESTDATA = Path(__file__).parent / "testdata"


@pytest.fixture(autouse=True)
def shared_state(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Returns the function which empties the shared state, as a new process does."""

    def clear() -> None:
        monkeypatch.setattr(Experiment, "free_symbols", set())
        monkeypatch.setattr(Experiment, "sorted_free_symbols", [])
        for name in ("substitutions", "free_symbol_ranges", "free_symbol_distributions", "suggested_values"):
            monkeypatch.setattr(Experiment, name, {})

    clear()
    return clear


@pytest.fixture
def make_arguments() -> Callable[..., OptimizerArguments]:
    """The default arguments of the command line, with the given ones replaced."""

    def make(**arguments: Any) -> OptimizerArguments:
        defaults: Dict[str, Any] = {
            "log_level": "WARNING",
            "write_log": False,
            "verbose": False,
            "interactive": False,
            "interactive_export": "None",
            "doall_microbench_file": "None",
            "reduction_microbench_file": "None",
            "allow_nested_parallelism": False,
            "plot": False,
            "system_configuration_path": "optimizer/system_configuration.json",
            "calibrate": False,
            "check_called_function_for_nested_parallelism": True,
            "profiling": False,
            "pruning_level": 0,
            "optimization_level": 0,
            "optimization_level_2_parameters": None,
            "single_suggestions": False,
            "pin_function_calls_to_host": False,
        }
        return OptimizerArguments(**{**defaults, **arguments})

    return make


@pytest.fixture(scope="session")
def _explored_program(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Runs the explorer of the checkout on stored profiler data. A stored result of the explorer would not notice
    when the explorer changes how it describes its suggestions.

    testdata/profiled_program.json holds the program and the files of .discopop/profiler which the explorer needs
    (all but ast_dump.json, DP_* and the directories), as lists of lines. To renew it, compile code.cpp with
    discopop_cxx and run it."""
    root = tmp_path_factory.mktemp("explored") / "program"
    for name, lines in json.loads((_TESTDATA / "profiled_program.json").read_text()).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")
    dot_discopop = root / ".discopop"
    (dot_discopop / "FileMapping.txt").write_text("1\t" + str(root / "code.cpp") + "\n")
    environment = {k: v for k, v in os.environ.items() if k not in ("DOT_DISCOPOP", "DP_PROJECT_ROOT_DIR")}
    environment.update(PYTHONPATH=os.pathsep.join(p for p in sys.path if p), HOME=str(root.parent))
    # the explorer starts the patch generator, the virtual environment is not necessarily activated
    environment["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), environment.get("PATH", "")])
    result = subprocess.run(
        [sys.executable, "-m", "discopop_explorer", "--enable-patterns", "doall,reduction"],
        cwd=dot_discopop,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return dot_discopop


@pytest.fixture
def explored_program(_explored_program: Path, tmp_path: Path) -> Path:
    """A copy of the .discopop directory of testdata/profiled_program.json after the explorer has run.

    Line 6: do-all, its only content is the loop in line 7 (both in fill). Line 7: do-all. Line 13: reduction (in sum).
    Line 19: do-all, line 22: neither of them (both in main, which calls fill and sum)."""
    return Path(shutil.copytree(_explored_program, tmp_path / ".discopop"))


@pytest.fixture
def microbench_file(tmp_path: Path) -> str:
    """Results of the microbenchmarks for up to 16 threads. A unit of workload takes 0.002 us, and the overhead is
    12 us + 0.0005 us * workload * iterations for do-all loops, twice as much for reductions."""
    measurements: Dict[str, Any] = {}
    for bench_type, factor in (("DOALL", 1), ("FOR", 2)):
        times: Dict[str, List[Any]] = {"Reference time in us": [], "Test time in us": [], "Overhead time in us": []}
        for point in itertools.product((2, 4, 8, 12, 16), (2, 8, 32, 128, 512, 2048), (8, 32, 128, 512, 2048, 8192)):
            sequential = 0.002 * point[1] * point[2]
            overhead = factor * (12 + 0.0005 * point[1] * point[2])
            for metric, time in zip(times, (sequential, sequential / point[0] + overhead, overhead)):
                times[metric].append({"point": point, "values": [time] * 3})
        measurements[bench_type] = times
    path = tmp_path / "microbench.json"
    path.write_text(json.dumps({"measurements": measurements, "parameters": ["Threads", "Workload", "Iterations"]}))
    return str(path)


@pytest.fixture
def optimize(
    monkeypatch: pytest.MonkeyPatch, make_arguments: Callable[..., OptimizerArguments]
) -> Callable[..., Experiment]:
    """optimize(directory, **arguments) runs the optimizer in the .discopop directory."""

    def run(directory: Path, **arguments: Any) -> Experiment:
        experiments: List[Experiment] = []

        def make_evaluator(experiment: Experiment, evaluator_arguments: OptimizerArguments) -> Any:
            experiments.append(experiment)
            return SymbolicEvaluator(experiment, evaluator_arguments)

        with monkeypatch.context() as context:
            context.chdir(directory)
            context.setenv("OMP_NUM_THREADS", "16")  # otherwise, new configurations depend on the machine
            context.setattr(optimizer, "SymbolicEvaluator", make_evaluator)
            optimizer.run_passive_optimizer(make_arguments(**arguments))
        return experiments[0]

    return run


@pytest.fixture
def experiment(tmp_path: Path, make_arguments: Callable[..., OptimizerArguments]) -> Experiment:
    """An empty optimization graph for the default system, i.e. the CPU 0. The PET graph holds no calls,
    the entry node of a loop 1:<n> is 9:<n>."""
    path = str(tmp_path / "system_configuration.json")
    generate_default_system_configuration(path)
    arguments = make_arguments(system_configuration_path=path)

    def node_at(node_id: NodeID) -> Any:
        entry_id = NodeID("9:" + node_id.split(":")[1])
        return SimpleNamespace(id=node_id, get_entry_node=lambda _: SimpleNamespace(id=entry_id))

    detection_result: Any = SimpleNamespace(
        pet=SimpleNamespace(g=nx.MultiDiGraph(), node_at=node_at),
        patterns=SimpleNamespace(do_all=[], reduction=[], optimizer_output=[]),
    )
    result = Experiment({}, System(arguments), detection_result, "", arguments, {})
    result.optimization_graph = nx.DiGraph()
    result.next_free_node_id = 1000
    return result


@pytest.fixture
def add_option() -> Callable[..., int]:
    """add_option(experiment, node_id, kind, **clauses) imports a do-all or reduction suggestion for this node of the
    PET graph (a loop or its entry node) and returns the new node."""

    def add(experiment: Experiment, node_id: str, kind: str = "do_all", **clauses: Any) -> int:
        pattern_id = 100 + len(experiment.suggestion_to_node_ids_dict)
        suggestion: Any = SimpleNamespace(node_id=NodeID(node_id), pattern_id=pattern_id, **{"shared": [], **clauses})
        importer: Any = do_all if kind == "do_all" else reduction
        importer.import_suggestion(
            experiment.optimization_graph,
            suggestion,
            experiment.get_next_free_node_id,
            experiment,
            set(get_all_loop_nodes(experiment.optimization_graph)),
        )
        [option] = experiment.suggestion_to_node_ids_dict[pattern_id]
        return option

    return add


@pytest.fixture
def program(experiment: Experiment) -> Experiment:
    """main (0): the workload 1 (10 instructions), the loop 2 (8 iterations of the workload 5 with 20 instructions),
    the loop 3 (4 iterations of the workload 6 with 7 instructions) and the workload 4 (30 instructions), which calls
    helper (10): the workload 11 (40 instructions)."""
    graph = experiment.optimization_graph
    calls = experiment.detection_result.pet.g
    for node_id, name in ((0, "main"), (10, "helper")):
        graph.add_node(node_id, data=FunctionRoot(node_id, experiment, NodeID("1:" + str(node_id)), name))
    for node_id, instructions in ((1, 10), (4, 30), (5, 20), (6, 7), (11, 40)):
        cu_id = NodeID("1:" + str(node_id))
        graph.add_node(node_id, data=Workload(node_id, experiment, cu_id, Integer(0), Integer(instructions)))
        calls.add_node(cu_id)
    for node_id, iterations in ((2, 8), (3, 4)):
        position = "1:" + str(node_id)
        graph.add_node(node_id, data=Loop(node_id, experiment, NodeID(position), 1, iterations, position))
    calls.add_edge(NodeID("1:4"), NodeID("1:10"), data=Dependency(EdgeType.CALLSNODE))
    for parent, child in ((0, 1), (2, 5), (3, 6), (10, 11)):
        add_child_edge(graph, parent, child)
    for source, target in ((1, 2), (2, 3), (3, 4)):
        add_successor_edge(graph, source, target)
    return experiment


@pytest.fixture(autouse=True)
def user_system_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The system of the user is stored in a temporary file, never in the home directory."""
    from discopop_library.discopop_optimizer.classes.system import system_store

    path = tmp_path / "home" / "system.json"
    monkeypatch.setattr(system_store, "user_path", lambda: str(path))
    return path
