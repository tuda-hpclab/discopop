# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Turns the branched graph of a function into sequences of nodes: one for the body of the function and one for the body
of every loop. The branches of a path split follow each other, enclosed by context nodes. The code behind the merge of
the branches follows once. Hence, the size of the graph stays proportional to the size of the code."""

from typing import Callable, Dict, List, Optional, Set, Tuple, Type

import networkx as nx  # type: ignore

from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.ContextMerge import ContextMerge
from discopop_library.discopop_optimizer.classes.nodes.ContextNode import ContextNode
from discopop_library.discopop_optimizer.classes.nodes.ContextRestore import ContextRestore
from discopop_library.discopop_optimizer.classes.nodes.ContextSave import ContextSave
from discopop_library.discopop_optimizer.classes.nodes.ContextSnapshot import ContextSnapshot
from discopop_library.discopop_optimizer.classes.nodes.ContextSnapshotPop import ContextSnapshotPop
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    add_successor_edge,
    get_children,
    get_successors,
    remove_edge,
)


class Linearizer(object):
    """get_loop_body returns the nodes a loop consists of (including nested loops) for the node of a loop, None for all
    other nodes."""

    def __init__(
        self,
        graph: nx.DiGraph,
        experiment: Experiment,
        get_new_node_id: Callable[[], int],
        get_loop_body: Callable[[int], Optional[Set[int]]],
    ):
        self.graph = graph
        self.experiment = experiment
        self.get_new_node_id = get_new_node_id
        self.get_loop_body = get_loop_body

    def linearize_function(self, function: int) -> None:
        for parent in self.__separate_bodies(function, None):
            for entry in get_children(self.graph, parent):
                self.__linearize(entry)

    def __separate_bodies(self, parent: int, members: Optional[Set[int]]) -> List[int]:
        """Returns parent and all loops inside of it. members are the nodes which can belong to the body of parent.
        A break or return leads from the body of a loop to the code behind it. As this is not part of the body, these
        edges start at the loop afterwards."""
        result = [parent]
        queue = get_children(self.graph, parent)
        visited = set(queue)
        while queue:
            node = queue.pop()
            if get_children(self.graph, node):
                # has to be done first, since it can add successors to the node
                result += self.__separate_bodies(node, self.get_loop_body(node))
            for successor in get_successors(self.graph, node):
                if members is not None and successor not in members:
                    remove_edge(self.graph, node, successor)
                    if successor != parent:
                        add_successor_edge(self.graph, parent, successor)
                elif successor not in visited:
                    visited.add(successor)
                    queue.append(successor)
        return result

    def __linearize(self, entry: int) -> None:
        order, successors = self.__sort_topologically(entry)
        merges = _get_merges(order, successors)
        position = {node: index for index, node in enumerate(order)}

        # sections (entry, end) and context nodes in reverse order. The end is not part of the section.
        stack: List[Tuple[Optional[int], Optional[int]] | Type[ContextNode]] = [(entry, None)]
        sequence: List[int] = []
        placed: Set[int] = set()
        while stack:
            current = stack.pop()
            if isinstance(current, type):
                node_id = self.get_new_node_id()
                self.graph.add_node(node_id, data=current(node_id, self.experiment))
                sequence.append(node_id)
                continue
            node, end = current
            if node is None or node == end or node in placed:
                # nodes shared by several branches, but not by all, are only part of the first one
                continue
            placed.add(node)
            sequence.append(node)
            if len(successors[node]) == 1:
                stack.append((successors[node][0], end))
            elif len(successors[node]) > 1:
                merge = merges[node]
                stack += [(merge, end), ContextSnapshotPop, ContextMerge]
                # a branch which leads into another one comes first
                for successor in sorted(successors[node], key=lambda n: position[n], reverse=True):
                    stack += [ContextSave, (successor, merge), ContextRestore]
                stack.append(ContextSnapshot)

        for node in order:
            for successor in get_successors(self.graph, node):
                remove_edge(self.graph, node, successor)
        for node, successor in zip(sequence, sequence[1:]):
            add_successor_edge(self.graph, node, successor)

    def __sort_topologically(self, entry: int) -> Tuple[List[int], Dict[int, List[int]]]:
        """The nodes reachable from entry and their successors without edges which close a cycle."""
        successors: Dict[int, List[int]] = {entry: []}
        finished: List[int] = []
        active = {entry}
        stack = [(entry, iter(get_successors(self.graph, entry)))]
        while stack:
            node, remaining = stack[-1]
            successor = next(remaining, None)
            if successor is None:
                stack.pop()
                active.remove(node)
                finished.append(node)
            elif successor not in active:
                successors[node].append(successor)
                if successor not in successors:
                    successors[successor] = []
                    active.add(successor)
                    stack.append((successor, iter(get_successors(self.graph, successor))))
        return finished[::-1], successors


def _get_merges(order: List[int], successors: Dict[int, List[int]]) -> Dict[int, Optional[int]]:
    """The first node which all paths from a node lead to (immediate post dominator), None if there is none."""
    merges: Dict[int, Optional[int]] = dict()
    depth: Dict[Optional[int], int] = {None: 0}
    for node in reversed(order):
        merge: Optional[int] = successors[node][0] if successors[node] else None
        for successor in successors[node][1:]:
            other: Optional[int] = successor
            while merge != other:
                if merge is not None and depth[merge] >= depth[other]:
                    merge = merges[merge]
                elif other is not None:
                    other = merges[other]
        merges[node] = merge
        depth[node] = depth[merge] + 1
    return merges
