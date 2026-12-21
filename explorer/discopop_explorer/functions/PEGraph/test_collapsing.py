# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The frame of the collapsing of cold regions: hotness lookup and the iteration, with a stand-in collapse."""

from typing import Any, List

import pytest

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_explorer.enums.NodeType import NodeType
from discopop_explorer.functions.PEGraph import collapsing
from discopop_explorer.functions.PEGraph.collapsing import HotnessIndex, collapse_cold_regions
from discopop_explorer.pattern_detectors.task_hotspots import HotspotInformation
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType

# the file of a function's node id (0) is not the file of its code (2)
FUNCTION, CU_A, LOOP, CU_B, OTHER_LOOP = (NodeID(i) for i in ("0:1", "2:1", "2:2", "2:3", "2:4"))
HOTSPOTS: HotspotInformation = {
    HotspotType.NO: [(2, 1, HotspotNodeType.FUNCTION, "f", 1.0)],
    HotspotType.YES: [(2, 10, HotspotNodeType.LOOP, "loop", 0.5)],
}


@pytest.fixture  # type: ignore[misc]
def pet(make_node: Any, build_pet_graph: Any) -> PEGraphX:
    """f() { cu_a; for (line 10) { cu_b } for (line 20) {} }, parent_function_id not set yet"""
    nodes = [
        make_node(FUNCTION, NodeType.FUNC, name="f", start_line=1, end_line=30),
        make_node(CU_A, start_line=2),
        make_node(LOOP, NodeType.LOOP, name="loop", start_line=10, end_line=12),
        make_node(CU_B, start_line=11),
        make_node(OTHER_LOOP, NodeType.LOOP, name="loop", start_line=20, end_line=22),
    ]
    children = [(FUNCTION, CU_A), (FUNCTION, LOOP), (FUNCTION, OTHER_LOOP), (LOOP, CU_B)]
    return build_pet_graph(nodes, [(a, b, EdgeType.CHILD) for a, b in children])  # type: ignore[no-any-return]


def test_hotness_of_functions_loops_and_cus(pet: PEGraphX) -> None:
    hotness = HotnessIndex(pet, HOTSPOTS)
    assert hotness.hotness(pet.node_at(FUNCTION)) == HotspotType.NO  # matched by the file of its CUs
    assert hotness.hotness(pet.node_at(LOOP)) == HotspotType.YES
    assert hotness.hotness(pet.node_at(CU_B)) == HotspotType.NO  # the class of its function
    assert hotness.hotness(pet.node_at(OTHER_LOOP)) is None  # no entry is not NO


def _stand_in(monkeypatch: Any, candidates: List[NodeID], remove: bool = True) -> None:
    """Selects the candidates in turn (into FUNCTION) and removes each with its children."""
    queue = list(candidates)
    monkeypatch.setattr(
        collapsing, "select_next_collapse", lambda pet, hotness: (queue.pop(0), FUNCTION) if queue else None
    )

    def apply(pet: PEGraphX, hotness: HotnessIndex, node: NodeID, into: NodeID) -> List[NodeID]:
        removed = [node] + list(pet.g.successors(node)) if remove else []
        pet.g.remove_nodes_from(removed)
        return removed

    monkeypatch.setattr(collapsing, "apply_collapse", apply)


def test_without_a_candidate_nothing_changes(pet: PEGraphX, capsys: Any) -> None:
    assert collapse_cold_regions(pet, HOTSPOTS) == 0
    out = capsys.readouterr().out
    assert (
        "PET before collapsing: 5 nodes (CUNode 2, FunctionNode 1, LoopNode 2); CUs by class: YES 0, MAYBE 0, NO 2"
        in out
    )
    assert "PET after 0 collapse step(s): 5 nodes" in out


def test_every_step_is_printed(pet: PEGraphX, monkeypatch: Any, capsys: Any) -> None:
    _stand_in(monkeypatch, [LOOP, OTHER_LOOP])
    assert collapse_cold_regions(pet, HOTSPOTS) == 2
    out = capsys.readouterr().out
    assert (
        "[step 1] LoopNode 2:2 loop [2:10-12] (YES) -> FunctionNode 0:1 f [0:1-30] (NO): removed 2 node(s), 3 left"
        in out
    )
    assert "[step 2] LoopNode 2:4 loop [2:20-22] (none) -> FunctionNode 0:1 f" in out
    assert "PET after 2 collapse step(s): 2 nodes" in out


def test_max_steps_and_a_step_removing_nothing_stop_the_collapsing(pet: PEGraphX, monkeypatch: Any) -> None:
    _stand_in(monkeypatch, [LOOP, OTHER_LOOP])
    assert collapse_cold_regions(pet, HOTSPOTS, max_steps=1) == 1
    _stand_in(monkeypatch, [OTHER_LOOP, OTHER_LOOP], remove=False)
    assert collapse_cold_regions(pet, HOTSPOTS) == 1


def test_without_hotspots_nothing_is_collapsed(pet: PEGraphX, monkeypatch: Any) -> None:
    _stand_in(monkeypatch, [LOOP])
    assert collapse_cold_regions(pet, {}) == 0
    assert pet.g.number_of_nodes() == 5
