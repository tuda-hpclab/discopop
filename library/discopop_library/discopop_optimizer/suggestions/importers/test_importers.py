# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""A suggestion becomes an alternative version of its loop."""

from types import SimpleNamespace
from typing import Any, Callable, List, Tuple

import pytest
from sympy import Integer, Symbol  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.classes.system.system_utils import DEFAULT_START_UP_DELAYS
from discopop_library.discopop_optimizer.suggestions.importers.main import import_suggestions
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    get_children,
    get_out_mutex_edges,
    get_parents,
    get_predecessors,
    get_successors,
)
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at

AddOption = Callable[..., int]


def _neighbours(experiment: Experiment, node_id: int) -> List[List[int]]:
    graph = experiment.optimization_graph
    return [get(graph, node_id) for get in (get_predecessors, get_successors, get_children, get_parents)]


@pytest.mark.parametrize("kind", ["do_all", "reduction"])
@pytest.mark.parametrize("named_by", ["1:2", "9:2"])
def test_the_option_replaces_its_loop_only(
    program: Experiment, add_option: AddOption, kind: str, named_by: str
) -> None:
    graph = program.optimization_graph

    option = add_option(program, named_by, kind)

    assert _neighbours(program, option) == _neighbours(program, 2) == [[1], [3], [5], [0]]
    assert get_out_mutex_edges(graph, 2) == [option] and get_out_mutex_edges(graph, option) == [2]
    loop, original = data_at(graph, option), data_at(graph, 2)
    assert isinstance(loop, Loop) and isinstance(original, Loop)
    assert (loop.node_id, loop.suggestion_type, loop.device_id) == (option, kind, 0)
    assert loop.execute_in_parallel and not loop.represents_sequential_version()
    assert (loop.original_cu_id, loop.iterations_symbol) == (original.cu_id, original.iterations_symbol)
    # the original loop and the other loop are as before
    assert original.represents_sequential_version() and not original.execute_in_parallel
    assert get_out_mutex_edges(graph, 3) == [] and program.node_id_to_suggestion_dict == {option: 100}


def test_all_options_of_a_loop_exclude_each_other(program: Experiment, add_option: AddOption) -> None:
    versions = {2, add_option(program, "1:2"), add_option(program, "1:2", "reduction")}
    add_option(program, "1:3")

    for version in versions:
        assert set(get_out_mutex_edges(program.optimization_graph, version)) == versions - {version}


def test_a_suggestion_for_an_unknown_loop_changes_nothing(program: Experiment, add_option: AddOption) -> None:
    nodes = set(program.optimization_graph.nodes)

    with pytest.raises(KeyError):
        add_option(program, "1:77")

    assert set(program.optimization_graph.nodes) == nodes


@pytest.mark.parametrize("kind, delay", [("do_all", 20), ("reduction", 40)])
def test_the_costs_of_an_option(program: Experiment, add_option: AddOption, kind: str, delay: int) -> None:
    """The speedup of the default CPU is 9.5, starting a parallel loop takes 20 us and with a reduction 40 us."""
    option: Any = data_at(program.optimization_graph, add_option(program, "1:2", kind))

    assert float(option.cost_multiplier.parallelizable_costs) == pytest.approx(1 / 9.5)
    overhead = option.overhead.sequential_costs
    assert float(program.substitutions.get(overhead, overhead)) == delay


@pytest.mark.parametrize("kind", ["do_all", "do_all with shared variables", "reduction"])
def test_the_measured_overhead_depends_on_the_loop(program: Experiment, add_option: AddOption, kind: str) -> None:
    system, arguments = program.get_system(), program.arguments
    cpu = system.get_device(0)
    # different factors, to recognize the model
    models = {"do_all": 2, "do_all with shared variables": 3, "reduction": 5}
    iterations, threads, workload = Symbol("iterations"), Symbol("threads"), Symbol("workload")
    system.set_device_doall_overhead_model(cpu, 2 * iterations + threads + 0 * workload, arguments)
    system.set_device_doall_shared_overhead_model(cpu, 3 * iterations + threads, arguments)
    system.set_reduction_overhead_model(cpu, 5 * iterations + threads, arguments)

    clauses = {"shared": ["a"]} if "shared" in kind else {}
    option: Any = data_at(program.optimization_graph, add_option(program, "1:2", kind.split()[0], **clauses))

    overhead = option.overhead.sequential_costs
    overhead = program.substitutions.get(overhead, overhead).xreplace({option.iterations_symbol: Integer(8)})
    delay = DEFAULT_START_UP_DELAYS["reduction" if kind == "reduction" else "doall"]
    assert float(overhead) == models[kind] * 8 + 16 + delay


@pytest.mark.parametrize("types", [("do_all",), ("reduction",), ("do_all", "reduction")])
def test_do_all_and_reduction_suggestions_are_imported(program: Experiment, types: Tuple[str, ...]) -> None:
    patterns: Any = program.detection_result.patterns
    for index, kind in enumerate(types):
        getattr(patterns, kind).append(
            SimpleNamespace(node_id=NodeID("1:" + str(2 + index)), pattern_id=index, shared=[])
        )

    graph = import_suggestions(program)

    options = [data_at(graph, node) for [node] in program.suggestion_to_node_ids_dict.values()]
    assert [option.suggestion_type for option in options] == list(types)
