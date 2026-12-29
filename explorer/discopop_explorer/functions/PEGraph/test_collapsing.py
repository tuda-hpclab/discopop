# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The collapsing of cold regions: the hotspot classes of the nodes, the selection, the collapse and its log."""

import copy
import logging
from typing import Any, Dict, List, Tuple

import pytest

from discopop_explorer.aliases.LineID import LineID
from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.Dependency import Dependency
from discopop_explorer.classes.variable import Variable
from discopop_explorer.enums.DepType import DepType
from discopop_explorer.pattern_detectors.combined_gpu_patterns.classes.Aliases import VarName
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_explorer.enums.NodeType import NodeType
from discopop_explorer.functions.PEGraph.collapsing import (
    apply_collapse,
    assign_hotspot_types,
    at_least,
    _count,
    _fresh_id,
    _numbers,
    collapse_cold_regions,
    select_next_collapse,
)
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


def _cells(row: str) -> List[str]:
    return [cell.strip() for cell in row.split("|")]


def _separators(row: str) -> List[int]:
    return [i for i, char in enumerate(row) if char == "|"]


def test_without_a_candidate_nothing_changes(pet: PEGraphX, caplog: Any) -> None:
    caplog.set_level(logging.INFO, logger="Explorer")
    assign_hotspot_types(pet, HOTSPOTS)
    assert collapse_cold_regions(pet, HotspotType.NO, keep_unclassified=True) == 0
    until, header, before, after = caplog.messages
    assert until == "collapsing until NO, keeping unclassified code"
    assert _cells(header) == [
        "step",
        "removed",
        "nodes     CUs   loops   funcs dummies",
        "CU YES CU MAYBE    CU NO  CU none",
    ]
    assert _cells(before) == ["before", "", "11       5       3       2       1", "1        2        1        1"]
    assert _cells(after)[0] == "after" and _cells(after)[1:] == _cells(before)[1:]


def test_numbers_are_info_and_targets_debug_in_columns(pet: PEGraphX, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG, logger="Explorer")
    assign_hotspot_types(pet, HOTSPOTS)
    pet.node_at(F).hotspot_type = HotspotType.NO  # a cold loop is collapsed only in cold surroundings
    assert collapse_cold_regions(pet) == 2  # the cold loop (deepest first), then g (unclassified)
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]

    target_header, first, second = debug
    assert all(_separators(row)[:2] == _separators(target_header)[:2] for row in (first, second))
    assert _cells(first) == [
        "1",
        "LoopNode     2:6        2:20-22         NO    -> CUNode       2:10       2:20-22         NO",
        "2:6 2:7",
    ]
    assert _cells(second) == [
        "2",
        "FunctionNode 0:2        0:40-45         none  -> CUNode       2:11       2:41-41         none",
        "2:8",
    ]

    _, numbers_header, before, step_1, step_2, after = info
    assert all(_separators(row) == _separators(numbers_header) for row in (before, step_1, step_2, after))
    assert _cells(step_1)[:3] == ["1", "2", "10       5       2       2       1"]
    assert _cells(step_2)[:3] == ["2", "1", "10       5       2       2       1"]
    assert _cells(after)[2] == _cells(step_2)[2]


def test_max_steps_stops_the_collapsing(pet: PEGraphX) -> None:
    assign_hotspot_types(pet, HOTSPOTS)
    assert collapse_cold_regions(pet, max_steps=1) == 1
    assert G in pet.g  # not collapsed yet


