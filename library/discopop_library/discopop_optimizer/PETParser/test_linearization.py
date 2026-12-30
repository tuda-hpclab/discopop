# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Branches become a sequence, in which every node of the function appears exactly once."""

import random
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set

import networkx as nx  # type: ignore
import pytest

from discopop_library.discopop_optimizer.PETParser.linearization import Linearizer
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    add_child_edge,
    add_successor_edge,
    get_children,
    get_successors,
)

FUNCTION = 0
CONTEXT_NODES = {
    "ContextSnapshot": "[",
    "ContextRestore": "<",
    "ContextSave": ">",
    "ContextMerge": "",
    "ContextSnapshotPop": "]",
}


def _linearize(
    successors: Dict[int, List[int]], loops: Optional[Dict[int, List[int]]] = None, entry: int = 1
) -> nx.DiGraph:
    """loops holds the nodes of the body for each loop, the entry comes first."""
    graph = nx.DiGraph()
    add_child_edge(graph, FUNCTION, entry)
    for source, targets in successors.items():
        graph.add_node(source)
        for target in targets:
            add_successor_edge(graph, source, target)
    bodies: Dict[int, Set[int]] = {loop: set(body) for loop, body in (loops or {}).items()}
    for loop, body in (loops or {}).items():
        add_child_edge(graph, loop, body[0])
    experiment: Any = SimpleNamespace(get_system=lambda: SimpleNamespace(get_host_device_id=lambda: 0))
    new_node_ids = iter(range(1000, 1000000))
    Linearizer(graph, experiment, lambda: next(new_node_ids), bodies.get).linearize_function(FUNCTION)
    return graph


def _show(graph: nx.DiGraph, parent: int = FUNCTION) -> str:
    """The body of parent, e.g. "1 [<2><3>] 4" for branches with the nodes 2 and 3 between 1 and 4."""
    [node] = get_children(graph, parent)
    result = ""
    while True:
        data = graph.nodes[node].get("data")
        result += str(node) + " " if data is None else CONTEXT_NODES[type(data).__name__]
        following = get_successors(graph, node)
        if not following:
            return result.replace(" >", ">").strip()
        [node] = following


@pytest.mark.parametrize(
    "successors, expected",
    [
        ({1: [2], 2: [3]}, "1 2 3"),
        # if / else
        ({1: [2, 3], 2: [4], 3: [4]}, "1 [<2><3>]4"),
        # if without else: the second branch is empty
        ({1: [2, 3], 2: [3]}, "1 [<2><>]3"),
        # two branches in a row: the code behind the first one is not copied
        ({1: [2, 3], 2: [4], 3: [4], 4: [5, 6], 5: [7], 6: [7]}, "1 [<2><3>]4 [<5><6>]7"),
        # nested branches
        ({1: [2, 3], 2: [4, 5], 4: [6], 5: [6], 6: [7], 3: [7]}, "1 [<2 [<4><5>]6><3>]7"),
        # if (1 || 2) 3 else 4: node 3 is shared by two of three paths
        ({1: [3, 2], 2: [3, 4], 3: [5], 4: [5]}, "1 [<2 [<4><3>]><>]5"),
        # the paths do not meet again
        ({1: [2, 3], 2: [], 3: [4]}, "1 [<3 4><2>]"),
        # a cycle which is not part of a loop
        ({1: [2], 2: [3, 4], 3: [2]}, "1 2 [<4><3>]"),
    ],
)
def test_branches(successors: Dict[int, List[int]], expected: str) -> None:
    # the order of branches which are independent of each other is not relevant
    shown = _show(_linearize(successors))
    assert shown == expected or sorted(shown) == sorted(expected) and shown.index("1") == 0


def test_the_code_behind_a_loop_is_not_part_of_its_body() -> None:
    """for (2) { 3; if (..) break; 4 } 5"""
    graph = _linearize({1: [2], 2: [5], 3: [4, 5], 4: []}, {2: [3, 4]})

    assert _show(graph) == "1 2 5"
    assert _show(graph, parent=2) == "3 4"


def test_a_return_inside_of_nested_loops_leaves_all_of_them() -> None:
    """for (2) { for (3) { 4; if (..) return; 5 } 6 } 7; 8 is the exit of the function"""
    graph = _linearize({1: [2], 2: [7], 7: [8], 3: [6], 4: [5, 8], 5: [], 6: []}, {2: [3, 4, 5, 6], 3: [4, 5]})

    assert _show(graph) == "1 2 [<7><>]8"
    assert _show(graph, parent=2) == "3 6"
    assert _show(graph, parent=3) == "4 5"


def test_a_loop_which_is_only_reachable_by_a_break() -> None:
    """for (2) { 3; break; } if (4) { 5 } for (6) { 7; if (..) 8; 9 }"""
    graph = _linearize({1: [2], 3: [4], 4: [5, 6], 5: [6], 7: [8, 9], 8: [9]}, {2: [3], 6: [7, 8, 9]})

    assert _show(graph) == "1 2 4 [<5><>]6"
    assert _show(graph, parent=6) == "7 [<8><>]9"


def test_random_graphs_keep_every_node_once() -> None:
    generator = random.Random(0)
    for _ in range(200):
        size = generator.randint(2, 40)
        # every node is reachable, further edges lead to later nodes and sometimes back
        successors: Dict[int, List[int]] = {node: [] for node in range(1, size + 1)}
        for node in range(2, size + 1):
            successors[generator.randint(max(1, node - 4), node - 1)].append(node)
        for _ in range(size):
            source, target = generator.randint(1, size), generator.randint(2, size)
            if target not in successors[source] and (source < target or generator.random() < 0.1) and source != target:
                successors[source].append(target)

        shown = _show(_linearize(successors))

        nodes = [int(text) for text in "".join(c if c.isdigit() else " " for c in shown).split()]
        assert sorted(nodes) == list(range(1, size + 1))
        assert shown.count("[") == shown.count("]") and shown.count("<") == shown.count(">")


def test_many_branches_in_a_row() -> None:
    """Copying the code behind a branch would lead to 2^500 copies."""
    successors: Dict[int, List[int]] = dict()
    for node in range(1, 1500, 3):
        successors.update({node: [node + 1, node + 2], node + 1: [node + 3], node + 2: [node + 3]})

    graph = _linearize({n + 5000: [t + 5000 for t in targets] for n, targets in successors.items()}, entry=5001)

    assert len(graph.nodes) == 1 + 1501 + 500 * 7
