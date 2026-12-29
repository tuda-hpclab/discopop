# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""A do-all loop is collapsed with the loop which is its only content."""

from itertools import count
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest
from sympy import Integer  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.Dependency import Dependency
from discopop_explorer.classes.PEGraph.LoopNode import LoopNode
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.classes.nodes.Workload import Workload
from discopop_library.discopop_optimizer.optimization.validation import check_configuration_validity
from discopop_library.discopop_optimizer.suggestions.optimizers import loop_collapse
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    add_child_edge,
    add_successor_edge,
    get_out_mutex_edges,
    get_requirements,
)
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at

AddOption = Callable[..., int]
OUTER, INNER, SECOND_INNER = 1, 2, 3
CLAUSES = ("first_private", "private", "last_private", "shared", "reduction")


class _DoAll(object):
    """Stands for DoAllInfo, which classifies the variables of the loop in the PET graph on its own."""

    def __init__(self, pet: Any, node: Any, **clauses: List[str]):
        self._node = node
        self.node_id = node.id
        self.pattern_id = next(self.ids)
        self.collapse_level = 1
        for clause in CLAUSES:
            setattr(self, clause, clauses.get(clause, ["classified anew"] if not clauses else []))

    ids = count(500)


class _OutputPattern(object):
    def __init__(self, node: Any, decisions: List[int], host_device_id: int, experiment: Experiment):
        self.decisions = decisions
        self.applied_patterns: List[int] = []

    def add_pattern(self, pattern_id: int, device_id: int, device_type: int) -> None:
        self.applied_patterns.append(pattern_id)


def _get_pet_nodes(
    second_loop: bool, before: Tuple[int, ...], after: Tuple[int, ...], statement_line: Optional[int]
) -> Dict[str, Any]:
    nodes: Dict[str, Any] = {}

    def add(node: Any, start_line: int, end_line: int) -> None:
        node.start_line, node.end_line = start_line, end_line
        node.get_entry_node = lambda _: None
        nodes[node.id] = node

    add(LoopNode(NodeID("1:" + str(OUTER))), 1, 9)
    add(LoopNode(NodeID("1:" + str(INNER))), 3, 4)
    add(LoopNode(NodeID("1:" + str(SECOND_INNER))), 6, 7)
    after_inner = statement_line is not None and statement_line > 4
    before_inner = statement_line is not None and statement_line < 3
    add(CUNode(NodeID("1:40")), 1, 1)
    add(CUNode(NodeID("1:41")), 2 if before_inner else 3, 3)
    add(CUNode(NodeID("1:42")), 1, 8 if after_inner else 1)
    for index in range(len(before) - 1):
        add(CUNode(NodeID("1:" + str(50 + index))), 2, 2)
    for index in range(len(after)):
        add(CUNode(NodeID("1:" + str(60 + index))), 8, 8)
    nodes["1:1"].children = [n for n in nodes if n != "1:1" and (second_loop or n != "1:3")]
    return nodes


@pytest.fixture
def build_nest(
    experiment: Experiment, add_option: AddOption, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Tuple[Experiment, List[int]]]:
    """build_nest(inner, before, after, second_loop, outer, statement_line): the outer loop (4 iterations, lines 1 to 9)
    holds the workloads `before`, the inner loop (6 iterations, lines 3 to 4) and the workloads `after`. Returns the
    options of the outer and inner loop.

    PET graph: the condition and increment of the outer loop (line 1), the initialization of the inner loop (line 3).
    A statement in statement_line shares its CU with the increment resp. the initialization, i.e. adds no node."""
    monkeypatch.setattr(loop_collapse, "DoAllInfo", _DoAll)
    monkeypatch.setattr(loop_collapse, "OptimizerOutputPattern", _OutputPattern)

    def build(
        inner: Tuple[str, ...] = ("do_all",),
        before: Tuple[int, ...] = (0,),
        after: Tuple[int, ...] = (),
        second_loop: bool = False,
        outer: str = "do_all",
        statement_line: Optional[int] = None,
    ) -> Tuple[Experiment, List[int]]:
        graph = experiment.optimization_graph
        graph.add_node(0, data=FunctionRoot(0, experiment, NodeID("1:0"), "main"))
        for loop, iterations in ((OUTER, 4), (INNER, 6), (SECOND_INNER, 6)):
            position = "1:" + str(loop)
            graph.add_node(loop, data=Loop(loop, experiment, NodeID(position), 1, iterations, position))
        add_child_edge(graph, 0, OUTER)
        path = list(range(10, 10 + len(before))) + [INNER] + ([SECOND_INNER] if second_loop else [])
        path += range(20, 20 + len(after))
        for node_id, instructions in zip([n for n in path if n >= 10] + [30, 31], before + after + (5, 5)):
            cu_id = NodeID("1:" + str(node_id))
            graph.add_node(node_id, data=Workload(node_id, experiment, cu_id, Integer(0), Integer(instructions)))
        add_child_edge(graph, OUTER, path[0])
        for source, target in zip(path, path[1:]):
            add_successor_edge(graph, source, target)
        pet: Any = experiment.detection_result.pet
        pet.node_at = _get_pet_nodes(second_loop, before, after, statement_line).__getitem__
        for child in pet.node_at("1:1").children:
            pet.g.add_edge("1:1", child, data=Dependency(EdgeType.CHILD))
        add_child_edge(graph, INNER, 30)
        add_child_edge(graph, SECOND_INNER, 31)
        options = [add_option(experiment, "1:1", outer)] + [add_option(experiment, "1:2", kind) for kind in inner]
        loop_collapse.collapse_loops(experiment)
        return experiment, options

    return build