def test_selection_is_innermost_first_and_a_hot_child_blocks_its_parent(pet: PEGraphX) -> None:
    assign_hotspot_types(pet, HOTSPOTS)
    pet.node_at(F).hotspot_type = HotspotType.MAYBE
    # until YES: INNER (deepest, MAYBE) first; LOOP waits until INNER is a leaf CU
    assert select_next_collapse(pet, HotspotType.YES) == INNER
    apply_collapse(pet, INNER)
    assert select_next_collapse(pet, HotspotType.YES) == LOOP
    # until MAYBE: LOOP and f are too hot, so is the cold loop's surrounding: g (unclassified) is left
    assert select_next_collapse(pet, HotspotType.MAYBE) == G
    # a hot child blocks its parent although the parent is cold
    pet.node_at(CU_E).hotspot_type = HotspotType.YES
    assert select_next_collapse(pet, HotspotType.YES, keep_unclassified=True) == LOOP
    apply_collapse(pet, LOOP)
    assert select_next_collapse(pet, HotspotType.YES, keep_unclassified=True) == COLD
    apply_collapse(pet, COLD)
    # f: cu_a kept its class YES; g: a hot child
    assert select_next_collapse(pet, HotspotType.YES, keep_unclassified=True) is None


def test_a_cold_loop_in_hot_surroundings_is_kept(pet: PEGraphX) -> None:
    assign_hotspot_types(pet, HOTSPOTS)  # f is YES: its cold loop stays, so does INNER in the MAYBE loop
    assert select_next_collapse(pet, HotspotType.MAYBE) == G
    assert select_next_collapse(pet, HotspotType.YES) == G
    pet.node_at(F).hotspot_type = HotspotType.NO
    assert select_next_collapse(pet, HotspotType.MAYBE) == COLD  # f is cold now (deepest first), LOOP still hot
    pet.node_at(F).hotspot_type = None
    assert select_next_collapse(pet, HotspotType.MAYBE, keep_unclassified=True) is None  # kept: unclassified f


def test_unclassified_code_is_collapsed_unless_kept(pet: PEGraphX) -> None:
    assign_hotspot_types(pet, HOTSPOTS)
    pet.node_at(COLD).hotspot_type = pet.node_at(CU_D).hotspot_type = HotspotType.MAYBE
    assert select_next_collapse(pet, HotspotType.MAYBE) == G
    assert select_next_collapse(pet, HotspotType.MAYBE, keep_unclassified=True) is None


def test_a_function_with_only_a_collapsed_cu_is_done(pet: PEGraphX) -> None:
    assign_hotspot_types(pet, HOTSPOTS)
    pet.node_at(COLD).hotspot_type = pet.node_at(CU_D).hotspot_type = HotspotType.MAYBE
    new, removed = apply_collapse(pet, G)
    assert removed == [CU_E] and [t for _, t in pet.g.out_edges(G)] == [new]
    assert select_next_collapse(pet, HotspotType.MAYBE) is None


# h() { cu_a; for { cu_b; cu_c } cu_d }  calls g in cu_c; the loop is collapsed
H, A, L, B, C, D, CALLEE = (NodeID(i) for i in ("1:1", "1:2", "1:3", "1:4", "1:5", "1:6", "1:9"))


def _dep(var: str, source_line: str, sink_line: str, dtype: DepType = DepType.RAW) -> Dependency:
    dep = Dependency(EdgeType.DATA)
    dep.dtype, dep.var_name = dtype, var
    dep.source_line, dep.sink_line = LineID(source_line), LineID(sink_line)
    return dep


