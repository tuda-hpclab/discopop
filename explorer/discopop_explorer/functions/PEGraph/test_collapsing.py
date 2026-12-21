# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The collapsing of cold regions: the hotspot classes of the nodes and the iteration, with a stand-in collapse."""

import logging
from typing import Any, List

import pytest

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_explorer.enums.NodeType import NodeType
from discopop_explorer.functions.PEGraph import collapsing
from discopop_explorer.functions.PEGraph.collapsing import assign_hotspot_types, at_least, collapse_cold_regions
from discopop_explorer.pattern_detectors.task_hotspots import HotspotInformation
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType

# f() { cu_a; for (line 10, MAYBE) { cu_b; for (line 11, no entry) { cu_c } } for (line 20, NO) { cu_d } }
# g() { cu_e }  (no entry);  the file of a function's node id (0) is not the file of its code (2)
F, CU_A, LOOP, CU_B, INNER, CU_C, COLD, CU_D, G, CU_E, DUMMY = (
    NodeID(i) for i in ("0:1", "2:1", "2:2", "2:3", "2:4", "2:5", "2:6", "2:7", "0:2", "2:8", "2:9")
)
HOTSPOTS: HotspotInformation = {
    HotspotType.YES: [(2, 1, HotspotNodeType.FUNCTION, "f", 1.0)],
    HotspotType.MAYBE: [(2, 10, HotspotNodeType.LOOP, "loop", 0.5)],
    HotspotType.NO: [(2, 20, HotspotNodeType.LOOP, "loop", 0.1)],
}


@pytest.fixture  # type: ignore[misc]
def pet(make_node: Any, build_pet_graph: Any) -> PEGraphX:
    nodes = [
        make_node(F, NodeType.FUNC, name="f", start_line=1, end_line=30),
        make_node(CU_A, start_line=2),
        make_node(LOOP, NodeType.LOOP, name="loop", start_line=10, end_line=15),
        make_node(CU_B, start_line=10),
        make_node(INNER, NodeType.LOOP, name="loop", start_line=11, end_line=12),
        make_node(CU_C, start_line=12),
        make_node(COLD, NodeType.LOOP, name="loop", start_line=20, end_line=22),
        make_node(CU_D, start_line=21),
        make_node(G, NodeType.FUNC, name="g", start_line=40, end_line=45),
        make_node(CU_E, start_line=41),
        make_node(DUMMY, NodeType.DUMMY),
    ]
    children = [(F, CU_A), (F, LOOP), (LOOP, CU_B), (LOOP, INNER), (INNER, CU_C), (F, COLD), (COLD, CU_D), (G, CU_E)]
    return build_pet_graph(nodes, [(a, b, EdgeType.CHILD) for a, b in children])  # type: ignore[no-any-return]


def test_every_node_gets_the_class_of_the_innermost_region_with_an_entry(pet: PEGraphX) -> None:
    assign_hotspot_types(pet, HOTSPOTS)
    classes = {node_id: pet.node_at(node_id).hotspot_type for node_id in pet.g.nodes}
    assert classes[F] == classes[CU_A] == HotspotType.YES  # f matched by the file of its CUs
    assert classes[LOOP] == classes[CU_B] == HotspotType.MAYBE
    assert classes[INNER] == classes[CU_C] == HotspotType.MAYBE  # no entry: the class of the enclosing loop
    assert classes[COLD] == classes[CU_D] == HotspotType.NO  # not monotone: NO inside YES
    assert classes[G] is None and classes[CU_E] is None  # no entry is not NO
    assert classes[DUMMY] is None


def _stand_in(monkeypatch: Any, candidates: List[NodeID], remove: bool = True) -> None:
    """Selects the candidates in turn (into F) and removes each with its children."""
    queue = list(candidates)
    monkeypatch.setattr(collapsing, "select_next_collapse", lambda pet, until: (queue.pop(0), F) if queue else None)

    def apply(pet: PEGraphX, node: NodeID, into: NodeID) -> List[NodeID]:
        removed = [node] + list(pet.g.successors(node)) if remove else []
        pet.g.remove_nodes_from(removed)
        return removed

    monkeypatch.setattr(collapsing, "apply_collapse", apply)


def _cells(row: str) -> List[str]:
    return [cell.strip() for cell in row.split("|")]


def _separators(row: str) -> List[int]:
    return [i for i, char in enumerate(row) if char == "|"]


def test_without_a_candidate_nothing_changes(pet: PEGraphX, caplog: Any) -> None:
    caplog.set_level(logging.INFO, logger="Explorer")
    assign_hotspot_types(pet, HOTSPOTS)
    assert collapse_cold_regions(pet) == 0
    until, header, before, after = caplog.messages
    assert until == "collapsing until MAYBE"
    assert _cells(header) == [
        "step",
        "removed",
        "nodes     CUs   loops   funcs dummies",
        "CU YES CU MAYBE    CU NO  CU none",
    ]
    assert _cells(before) == ["before", "", "11       5       3       2       1", "1        2        1        1"]
    assert _cells(after)[0] == "after" and _cells(after)[1:] == _cells(before)[1:]


def test_numbers_are_info_and_targets_debug_in_columns(pet: PEGraphX, monkeypatch: Any, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG, logger="Explorer")
    assign_hotspot_types(pet, HOTSPOTS)
    _stand_in(monkeypatch, [COLD, CU_E])
    assert collapse_cold_regions(pet) == 2
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]

    target_header, first, second = debug
    assert all(_separators(row)[:2] == _separators(target_header)[:2] for row in (first, second))
    assert _cells(first) == [
        "1",
        "LoopNode     2:6        2:20-22         NO    -> FunctionNode 0:1        0:1-30          YES",
        "loop -> f",
    ]
    assert _cells(second)[1].startswith("CUNode       2:8        2:41-41         none  -> FunctionNode")

    _, numbers_header, before, step_1, step_2, after = info
    assert all(_separators(row) == _separators(numbers_header) for row in (before, step_1, step_2, after))
    assert _cells(step_1)[:3] == ["1", "2", "9       4       2       2       1"]
    assert _cells(step_2)[:3] == ["2", "1", "8       3       2       2       1"]
    assert _cells(after)[2] == _cells(step_2)[2]


def test_max_steps_and_a_step_removing_nothing_stop_the_collapsing(pet: PEGraphX, monkeypatch: Any) -> None:
    _stand_in(monkeypatch, [COLD, CU_E])
    assert collapse_cold_regions(pet, max_steps=1) == 1
    _stand_in(monkeypatch, [CU_E, CU_E], remove=False)
    assert collapse_cold_regions(pet) == 1


def test_at_least_follows_the_hotness() -> None:
    assert at_least(HotspotType.YES, HotspotType.MAYBE) and at_least(HotspotType.MAYBE, HotspotType.MAYBE)
    assert not at_least(HotspotType.NO, HotspotType.MAYBE) and not at_least(HotspotType.MAYBE, HotspotType.YES)
    assert at_least(HotspotType.NO, HotspotType.NO) and not at_least(None, HotspotType.NO)


def test_the_selection_gets_the_hotspot_type_to_collapse_until(pet: PEGraphX, monkeypatch: Any) -> None:
    seen: List[HotspotType] = []
    monkeypatch.setattr(collapsing, "select_next_collapse", lambda pet, until: seen.append(until))
    collapse_cold_regions(pet, HotspotType.YES)
    collapse_cold_regions(pet)
    assert seen == [HotspotType.YES, HotspotType.MAYBE]
