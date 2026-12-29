# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The function exit nodes of the PET graph are part of the optimization graph."""

from types import SimpleNamespace
from typing import Any

import networkx as nx  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.Dependency import Dependency
from discopop_explorer.classes.PEGraph.FunctionNode import FunctionNode
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_library.discopop_optimizer.PETParser.PETParser import PETParser
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.utilities.MOGUtilities import add_child_edge, get_successors
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at


def _parse_main() -> PETParser:
    """The graph of a main function with the CUs 1:2 and 1:3, which both lead to its exit node 1:4."""
    g = nx.MultiDiGraph()
    function = FunctionNode(NodeID("1:1"))
    function.name = "main"
    g.add_node(function.id, data=function)
    for cu_id in (NodeID("1:2"), NodeID("1:3")):
        cu = CUNode(cu_id)
        cu.name = "cu"
        cu.instructions_count = 1
        cu.start_line = cu.end_line = 1
        g.add_node(cu_id, data=cu)
        g.add_edge(function.id, cu_id, data=Dependency(EdgeType.CHILD))
    pet = PEGraphX(g, [], pos={})
    pet.enforce_single_function_exit_node()
    system = SimpleNamespace(get_host_device_id=lambda: 0)
    experiment: Any = SimpleNamespace(detection_result=SimpleNamespace(pet=pet), get_system=lambda: system)
    parser = PETParser(experiment)

    parser._PETParser__add_cu_nodes()  # type: ignore[attr-defined]
    parser._PETParser__add_function_exit_nodes()  # type: ignore[attr-defined]
    parser._PETParser__add_pet_successor_edges()  # type: ignore[attr-defined]
    return parser


def test_successor_edges_lead_to_the_function_exit_node() -> None:
    parser = _parse_main()

    exit_id = NodeID("1:4")
    exit_node = parser.cu_id_to_graph_node_id[exit_id]
    assert data_at(parser.graph, exit_node).original_cu_id == exit_id
    for cu_id in (NodeID("1:2"), NodeID("1:3")):
        assert get_successors(parser.graph, parser.cu_id_to_graph_node_id[cu_id]) == [exit_node]


def test_the_function_return_is_positioned_at_a_cu_not_at_the_exit_node() -> None:
    parser = _parse_main()
    root_id = parser.get_new_node_id()
    parser.graph.add_node(root_id, data=FunctionRoot(root_id, parser.experiment, NodeID("1:1"), "main"))
    add_child_edge(parser.graph, root_id, parser.cu_id_to_graph_node_id[NodeID("1:2")])

    parser._PETParser__add_function_return_node()  # type: ignore[attr-defined]

    exit_node = parser.cu_id_to_graph_node_id[NodeID("1:4")]
    [return_node] = get_successors(parser.graph, exit_node)
    assert data_at(parser.graph, return_node).original_cu_id in (NodeID("1:2"), NodeID("1:3"))