@pytest.fixture  # type: ignore[misc]
def loop_pet(make_node: Any, build_pet_graph: Any) -> PEGraphX:
    nodes = [
        make_node(H, NodeType.FUNC, name="h", start_line=1, end_line=20),
        make_node(A, start_line=2, instruction_ids=[1], instructions_count=1),
        make_node(L, NodeType.LOOP, name="loop", start_line=3, end_line=8),
        make_node(
            B,
            start_line=4,
            instruction_ids=[3, 2],
            instructions_count=2,
            workload=5,
            local_vars=[Variable("int", VarName("i"), "1:3")],
            node_calls=[],
        ),
        make_node(
            C,
            start_line=5,
            end_line=7,
            instruction_ids=[4],
            instructions_count=1,
            workload=7,
            local_vars=[Variable("int", VarName("i"), "1:3"), Variable("int", VarName("x"), "1:5")],
            node_calls=[{"callee": "g"}],
            performs_file_io=True,
        ),
        make_node(D, start_line=9, instruction_ids=[5], instructions_count=1),
        make_node(CALLEE, NodeType.FUNC, name="g", start_line=30, end_line=31),
    ]
    edges = [
        (H, A, EdgeType.CHILD),
        (H, L, EdgeType.CHILD),
        (L, B, EdgeType.CHILD),
        (L, C, EdgeType.CHILD),
        (H, D, EdgeType.CHILD),
        (A, B, EdgeType.SUCCESSOR),
        (B, C, EdgeType.SUCCESSOR),
        (C, B, EdgeType.SUCCESSOR),
        (C, D, EdgeType.SUCCESSOR),
        (C, CALLEE, EdgeType.CALLSNODE),
        (C, B, _dep("x", "1:4", "1:5")),  # inside: becomes a self dependence
        (B, B, _dep("i", "1:4", "1:4")),  # inside, already a self dependence
        (D, B, _dep("y", "1:4", "1:9")),
        (D, C, _dep("y", "1:4", "1:9")),  # merged into one
        (D, C, _dep("z", "1:5", "1:9")),
        (B, A, _dep("w", "1:2", "1:4")),
    ]
    pet = build_pet_graph(nodes, edges)
    for node in nodes:
        node.hotspot_type = HotspotType.NO
    return pet  # type: ignore[no-any-return]


def _edges(pet: PEGraphX, etype: EdgeType) -> List[Any]:
    edges = [(s, t, d.var_name) for s, t, d in pet.g.edges(data="data") if d.etype == etype]
    edges.sort(key=lambda e: (_numeric(e[0]), _numeric(e[1]), e[2] or ""))
    return [(s, t, var) if etype == EdgeType.DATA else (s, t) for s, t, var in edges]


def _numeric(node_id: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in node_id.split(":"))


def test_a_collapsed_loop_becomes_one_cu_where_the_loop_hung(loop_pet: PEGraphX) -> None:
    assert select_next_collapse(loop_pet, HotspotType.MAYBE) == L
    new_id, removed = apply_collapse(loop_pet, L)
    assert new_id == NodeID("1:10") and removed == [L, B, C]
    new = loop_pet.node_at(new_id)
    assert isinstance(new, CUNode) and new.collapsed and sorted(new.collapsed_from) == [L, B, C]
    assert not loop_pet.node_at(A).collapsed
    assert loop_pet.collapsed_into == {L: new_id, B: new_id, C: new_id}
    assert (new.name, new.start_line, new.end_line, new.hotspot_type) == ("collapsed_loop", 3, 8, HotspotType.NO)
    assert new.instruction_ids == [2, 3, 4] and new.instructions_count == 3 and new.workload == 12
    assert [v.name for v in new.local_vars] == ["i", "x"] and new.performs_file_io
    assert new.node_calls == [{"callee": "g"}]

    assert _edges(loop_pet, EdgeType.CHILD) == [(H, A), (H, D), (H, new_id)]
    assert _edges(loop_pet, EdgeType.SUCCESSOR) == [(A, new_id), (new_id, D)]  # no self successor (back edge)
    assert _edges(loop_pet, EdgeType.CALLSNODE) == [(new_id, CALLEE)]
    assert _edges(loop_pet, EdgeType.DATA) == [
        (D, new_id, "y"),
        (D, new_id, "z"),
        (new_id, A, "w"),
        (new_id, new_id, "i"),
        (new_id, new_id, "x"),
    ]


def test_a_cold_loop_of_a_hot_function_is_kept(loop_pet: PEGraphX) -> None:
    loop_pet.node_at(H).hotspot_type = HotspotType.YES
    assert select_next_collapse(loop_pet, HotspotType.MAYBE) is None


def test_collapsed_cus_keep_the_variables_of_the_same_name_apart(loop_pet: PEGraphX) -> None:
    setattr(loop_pet.node_at(D), "local_vars", [Variable("int", VarName("i"), "1:9")])  # another i, after the loop
    apply_collapse(loop_pet, L)
    new_id, _ = apply_collapse(loop_pet, H)
    new = loop_pet.node_at(new_id)
    assert isinstance(new, CUNode)
    assert sorted((v.name, v.defLine) for v in new.local_vars) == [("i", "1:3"), ("i", "1:9"), ("x", "1:5")]