BuildNest = Callable[..., Tuple[Experiment, List[int]]]


def _get_collapsed(experiment: Experiment) -> List[Tuple[int, int]]:
    """The collapsed loops, each with the version of the inner loop it requires."""
    graph = experiment.optimization_graph
    collapsed = [n for n in graph.nodes if isinstance(data_at(graph, n), Loop) and data_at(graph, n).suggestion]
    return [(n, get_requirements(graph, n)[0]) for n in collapsed if get_requirements(graph, n)]


def test_the_collapsed_loop_has_the_iterations_of_the_nest(build_nest: BuildNest) -> None:
    experiment, (outer, inner) = build_nest()

    [(collapsed, required)] = _get_collapsed(experiment)
    loop, required_loop = (data_at(experiment.optimization_graph, n) for n in (collapsed, required))
    assert isinstance(loop, Loop) and isinstance(required_loop, Loop)
    assert (loop.iterations, loop.collapse_level, loop.position) == (24, 2, "1:1")
    assert (required_loop.iterations, required_loop.position) == (1, "1:2")
    assert required_loop.represents_sequential_version()
    # both have symbols of their own, the ones of the original loops keep their values
    values = experiment.suggested_values
    originals = [data_at(experiment.optimization_graph, n) for n in (OUTER, INNER)]
    symbols = [node.iterations_symbol for node in (loop, required_loop, *originals) if isinstance(node, Loop)]
    assert [int(values[symbol]) for symbol in symbols] == [24, 1, 4, 6]


def test_the_collapsed_loop_and_the_single_iteration_need_each_other(build_nest: BuildNest) -> None:
    experiment, (outer, inner) = build_nest()

    [(collapsed, required)] = _get_collapsed(experiment)
    graph = experiment.optimization_graph
    assert get_requirements(graph, required) == [collapsed]
    assert required in get_out_mutex_edges(graph, INNER) and INNER in get_out_mutex_edges(graph, required)
    valid = [
        configuration
        for configuration in (
            [version, inner_version]
            for version in (OUTER, outer, collapsed)
            for inner_version in (INNER, inner, required)
        )
        if check_configuration_validity(experiment, experiment.arguments, configuration)
    ]
    # [outer, inner] would be nested parallelism
    assert valid == [[OUTER, INNER], [OUTER, inner], [outer, INNER], [collapsed, required]]


def test_the_collapsed_loop_is_registered_as_a_pattern(build_nest: BuildNest) -> None:
    experiment, _ = build_nest()

    [(collapsed, _)] = _get_collapsed(experiment)
    patterns: Any = experiment.detection_result.patterns
    [pattern], [output] = patterns.do_all, patterns.optimizer_output
    assert (pattern.collapse_level, pattern.device_id, pattern.applicable_pattern) == (2, 0, False)
    assert experiment.suggestion_to_node_ids_dict[pattern.pattern_id] == [collapsed]
    assert experiment.node_id_to_suggestion_dict[collapsed] == pattern.pattern_id
    assert (output.decisions, output.applied_patterns) == ([collapsed], [pattern.pattern_id])


def test_the_clauses_are_those_of_the_outer_loop(
    build_nest: BuildNest, experiment: Experiment, monkeypatch: pytest.MonkeyPatch
) -> None:
    clauses = {clause: [clause + " of the outer loop"] for clause in CLAUSES if clause != "reduction"}
    clauses["reduction"] = []
    collapse_loops = loop_collapse.collapse_loops

    def collapse(collapsed_experiment: Experiment) -> Any:
        graph = collapsed_experiment.optimization_graph
        for node in (data_at(graph, n) for n in graph.nodes):
            if node.suggestion is not None and node.original_cu_id == "1:1":
                suggestion: Any = _DoAll(
                    None, collapsed_experiment.detection_result.pet.node_at(NodeID("1:1")), **clauses
                )
                node.suggestion = suggestion
        return collapse_loops(collapsed_experiment)

    monkeypatch.setattr(loop_collapse, "collapse_loops", collapse)

    build_nest()

    [pattern] = experiment.detection_result.patterns.do_all
    assert {clause: getattr(pattern, clause) for clause in CLAUSES} == clauses


@pytest.mark.parametrize(
    "nest",
    [{"inner": ()}, {"outer": "reduction"}, {"second_loop": True}, {"before": (5, 5, 5)}]
    + [{"after": (5, 5, 5)}, {"statement_line": 2}, {"statement_line": 8}]
    + [{"inner": ("reduction",)}, {"inner": ("do_all", "reduction")}, {"inner": ("reduction", "do_all")}],
    ids=["inner loop is no do-all", "outer loop is a reduction", "two inner loops", "code before the inner loop"]
    + ["code after the inner loop", "one statement before the inner loop", "one statement after the inner loop"]
    + ["inner loop is a reduction", "inner loop is both", "inner loop is both, reduction first"],
)
def test_other_nests_are_not_collapsed(build_nest: BuildNest, nest: Any) -> None:
    experiment, _ = build_nest(**nest)

    assert _get_collapsed(experiment) == []
    assert experiment.detection_result.patterns.do_all == []
