# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""How a loop reaches the statements of its blockers outside it: the shortest chain of calls from a call in the loop
to the function holding the statement, through the calls the PET knows (static, with the line of each call).

A blocker statement outside the loop is reached through calls; which ones, the agent of the blocker resolution would
otherwise have to find by reading the code. The chain is a fact of the program, bounded by MAX_CALLS, and does not
grow with the size of the project (design/blocker_resolution.md)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Deque, Dict, List, Optional, Set, Tuple

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.FunctionNode import FunctionNode
from discopop_explorer.classes.patterns.PatternDecisions import CodeRegion
from discopop_explorer.functions.PEGraph.queries.nodes import all_nodes
from discopop_explorer.functions.PEGraph.traversal.parent import get_parent_function

if TYPE_CHECKING:
    from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX

# a longer chain is not reported: it would not help to find the statement
MAX_CALLS = 8


@dataclass(frozen=True)
class Call:
    """one step of a chain: the call at ``line`` (file_id:line) of the function ``callee``; ``definition`` is the
    file_id:line its definition starts at in the PET (the first line of its body)"""

    line: str
    callee: NodeID
    name: str
    definition: str


def _parse_line(text: Optional[str]) -> Optional[Tuple[int, int]]:
    if text is None:
        return None
    parts = str(text).split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    return int(parts[0]), int(parts[1])


def _source_file(function: FunctionNode) -> int:
    """the file of the function's lines: a function defined in a header gets the node id of the file it was compiled
    in"""
    return function.source_file_id if function.source_file_id is not None else function.file_id


class CallGraph:
    """the calls between the functions defined in the PET. A call to a function of another translation unit goes to
    a declaration node there: it is linked to the definitions of the same (mangled) name."""

    def __init__(self, pet: PEGraphX) -> None:
        self._pet = pet
        definitions: Dict[str, List[FunctionNode]] = dict()
        self._by_file: Dict[int, List[FunctionNode]] = dict()
        for function in all_nodes(pet, FunctionNode):
            if not function.children_cu_ids:
                continue  # a declaration
            definitions.setdefault(str(function.name), []).append(function)
            self._by_file.setdefault(_source_file(function), []).append(function)
        # caller -> [(line of the call, called definition)], sorted for a deterministic search
        self._calls: Dict[NodeID, List[Tuple[Tuple[int, int], FunctionNode]]] = dict()
        for cu in all_nodes(pet, CUNode):
            if not cu.node_calls:
                continue
            try:
                caller = get_parent_function(pet, cu).id
            except AssertionError:
                continue  # a CU that belongs to no function
            for call in cu.node_calls:
                line = _parse_line(call.get("atLine"))
                if line is None or call["cuid"] not in pet.g:
                    continue
                target = pet.node_at(NodeID(call["cuid"]))
                if not isinstance(target, FunctionNode):
                    continue
                for callee in [target] if target.children_cu_ids else definitions.get(str(target.name), []):
                    self._calls.setdefault(caller, []).append((line, callee))
        for calls in self._calls.values():
            calls.sort(key=lambda c: (c[0], str(c[1].id)))

    def functions_at(self, file_id: int, line: int) -> List[FunctionNode]:
        """the innermost functions holding the line (several for the instances of a template, which share their
        lines)"""
        holding = [f for f in self._by_file.get(file_id, []) if f.start_line <= line <= f.end_line]
        if not holding:
            return []
        span = min(f.end_line - f.start_line for f in holding)
        return [f for f in holding if f.end_line - f.start_line == span]

    def chain(self, loop_function: NodeID, region: CodeRegion, targets: Set[NodeID]) -> Optional[List[Call]]:
        """the shortest chain of calls from a call inside the region (in loop_function) to one of the targets; None if
        there is none of at most MAX_CALLS calls"""
        # function -> (its caller in the chain or None for the loop, the line of the call)
        reached: Dict[NodeID, Tuple[Optional[NodeID], Tuple[int, int]]] = dict()
        pending: Deque[Tuple[NodeID, int]] = deque()
        for line, callee in self._calls.get(loop_function, []):
            if line[0] == region.file_id and region.start_line <= line[1] <= region.end_line:
                if callee.id not in reached:
                    reached[callee.id] = (None, line)
                    pending.append((callee.id, 1))
        while pending:
            function, depth = pending.popleft()
            if function in targets:
                return self._calls_to(function, reached)
            if depth >= MAX_CALLS:
                continue
            for line, callee in self._calls.get(function, []):
                if callee.id not in reached:
                    reached[callee.id] = (function, line)
                    pending.append((callee.id, depth + 1))
        return None

    def _calls_to(
        self, function: NodeID, reached: Dict[NodeID, Tuple[Optional[NodeID], Tuple[int, int]]]
    ) -> List[Call]:
        calls: List[Call] = []
        current: Optional[NodeID] = function
        while current is not None:
            caller, line = reached[current]
            node = self._pet.node_at(current)
            assert isinstance(node, FunctionNode)
            calls.append(
                Call(
                    line=str(line[0]) + ":" + str(line[1]),
                    callee=current,
                    name=str(node.name),
                    # the PET records no first line (0) for some functions
                    definition=str(_source_file(node)) + ":" + str(node.start_line) if node.start_line > 0 else "",
                )
            )
            current = caller
        calls.reverse()
        return calls


# the chains of a loop's blockers: (index of the blocker, "source" or "sink") -> the chain, None if none is known.
# Ends inside the loop have no entry.
BlockerCallPaths = Dict[Tuple[int, str], Optional[List[Call]]]


def blocker_call_paths(
    graph: CallGraph,
    loop_function: NodeID,
    region: CodeRegion,
    ends: List[Tuple[Optional[str], Optional[str]]],
) -> BlockerCallPaths:
    """the chains to the ends (source line, sink line) of each blocker which lie outside the region"""
    paths: BlockerCallPaths = dict()
    for index, blocker_ends in enumerate(ends):
        for role, text in zip(("source", "sink"), blocker_ends):
            location = _parse_line(text)
            if location is None:
                continue
            file_id, line = location
            if file_id == region.file_id and region.start_line <= line <= region.end_line:
                continue
            targets = {f.id for f in graph.functions_at(file_id, line)}
            paths[(index, role)] = graph.chain(loop_function, region, targets) if targets else None
    return paths
