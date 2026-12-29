# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The function exit nodes of the PET graph are part of the optimization graph."""

from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set, Tuple

import networkx as nx  # type: ignore
import pytest

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.Dependency import Dependency
from discopop_explorer.classes.PEGraph.FunctionNode import FunctionNode
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType
from discopop_library.discopop_optimizer.PETParser.PETParser import PETParser
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.utilities.MOGUtilities import add_child_edge, get_children, get_successors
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


# id of the function: name, file, called functions. The prefix of an id is not the file of the function.
PROGRAM: Dict[str, Tuple[str, Optional[int], List[str]]] = {
    "1:1": ("main", 4, ["1:3", "1:9"]),
    "1:3": ("caller", 4, ["2:5"]),
    "2:5": ("hot", 7, []),
    "1:7": ("static", 1, []),
    "1:9": ("static", 2, []),
    "1:11": ("copy", None, []),
    "2:11": ("copy", None, []),
}


def _relevant_functions(hotspots: List[Tuple[int, str]]) -> Set[str]:
    """Returns the functions whose loops are considered if the functions (file, name) are hot."""
    g = nx.MultiDiGraph()
    for function_id, (name, file_id, _) in PROGRAM.items():
        function = FunctionNode(NodeID(function_id))
        function.name = name
        function.source_file_id = file_id
        cu = CUNode(NodeID(function_id + "0"))
        cu.name = "cu"
        g.add_node(function.id, data=function)
        g.add_node(cu.id, data=cu)
    for function_id, (_, _, called) in PROGRAM.items():
        for target in called:
            g.add_edge(NodeID(function_id + "0"), NodeID(target), data=Dependency(EdgeType.CALLSNODE))
    entries = [(file_id, 1, HotspotNodeType.FUNCTION, name, 1.0) for file_id, name in hotspots]
    experiment: Any = SimpleNamespace(
        detection_result=SimpleNamespace(pet=PEGraphX(g, [], pos={})),
        get_system=lambda: SimpleNamespace(get_host_device_id=lambda: 0),
        hotspot_functions={HotspotType.YES: entries} if entries else {},
        hotspot_function_node_ids=[],
    )
    parser = PETParser(experiment)
    roots: Dict[int, str] = dict()
    for function_id, (name, _, _) in PROGRAM.items():
        root, body = parser.get_new_node_id(), parser.get_new_node_id()
        parser.graph.add_node(root, data=FunctionRoot(root, experiment, NodeID(function_id), name))
        parser.graph.add_node(body, data=SimpleNamespace(original_cu_id=NodeID(function_id + "0")))
        add_child_edge(parser.graph, root, body)
        roots[root] = function_id

    parser._PETParser__identify_hotspot_functions()  # type: ignore[attr-defined]

    # the bodies contribute to the costs, hence they are kept
    assert all(get_children(parser.graph, root) for root in roots)
    return {roots[root] for root in experiment.hotspot_function_node_ids}


@pytest.mark.parametrize(
    "hotspots, expected",
    [
        ([], set()),
        # the callers are relevant, even though they are not hot
        ([(7, "hot")], {"1:1", "1:3", "2:5"}),
        # functions with the same name are distinguished by their file
        ([(1, "static")], {"1:7"}),
        # all instances of a function, if the file is unknown
        ([(3, "copy")], {"1:11", "2:11"}),
    ],
)
def test_hot_functions_and_their_callers_are_relevant(hotspots: List[Tuple[int, str]], expected: Set[str]) -> None:
    assert _relevant_functions(hotspots) == expected


def test_unknown_hot_functions_are_reported() -> None:
    with pytest.warns(UserWarning, match="1 of 2 hot functions .* Missing: removed"):
        assert _relevant_functions([(7, "hot"), (7, "removed")]) == {"1:1", "1:3", "2:5"}


def test_hotspot_data_of_another_program_is_ignored() -> None:
    with pytest.warns(UserWarning, match="is ignored"):
        assert _relevant_functions([(7, "removed")]) == set()
