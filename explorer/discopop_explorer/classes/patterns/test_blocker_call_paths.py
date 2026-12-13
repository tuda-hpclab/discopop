# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The call chains from an unsure loop to the statements of its blockers outside it."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.Node import Node
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.classes.patterns import blocker_call_paths
from discopop_explorer.classes.patterns.PatternDecisions import CodeRegion
from discopop_explorer.classes.patterns.blocker_call_paths import CallGraph, blocker_call_paths as call_paths
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_explorer.enums.NodeType import NodeType

# main.cpp (file 1): main with the loop at lines 10-12, which calls draw at line 11; after the loop main calls
# report at line 20. random.cpp (file 2): draw (lines 5-8) calls next (lines 1-3) at line 6. main.cpp knows draw only
# by its declaration.
LOOP = CodeRegion("1:10", 1, 10, 12, "loop")


class Program:
    def __init__(self, make_node: Any) -> None:
        self.make_node = make_node
        self.nodes: List[Node] = []
        self.edges: List[Tuple[str, str, EdgeType]] = []

    def function(
        self, node_id: str, name: str, lines: Tuple[int, int], source_file: Optional[int] = None, defined: bool = True
    ) -> None:
        cus = [node_id + "0"] if defined else []
        self.nodes.append(
            self.make_node(
                node_id,
                NodeType.FUNC,
                name,
                start_line=lines[0],
                end_line=lines[1],
                children_cu_ids=[NodeID(c) for c in cus],
                source_file_id=source_file,
            )
        )
        for cu in cus:
            self.cu(cu, node_id, lines, [])

    def cu(self, node_id: str, function: str, lines: Tuple[int, int], calls: Sequence[Tuple[str, str]]) -> None:
        """a CU of the function making the calls (line, called node)"""
        self.nodes.append(
            self.make_node(
                node_id,
                NodeType.CU,
                start_line=lines[0],
                end_line=lines[1],
                node_calls=[{"cuid": callee, "atLine": line, "callInstId": None} for line, callee in calls],
            )
        )
        self.edges.append((function, node_id, EdgeType.CHILD))

    def calls(self, node_id: str, function: str, calls: Sequence[Tuple[str, str]]) -> None:
        """the calls of a defined function, from a CU of their own"""
        line = int(calls[0][0].split(":")[1])
        self.cu(node_id, function, (line, line), calls)


@pytest.fixture
def program(make_node: Any) -> Program:
    p = Program(make_node)
    p.function("1:1", "main", (1, 40))
    p.calls("1:11", "1:1", [("1:11", "1:2")])
    p.calls("1:20", "1:1", [("1:20", "1:3")])
    p.function("1:2", "_Z4drawv", (0, 0), defined=False)
    p.function("1:3", "_Z6reportv", (30, 35))
    p.function("2:1", "_Z4drawv", (5, 8))
    p.calls("2:6", "2:1", [("2:6", "2:2")])
    p.function("2:2", "_ZL4nextv", (1, 3))
    return p


def _paths(
    p: Program, build_pet_graph: Any, ends: List[Tuple[Optional[str], Optional[str]]]
) -> Dict[Tuple[int, str], Optional[List[Tuple[str, str, str]]]]:
    pet: PEGraphX = build_pet_graph(p.nodes, p.edges)
    found = call_paths(CallGraph(pet), NodeID("1:1"), LOOP, ends)
    return {
        key: None if calls is None else [(c.line, c.name, c.definition) for c in calls] for key, calls in found.items()
    }


def test_a_statement_in_another_file_is_reached_through_the_declaration(program: Program, build_pet_graph: Any) -> None:
    assert _paths(program, build_pet_graph, [("2:2", "2:2")]) == {
        (0, "source"): [("1:11", "_Z4drawv", "2:5"), ("2:6", "_ZL4nextv", "2:1")],
        (0, "sink"): [("1:11", "_Z4drawv", "2:5"), ("2:6", "_ZL4nextv", "2:1")],
    }


def test_ends_inside_the_loop_have_no_chain(program: Program, build_pet_graph: Any) -> None:
    assert _paths(program, build_pet_graph, [("1:11", "2:7"), ("1:10", None)]) == {
        (0, "sink"): [("1:11", "_Z4drawv", "2:5")],
    }


def test_a_function_only_called_outside_the_loop_has_no_chain(program: Program, build_pet_graph: Any) -> None:
    assert _paths(program, build_pet_graph, [("1:31", "1:5"), ("9:1", "9:1")]) == {
        (0, "source"): None,
        # a line of main outside the loop: main is not called from the loop
        (0, "sink"): None,
        # no function known
        (1, "source"): None,
        (1, "sink"): None,
    }


def test_the_shortest_chain_is_taken(program: Program, build_pet_graph: Any) -> None:
    """main's loop also calls next directly, at line 12"""
    program.calls("1:12", "1:1", [("1:12", "2:2")])
    assert _paths(program, build_pet_graph, [("2:2", None)]) == {(0, "source"): [("1:12", "_ZL4nextv", "2:1")]}


def test_a_function_defined_in_a_header_is_found_by_the_file_of_its_lines(
    program: Program, build_pet_graph: Any
) -> None:
    """util.h (file 3) is compiled in main.cpp: its function has a node id of file 1"""
    program.function("1:4", "_Z4utilv", (2, 4), source_file=3)
    program.calls("1:12", "1:1", [("1:12", "1:4")])
    assert _paths(program, build_pet_graph, [("3:3", None)]) == {(0, "source"): [("1:12", "_Z4utilv", "3:2")]}


def test_the_instance_of_a_template_the_loop_calls_is_followed(program: Program, build_pet_graph: Any) -> None:
    """two instances share their lines; the loop calls the second one only"""
    program.function("2:3", "_Z4pickIiEvv", (20, 25))
    program.function("2:4", "_Z4pickIdEvv", (20, 25))
    program.calls("1:12", "1:1", [("1:12", "2:4")])
    assert _paths(program, build_pet_graph, [("2:22", None)]) == {(0, "source"): [("1:12", "_Z4pickIdEvv", "2:20")]}


def test_a_chain_longer_than_the_limit_is_not_reported(
    program: Program, build_pet_graph: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blocker_call_paths, "MAX_CALLS", 1)
    assert _paths(program, build_pet_graph, [("2:2", "2:7")]) == {
        (0, "source"): None,
        (0, "sink"): [("1:11", "_Z4drawv", "2:5")],
    }


def test_a_function_without_a_first_line_has_no_definition(program: Program, build_pet_graph: Any) -> None:
    """the PET records line 0 as the first line of some functions"""
    program.function("2:5", "_Z4pickv", (0, 30))
    program.calls("1:12", "1:1", [("1:12", "2:5")])
    assert _paths(program, build_pet_graph, [("2:20", None)]) == {(0, "source"): [("1:12", "_Z4pickv", "")]}
