# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The callpath states of regions collapsed in the PET (functions/PEGraph/collapsing.py)."""

from typing import Any

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.TaskGraph.TaskGraph import (
    TaskGraph,
    collapsed_regions_of,
    frames_without_collapsed_regions,
)
from discopop_explorer.classes.TaskGraph.loopstate_positions import LoopstatePosition
from discopop_explorer.enums.NodeType import NodeType


def _position(function: str, position: int, loop: str) -> LoopstatePosition:
    return LoopstatePosition(function, position, position, loop, None)


def test_the_collapsed_loops_and_merged_calls_are_found(make_node: Any, build_pet_graph: Any) -> None:
    collapsed = make_node(
        "1:9",
        name="collapsed_loop",
        collapsed=True,
        node_calls=[
            {"cuid": "1:20", "atLine": "1:5", "callInstId": "7"},
            {"cuid": "1:30", "atLine": "1:6", "callInstId": "8"},
            {"cuid": "1:20", "atLine": "1:7", "callInstId": "9"},
        ],
    )
    plain = make_node("1:10", node_calls=[{"cuid": "1:20", "callInstId": "11"}, {"cuid": "1:20", "callInstId": "12"}])
    pet = build_pet_graph([collapsed, plain])
    pet.collapsed_into = {NodeID("1:3"): NodeID("1:9"), NodeID("1:4"): NodeID("1:9")}  # 1:3 was a loop
    positions = {"f": [_position("f", 0, "1:2"), _position("f", 1, "1:3")], "g": [_position("g", 0, "1:3")]}

    collapsed_positions, aliases = collapsed_regions_of(pet, positions)

    assert collapsed_positions == {"f": {1}, "g": {0}}
    assert aliases == {9: 7}  # the second call of 1:20 in the collapsed CU; uncollapsed CUs are left as they are


def test_nothing_is_changed_without_collapsed_regions(make_node: Any, build_pet_graph: Any) -> None:
    pet = build_pet_graph([make_node("1:1", NodeType.FUNC, name="f")])
    assert collapsed_regions_of(pet, None) == ({}, {})
    frames = TaskGraph._callpath_frames(["main", "call_4", "f", "f_loopstate12"])
    assert frames_without_collapsed_regions(frames, {}, {}) is frames


def test_states_inside_collapsed_loops_describe_the_collapsed_cu() -> None:
    frames = TaskGraph._callpath_frames(["main", "main_loopstate1", "call_9", "f", "f_loopstate120"])
    assert frames == [("main", None, {0: 1}), ("f", 9, {0: 1, 1: 2, 2: 0})]

    # f's loop at position 1 was collapsed; main's loop at position 0 too; the call 9 was merged into the call 7
    assert frames_without_collapsed_regions(frames, {"f": {1}, "main": {0}}, {9: 7}) == [
        ("main", None, {}),
        ("f", 7, {0: 1, 2: 0}),
    ]
    assert frames_without_collapsed_regions(None, {"f": {1}}, {}) is None
