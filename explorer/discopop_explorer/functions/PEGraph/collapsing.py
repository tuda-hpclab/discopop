# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Collapsing of cold regions of the PET (``discopop_explorer --collapse-cold-regions``).

Runs after the construction of the PET, before the plugins and the pattern detection: assign_hotspot_types sets the
hotspot class of the nodes, then collapse_cold_regions applies one bottom-up collapse step per iteration
(select_next_collapse, apply_collapse), each logged (shown with --log INFO), until no candidate is left or max_steps
are done.
"""

import logging
from collections import Counter
from typing import Dict, List, Optional, Set, Tuple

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
from discopop_library.StatusReporting.console import warn

logger = logging.getLogger("Explorer").getChild("ColdRegions")


def assign_hotspot_types(pet: PEGraphX, hotspots: HotspotInformation) -> None:
    """Sets ``hotspot_type`` of the functions, loops and CUs.

    A function or loop with an entry in Hotspots.json gets its class; every other node of a function gets the class of
    the innermost enclosing loop or function that has one, None if there is none (None is not NO). Functions match by
    (file of their CUs, name), loops by (file id, first line). The walk follows the CHILD edges: parent_function_id is
    not set yet right after the construction of the PET.
    """
    functions: Dict[Tuple[int, str], HotspotType] = {}
    loops: Dict[Tuple[int, int], HotspotType] = {}
    for hotspot_type, entries in hotspots.items():
        for entry_file, line, node_type, name, _ in entries:
            if node_type == HotspotNodeType.FUNCTION:
                functions[(entry_file, name)] = hotspot_type
            else:
                loops[(entry_file, line)] = hotspot_type

    for function in all_nodes(pet, FunctionNode):
        # the nodes of the function with their parents, parents first
        top_down: List[Tuple[Node, Node]] = []
        seen: Set[NodeID] = {function.id}
        stack: List[Node] = [function]
        while stack:
            parent = stack.pop()
            for _, child_id, data in pet.g.out_edges(parent.id, data="data"):
                if data.etype == EdgeType.CHILD and child_id not in seen:
                    seen.add(child_id)
                    child = pet.node_at(child_id)
                    top_down.append((child, parent))
                    stack.append(child)
        file_id = next((node.file_id for node, _ in top_down if isinstance(node, CUNode)), function.file_id)
        function.hotspot_type = functions.get((file_id, function.name))
        for node, parent in top_down:
            own = loops.get((node.file_id, node.start_line)) if isinstance(node, LoopNode) else None
            node.hotspot_type = own if own is not None else parent.hotspot_type


def select_next_collapse(pet: PEGraphX) -> Optional[Tuple[NodeID, NodeID]]:
    """(node, node it is collapsed into), None if nothing is left to collapse.

    TODO: select the innermost cold subtree whose parent is not yet at least MAYBE (bottom-up).
    """
    return None


def apply_collapse(pet: PEGraphX, node: NodeID, into: NodeID) -> List[NodeID]:
    """Collapses node into ``into`` in the PET; returns the nodes removed from it.

    TODO: implement the collapse (nodes, CHILD / SUCCESSOR / CALLSNODE / DATA edges).
    """
    raise NotImplementedError("collapsing a node is not implemented yet")


def _class_name(node: Node) -> str:
    return node.hotspot_type.name if node.hotspot_type is not None else "none"


# fixed-width columns, so that consecutive lines of the log can be compared; names (any length) come last
_TYPES = ("CUNode", "LoopNode", "FunctionNode", "DummyNode")
_CLASSES = ("YES", "MAYBE", "NO", "none")


def _columns(node: Node) -> str:
    location = f"{node.file_id}:{node.start_line}-{node.end_line}"
    return f"{type(node).__name__:<12} {node.id:<10} {location:<15} {_class_name(node):<5}"


def _statistics(label: str, pet: PEGraphX) -> str:
    nodes = [node for _, node in pet.g.nodes(data="data")]
    types = Counter(type(node).__name__ for node in nodes)
    classes = Counter(_class_name(node) for node in nodes if isinstance(node, CUNode))
    type_names = list(_TYPES) + sorted(set(types) - set(_TYPES))
    return (
        f"{label:<10} | nodes {len(nodes):>7} | "
        + "  ".join(f"{name} {types[name]:>6}" for name in type_names)
        + " | CU classes: "
        + "  ".join(f"{name} {classes[name]:>6}" for name in _CLASSES)
    )


def collapse_cold_regions(pet: PEGraphX, max_steps: Optional[int] = None) -> int:
    """Collapses cold regions of the PET in place, one logged step per iteration; returns the number of steps.
    Expects the hotspot classes of the nodes to be set (assign_hotspot_types)."""
    logger.info(_statistics("before", pet))
    steps = 0
    while max_steps is None or steps < max_steps:
        candidate = select_next_collapse(pet)
        if candidate is None:
            break
        node, into = (pet.node_at(node_id) for node_id in candidate)
        steps += 1
        removed = apply_collapse(pet, node.id, into.id)
        logger.info(
            f"step {steps:>5} | {_columns(node)} -> {_columns(into)} | removed {len(removed):>6}"
            f" | left {pet.g.number_of_nodes():>7} | {node.name} -> {into.name}"
        )
        if not removed:
            warn(f"Collapse step {steps} removed no node, stopping")
            break
    logger.info(_statistics(f"after {steps:>4}", pet))
    return steps
