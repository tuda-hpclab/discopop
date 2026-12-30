# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The search for nested parallelism follows the calls of a parallel loop, and only these."""

from types import SimpleNamespace
from typing import Any, List

import networkx as nx  # type: ignore
import pytest
from sympy import Integer  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.Dependency import Dependency
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_library.discopop_optimizer.classes.edges.RequirementEdge import RequirementEdge
from discopop_library.discopop_optimizer.classes.nodes.ContextSnapshot import ContextSnapshot
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.classes.nodes.Workload import Workload
from discopop_library.discopop_optimizer.optimization.validation import check_configuration_validity
from discopop_library.discopop_optimizer.utilities.MOGUtilities import add_child_edge, add_successor_edge

OUTER, SNAPSHOT, CALL, CALLER, CALLEE, INNER, INNER_SEQUENTIAL = 1, 2, 3, 10, 20, 21, 22


def _experiment() -> Any:
    """main (1:1) calls caller (1:10). Its parallel loop OUTER holds a node without a CU and the CU 1:3, which calls
    callee (1:20). That function holds the loop INNER, which is parallel, and INNER_SEQUENTIAL, which is not."""
    calls = nx.MultiDiGraph()
    for source, target in (("1:1", "1:10"), ("1:3", "1:20")):
        calls.add_edge(NodeID(source), NodeID(target), data=Dependency(EdgeType.CALLSNODE))
    graph = nx.DiGraph()
    system = SimpleNamespace(get_host_device_id=lambda: 0)
    experiment: Any = SimpleNamespace(
        optimization_graph=graph,
        detection_result=SimpleNamespace(pet=SimpleNamespace(g=calls)),
        node_id_to_suggestion_dict={},
        get_system=lambda: system,
    )
    for node_id, cu_id in ((OUTER, "1:11"), (CALL, "1:3"), (INNER, "1:21"), (INNER_SEQUENTIAL, "1:22")):
        node = Workload(node_id, experiment, NodeID(cu_id), Integer(0), Integer(0))
        if node_id in (OUTER, INNER):
            node.suggestion = SimpleNamespace()  # type: ignore[assignment]
        graph.add_node(node_id, data=node)
    graph.add_node(SNAPSHOT, data=ContextSnapshot(SNAPSHOT, experiment))
    graph.add_node(CALLER, data=FunctionRoot(CALLER, experiment, NodeID("1:10"), "caller"))
    graph.add_node(CALLEE, data=FunctionRoot(CALLEE, experiment, NodeID("1:20"), "callee"))
    add_child_edge(graph, CALLER, OUTER)
    add_child_edge(graph, OUTER, SNAPSHOT)
    add_successor_edge(graph, SNAPSHOT, CALL)
    return experiment


@pytest.mark.parametrize(
    "callee_loop, check_calls, valid",
    [(INNER, True, False), (INNER, False, True), (INNER_SEQUENTIAL, True, True)],
)
def test_nested_parallelism_in_called_functions(callee_loop: int, check_calls: bool, valid: bool) -> None:
    experiment = _experiment()
    add_child_edge(experiment.optimization_graph, CALLEE, callee_loop)
    arguments: Any = SimpleNamespace(
        allow_nested_parallelism=False, check_called_function_for_nested_parallelism=check_calls
    )
    configuration: List[int] = [OUTER, callee_loop]

    assert check_configuration_validity(experiment, arguments, configuration) is valid


COPY_1, COPY_1_PARALLEL, COPY_1_COLLAPSED, COPY_2, COPY_2_PARALLEL, SHARED_INNER, SHARED_INNER_COLLAPSED = range(30, 37)


@pytest.mark.parametrize(
    "configuration, valid",
    [
        ([COPY_1, COPY_2, SHARED_INNER], True),
        ([COPY_1_PARALLEL, COPY_2, SHARED_INNER], True),
        # a single loop of the source code would get two pragmas
        ([COPY_1_PARALLEL, COPY_2_PARALLEL, SHARED_INNER], False),
        # the inner loop would have a single iteration for the copy which is not collapsed
        ([COPY_1_COLLAPSED, COPY_2, SHARED_INNER_COLLAPSED], False),
        ([COPY_1_COLLAPSED, SHARED_INNER_COLLAPSED], True),
        ([COPY_1_COLLAPSED, SHARED_INNER], False),
    ],
)
def test_copies_of_a_loop(configuration: List[int], valid: bool) -> None:
    """The graph holds two copies of an outer loop, as two paths lead to it. They share the inner loop."""
    graph = nx.DiGraph()
    experiment: Any = SimpleNamespace(
        optimization_graph=graph,
        node_id_to_suggestion_dict={},
        register_free_symbol=lambda *_, **__: None,
        substitutions={},
        get_system=lambda: SimpleNamespace(get_host_device_id=lambda: 0),
    )
    inner_loops = (SHARED_INNER, SHARED_INNER_COLLAPSED)
    for node_id in range(COPY_1, SHARED_INNER_COLLAPSED + 1):
        node = Loop(node_id, experiment, NodeID("1:31" if node_id in inner_loops else "1:30"), 1, 1, "1:1")
        if node_id in (COPY_1_PARALLEL, COPY_1_COLLAPSED, COPY_2_PARALLEL):
            node.suggestion = SimpleNamespace()  # type: ignore[assignment]
        graph.add_node(node_id, data=node)
    for outer in range(COPY_1, SHARED_INNER):
        for inner in inner_loops:
            add_child_edge(graph, outer, inner)
    graph.add_edge(COPY_1_COLLAPSED, SHARED_INNER_COLLAPSED, data=RequirementEdge())
    graph.add_edge(SHARED_INNER_COLLAPSED, COPY_1_COLLAPSED, data=RequirementEdge())
    arguments: Any = SimpleNamespace(allow_nested_parallelism=True)

    assert check_configuration_validity(experiment, arguments, configuration) is valid
