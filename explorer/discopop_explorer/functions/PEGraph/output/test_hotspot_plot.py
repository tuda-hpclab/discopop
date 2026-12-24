# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The debugging plot of the PET with the hotspot classes."""

from pathlib import Path
from typing import Any

import pytest

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_explorer.enums.NodeType import NodeType
from discopop_explorer.functions.PEGraph.output.hotspot_plot import show_hotspots, tree_layout
from discopop_library.HostpotLoader.HotspotType import HotspotType

F, CU_A, LOOP, CU_B, CU_C, DUMMY = (NodeID(i) for i in ("0:1", "1:1", "1:2", "1:3", "1:4", "1:5"))


@pytest.fixture  # type: ignore[misc]
def pet(make_node: Any, build_pet_graph: Any) -> PEGraphX:
    """f() { cu_a (line 2); for (line 5) { cu_b (6); cu_c (7) } }, cu_b and cu_c listed in reverse order"""
    nodes = [
        make_node(F, NodeType.FUNC, name="f", start_line=1, hotspot_type=HotspotType.YES),
        make_node(CU_A, start_line=2, hotspot_type=HotspotType.YES),
        make_node(LOOP, NodeType.LOOP, name="loop", start_line=5, hotspot_type=HotspotType.NO),
        make_node(CU_C, start_line=7, hotspot_type=HotspotType.NO),
        make_node(CU_B, start_line=6, hotspot_type=HotspotType.NO),
        make_node(DUMMY, NodeType.DUMMY),
    ]
    edges = [(F, CU_A, EdgeType.CHILD), (F, LOOP, EdgeType.CHILD), (LOOP, CU_C, EdgeType.CHILD)]
    edges += [(LOOP, CU_B, EdgeType.CHILD), (CU_A, LOOP, EdgeType.SUCCESSOR), (CU_B, CU_C, EdgeType.DATA)]
    return build_pet_graph(nodes, edges)  # type: ignore[no-any-return]


def test_tree_layout_follows_the_child_edges_in_source_order(pet: PEGraphX) -> None:
    pos = tree_layout(pet)
    assert pos[CU_A] == (0.0, -1.0)
    assert pos[CU_B] == (1.0, -2.0) and pos[CU_C] == (2.0, -2.0)  # by line, not by edge order
    assert pos[LOOP] == (1.5, -1.0)  # above the middle of its children
    assert pos[F] == (0.75, 0.0)
    assert pos[DUMMY] == (3.0, 0.0)  # other roots after the functions


def test_tree_layout_of_a_subtree(pet: PEGraphX) -> None:
    assert set(tree_layout(pet, [LOOP])) == {LOOP, CU_B, CU_C}
    assert tree_layout(pet, LOOP) == tree_layout(pet, [LOOP])  # one node id


def test_tree_layout_of_several_subtrees_side_by_side(pet: PEGraphX) -> None:
    pos = tree_layout(pet, [LOOP, CU_A])
    assert pos[CU_B] == (0.0, -1.0) and pos[CU_C] == (1.0, -1.0) and pos[CU_A] == (2.0, 0.0)


def test_regions_only_keeps_functions_and_loops(pet: PEGraphX) -> None:
    pos = tree_layout(pet, regions_only=True)
    assert set(pos) == {F, LOOP}
    assert pos[LOOP] == (0.0, -1.0) and pos[F] == (0.0, 0.0)


def test_the_plot_is_written_to_a_file(pet: PEGraphX, tmp_path: Path) -> None:
    show_hotspots(pet, str(tmp_path / "pet.svg"), data_edges=True)
    svg = (tmp_path / "pet.svg").read_text()
    assert "lines 5-5" in svg and "MAYBE" in svg  # loops are labeled with their lines