def test_cus_without_a_location_do_not_stretch_the_lines_of_a_collapsed_function(loop_pet: PEGraphX) -> None:
    d = loop_pet.node_at(D)
    d.start_line = d.end_line = 262143  # "16383:262143" in Data.xml
    a = loop_pet.node_at(A)
    a.start_line = 0  # compiler generated code
    apply_collapse(loop_pet, L)
    new = loop_pet.node_at(apply_collapse(loop_pet, H)[0])
    assert (new.start_line, new.end_line) == (2, 8)


def test_a_collapsed_function_keeps_its_node_with_one_cu(loop_pet: PEGraphX) -> None:
    apply_collapse(loop_pet, L)
    assert select_next_collapse(loop_pet, HotspotType.MAYBE) == H
    new_id, removed = apply_collapse(loop_pet, H)
    assert removed == [A, D, NodeID("1:10")]
    assert _edges(loop_pet, EdgeType.CHILD) == [(H, new_id)]
    assert _edges(loop_pet, EdgeType.SUCCESSOR) == []
    assert _edges(loop_pet, EdgeType.CALLSNODE) == [(new_id, CALLEE)]
    assert loop_pet.collapsed_into[NodeID("1:10")] == new_id  # followed from the loop: L -> 1:10 -> new_id
    new = loop_pet.node_at(new_id)
    assert isinstance(new, CUNode) and (new.start_line, new.end_line, new.instruction_ids) == (2, 9, [1, 2, 3, 4, 5])
    assert select_next_collapse(loop_pet, HotspotType.MAYBE) is None


@pytest.mark.parametrize("keep_unclassified", [False, True])  # type: ignore[misc]
@pytest.mark.parametrize("fixture", ["pet", "loop_pet"])  # type: ignore[misc]
def test_the_collapsing_takes_the_steps_of_select_next_collapse(
    fixture: str, keep_unclassified: bool, request: Any, caplog: Any
) -> None:
    graph: PEGraphX = request.getfixturevalue(fixture)
    if fixture == "pet":
        assign_hotspot_types(graph, HOTSPOTS)
        graph.node_at(F).hotspot_type = HotspotType.NO  # something to collapse around the MAYBE loop
    reference = copy.deepcopy(graph)
    steps: List[NodeID] = []
    while (parent_id := select_next_collapse(reference, HotspotType.MAYBE, keep_unclassified)) is not None:
        steps.append(parent_id)
        apply_collapse(reference, parent_id)
    assert steps  # the test compares something
    with caplog.at_level(logging.INFO, logger="Explorer.ColdRegions"):
        assert collapse_cold_regions(graph, HotspotType.MAYBE, keep_unclassified=keep_unclassified) == len(steps)
    # the numbers kept up to date per step are those of the collapsed PET
    assert caplog.messages[-1] == _numbers(_count([n for _, n in graph.g.nodes(data="data")]), "after")
    assert graph.collapsed_into == reference.collapsed_into
    assert sorted(graph.g.edges(keys=True)) == sorted(reference.g.edges(keys=True))


def test_an_id_is_never_given_again(pet: PEGraphX) -> None:
    last_numbers: Dict[int, int] = {}
    assert _fresh_id(pet, 2, last_numbers) == NodeID("2:10") and _fresh_id(pet, 5, last_numbers) == NodeID("5:1")
    pet.g.remove_node(DUMMY)  # 2:9, the highest of its file, collapsed meanwhile
    assert _fresh_id(pet, 2, last_numbers) == NodeID("2:11")


def test_at_least_follows_the_hotness() -> None:
    assert at_least(HotspotType.YES, HotspotType.MAYBE) and at_least(HotspotType.MAYBE, HotspotType.MAYBE)
    assert not at_least(HotspotType.NO, HotspotType.MAYBE) and not at_least(HotspotType.MAYBE, HotspotType.YES)
    assert at_least(HotspotType.NO, HotspotType.NO) and not at_least(None, HotspotType.NO)
