# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Collapsing of cold regions of the PET (``discopop_explorer --collapse-cold-regions``).

Runs after the construction of the PET, before the plugins and the pattern detection: one bottom-up collapse step per
iteration (select_next_collapse, apply_collapse), each printed, until no candidate is left or max_steps are done.
"""

from collections import Counter
from typing import Dict, List, Optional, Tuple

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.FunctionNode import FunctionNode
from discopop_explorer.classes.PEGraph.LoopNode import LoopNode
from discopop_explorer.classes.PEGraph.Node import Node
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_explorer.functions.PEGraph.queries.nodes import all_nodes
from discopop_explorer.pattern_detectors.task_hotspots import HotspotInformation
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType
from discopop_library.StatusReporting.console import detail, warn


class HotnessIndex:
    """The hotspot class of the functions and loops of a PET; None means no entry in Hotspots.json, which is not NO.

    Functions match by (file of their CUs, name), loops by (file id, first line). The function of a node is found
    along the CHILD edges: parent_function_id is not set yet right after the construction of the PET.
    """

    def __init__(self, pet: PEGraphX, hotspots: HotspotInformation) -> None:
        functions: Dict[Tuple[int, str], HotspotType] = {}
        loops: Dict[Tuple[int, int], HotspotType] = {}
        for hotspot_type, entries in hotspots.items():
            for entry_file, line, node_type, name, _ in entries:
                if node_type == HotspotNodeType.FUNCTION:
                    functions[(entry_file, name)] = hotspot_type
                else:
                    loops[(entry_file, line)] = hotspot_type

        self.classes: Dict[NodeID, HotspotType] = {}
        self.function_of: Dict[NodeID, NodeID] = {}
        for function in all_nodes(pet, FunctionNode):
            file_id: Optional[int] = None
            stack = [function.id]
            while stack:
                for _, child, data in pet.g.out_edges(stack.pop(), data="data"):
                    if data.etype == EdgeType.CHILD and child not in self.function_of:
                        self.function_of[child] = function.id
                        stack.append(child)
                        if file_id is None and isinstance(pet.node_at(child), CUNode):
                            file_id = pet.node_at(child).file_id
            key = (file_id if file_id is not None else function.file_id, function.name)
            if key in functions:
                self.classes[function.id] = functions[key]
        for loop in all_nodes(pet, LoopNode):
            if (loop.file_id, loop.start_line) in loops:
                self.classes[loop.id] = loops[(loop.file_id, loop.start_line)]

    def hotness(self, node: Node) -> Optional[HotspotType]:
        """The class of a function or loop; for a CU, the class of its function."""
        if isinstance(node, CUNode):
            function = self.function_of.get(node.id)
            return self.classes.get(function) if function is not None else None
        return self.classes.get(node.id)


def select_next_collapse(pet: PEGraphX, hotness: HotnessIndex) -> Optional[Tuple[NodeID, NodeID]]:
    """(node, node it is collapsed into), None if nothing is left to collapse.

    TODO: select the innermost cold subtree whose parent is not yet at least MAYBE (bottom-up).
    """
    return None


def apply_collapse(pet: PEGraphX, hotness: HotnessIndex, node: NodeID, into: NodeID) -> List[NodeID]:
    """Collapses node into ``into`` in the PET; returns the nodes removed from it.

    TODO: implement the collapse (nodes, CHILD / SUCCESSOR / CALLSNODE / DATA edges).
    """
    raise NotImplementedError("collapsing a node is not implemented yet")


def _class_name(hotspot_type: Optional[HotspotType]) -> str:
    return hotspot_type.name if hotspot_type is not None else "none"


def _describe(pet: PEGraphX, hotness: HotnessIndex, node_id: NodeID) -> str:
    node = pet.node_at(node_id)
    location = f"{node.file_id}:{node.start_line}-{node.end_line}"
    return f"{type(node).__name__} {node.id} {node.name} [{location}] ({_class_name(hotness.hotness(node))})"


def _statistics(pet: PEGraphX, hotness: HotnessIndex) -> str:
    nodes = [node for _, node in pet.g.nodes(data="data")]
    types = Counter(type(node).__name__ for node in nodes)
    classes = Counter(_class_name(hotness.hotness(node)) for node in nodes if isinstance(node, CUNode))
    return (
        f"{len(nodes)} nodes ({', '.join(f'{name} {count}' for name, count in sorted(types.items()))}); "
        f"CUs by class: {', '.join(f'{name} {classes[name]}' for name in ('YES', 'MAYBE', 'NO', 'none'))}"
    )


def collapse_cold_regions(pet: PEGraphX, hotspots: HotspotInformation, max_steps: Optional[int] = None) -> int:
    """Collapses cold regions of the PET in place, one printed step per iteration; returns the number of steps."""
    if not hotspots:
        warn("No hotspot information (hotspot_detection/Hotspots.json): cold regions are not collapsed")
        return 0
    hotness = HotnessIndex(pet, hotspots)
    detail("PET before collapsing: " + _statistics(pet, hotness))
    steps = 0
    while max_steps is None or steps < max_steps:
        candidate = select_next_collapse(pet, hotness)
        if candidate is None:
            break
        node, into = candidate
        steps += 1
        step = f"[step {steps}] {_describe(pet, hotness, node)} -> {_describe(pet, hotness, into)}"
        removed = apply_collapse(pet, hotness, node, into)
        detail(f"{step}: removed {len(removed)} node(s), {pet.g.number_of_nodes()} left")
        if not removed:
            warn(f"Collapse step {steps} removed no node, stopping")
            break
    detail(f"PET after {steps} collapse step(s): " + _statistics(pet, hotness))
    return steps
