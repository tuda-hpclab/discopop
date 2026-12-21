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


# HotspotType's values do not follow the hotness (NO = 0, YES = 1, MAYBE = 2)
_HOTNESS = {HotspotType.NO: 0, HotspotType.MAYBE: 1, HotspotType.YES: 2}


def at_least(hotspot_type: Optional[HotspotType], until: HotspotType) -> bool:
    """Whether a class is at least as hot as until; no class (None) is never."""
    return hotspot_type is not None and _HOTNESS[hotspot_type] >= _HOTNESS[until]


def select_next_collapse(pet: PEGraphX, until: HotspotType) -> Optional[Tuple[NodeID, NodeID]]:
    """(node, node it is collapsed into), None if nothing is left to collapse.

    TODO: select the innermost subtree below the hotspot type until whose parent is not yet at least until (bottom-up).
    """
    # a node may be collapsed, if itself has no children and all of its siblings are collapsible (below the specified
    #   hotspot type) and it's parent is below the spricified hotspot type.
    # note: the direction (select node, collapse upwards) seems not well fitting. Consider using "select parent" whose
    #   children can be collapsed into it instead.
    #
    # PSEUDOCODE (selects the parent: signature becomes select_next_collapse(pet, until, keep_unclassified)
    # -> Optional[NodeID]):
    #
    #   too_hot(n) = at_least(n.hotspot_type, until) or (keep_unclassified and n.hotspot_type is None)
    #               (unclassified code: collapsed by default, kept with --collapse-keep-unclassified)
    #
    #   candidates = []
    #   for parent in all nodes of type FunctionNode or LoopNode:            # CUs / dummies have no CHILD edges
    #       children = CHILD successors of parent
    #       if not children:                                                  continue
    #       if too_hot(parent):                                               continue   # parent too hot
    #       if any(too_hot(c) for c in children):                             continue   # a child too hot blocks
    #       if any(CHILD successors of c for c in children):                  continue   # not innermost yet: a child
    #                                                                                     # loop must collapse first
    #       if parent is FunctionNode and children == [one CU with collapsed]: continue   # done, else no progress
    #       candidates.append(parent)
    #   # reproducible: deepest first, then source position; the id as the final tie breaker
    #   return min(candidates, key=(-depth(parent), file_id, start_line, node_id)).id if candidates else None
    #
    # bottom-up follows on its own: a loop becomes a leaf CU once collapsed, so its parent can become a candidate in a
    # later step. Rescanning the PET per step is O(nodes) per step; fine for debugging, a worklist later if needed.
    return None


def apply_collapse(pet: PEGraphX, node: NodeID, into: NodeID) -> List[NodeID]:
    """Collapses node into ``into`` in the PET; returns the nodes removed from it.

    TODO: implement the collapse (nodes, CHILD / SUCCESSOR / CALLSNODE / DATA edges).
    """
    # collapsing a parent and its children should replace the targeted nodes with a single node of type CU.
    # the created node should be marked via a new boolean property (e.g. collapsed) for later retrieval if required
    # incoming successor edges into the children nodes should be routed to the collapsed node.
    # outgoing successor edges from the children should come from the collapsed node.
    # dependences which are potentially problematic wrt. parallelization between the children nodes should be reflected
    #   as self-dependences of the collapsed node
    # dependences to / from non-children nodes from the outside should be routed to the collapsed node.
    #
    # PSEUDOCODE (draft, takes the parent selected above: apply_collapse(pet, parent) -> List[NodeID]):
    #
    #   children = CHILD successors of parent
    #   region   = {parent} | children            if parent is LoopNode       (the loop node is replaced)
    #              children                       if parent is FunctionNode   (the function stays, gets one CU child)
    #
    #   new = CUNode(fresh id: f"{parent.file_id}:{max node id of that file + 1}")
    #         (always new, also for loops; enforce_single_function_exit_node allocates after the maximum too)
    #   new.collapsed      = True           (new Node attribute, class default False)
    #   new.collapsed_from = ids of region  (new Node attribute; the direct predecessors, see the log below)
    #   new.file_id, start_line, end_line   = parent's lines (loop) / min..max of the children (function)
    #   new.name          = f"collapsed_{parent.name}"?
    #   new.hotspot_type  = parent.hotspot_type
    #   new.instructions_count, workload = sums;  instruction_ids = union in program order  (REQUIRED: the
    #       TaskGraph maps dynamic_dependencies.txt onto CUs by instruction ids and lines, TaskGraph.py:4590);
    #   new.local_vars, global_vars = unions (by name);  performs_file_io = any(...);
    #   new.return_instructions_count = sum;  node_calls = concatenation;  basic_block_id = ""
    #   add new to pet.g
    #
    #   # tree: new hangs where the region hung
    #   if parent is LoopNode: CHILD edge (parent's parent -> new)      else: CHILD edge (parent -> new)
    #
    #   for every edge (s, t, d) with s or t in region:                 # in_edges + out_edges of each region node
    #                                                                   # (the region already holds collapsed CUs only:
    #                                                                   #  inner loops were collapsed in earlier steps)
    #       s' = new if s in region else s
    #       t' = new if t in region else t
    #       CHILD:      dropped (inside the region) / replaced above (into the region)
    #       SUCCESSOR:  inside (s' == t' == new): dropped (also loop back edges; NO self edge: PEGraphX.py:177
    #                   forbids it and the TaskGraph would see a loop)
    #                   else add (s', t') once (no duplicate successor edges)
    #       CALLSNODE:  (new -> callee) once per callee, node_calls kept (callInstId): hot callees stay reachable;
    #                   calls into the region cannot exist (functions stay)
    #       DATA:       inside (s' == t' == new): kept, as self dependence (new -> new), all of them
    #                   (the detectors read the dependences again from dynamic_dependencies.txt; the PET's DATA
    #                   edges are only used for INIT edges, loop index names and task_dataflow)
    #                   else add (s', t', d) unchanged (sink -> source direction as in the PET);
    #                   exact duplicates merged (same s', t', dtype, var_name, source_line, sink_line)
    #   remove region from pet.g
    #
    #   # log: old id -> new id, for tracing the steps and finding where a node went
    #   for old in region: pet.collapsed_into[old] = new.id        (new PEGraphX attribute, default empty dict)
    #   (where an original node ended up: follow collapsed_into until an id still in pet.g)
    #
    #   (carried_by_pet_loops is set later, while the TaskGraph is built: nothing to fix here)
    #   return new.id, ids of region      (signature: -> Tuple[NodeID, List[NodeID]], the DEBUG row logs both)

    raise NotImplementedError("collapsing a node is not implemented yet")


def _class_name(node: Node) -> str:
    return node.hotspot_type.name if node.hotspot_type is not None else "none"


# fixed-width columns, labels once, so that consecutive rows can be compared. INFO: the numbers of the PET before,
# after every step and after the collapsing; DEBUG: what a step collapsed into what (names, of any length, last)
_TYPES = {"CUNode": "CUs", "LoopNode": "loops", "FunctionNode": "funcs", "DummyNode": "dummies"}
_CLASSES = ("YES", "MAYBE", "NO", "none")
_NUMBERS_HEADER = (
    f"{'step':>6} | {'removed':>7} | {'nodes':>7}"
    + "".join(f" {label:>7}" for label in _TYPES.values())
    + " |"
    + "".join(f" {'CU ' + name:>8}" for name in _CLASSES)
)
_NODE_HEADER = f"{'type':<12} {'id':<10} {'lines':<15} {'class':<5}"
_TARGET_HEADER = f"{'step':>6} | {_NODE_HEADER} -> {_NODE_HEADER} | names"


def _node_columns(node: Node) -> str:
    location = f"{node.file_id}:{node.start_line}-{node.end_line}"
    return f"{type(node).__name__:<12} {node.id:<10} {location:<15} {_class_name(node):<5}"


def _numbers(pet: PEGraphX, label: str, removed: str = "") -> str:
    nodes = [n for _, n in pet.g.nodes(data="data")]
    types = Counter(type(n).__name__ for n in nodes)
    classes = Counter(_class_name(n) for n in nodes if isinstance(n, CUNode))
    return (
        f"{label:>6} | {removed:>7} | {len(nodes):>7}"
        + "".join(f" {types[name]:>7}" for name in _TYPES)
        + " |"
        + "".join(f" {classes[name]:>8}" for name in _CLASSES)
    )


def collapse_cold_regions(
    pet: PEGraphX, until: HotspotType = HotspotType.MAYBE, max_steps: Optional[int] = None
) -> int:
    """Collapses cold regions of the PET in place, one logged row per step; returns the number of steps.
    Expects the hotspot classes of the nodes to be set (assign_hotspot_types)."""
    # PSEUDOCODE (new argument keep_unclassified, from --collapse-keep-unclassified, default False):
    #   if loopstate_positions.txt next to the dynamic dependency file is missing (as TaskGraph.py:1990 finds it):
    #       warn("... loopstate_positions.txt missing: cold regions are not collapsed"); return 0
    #       (without it, the TaskGraph counts loop positions in source order, TaskGraph.py:2026; removed loops would
    #        shift them and attribute dependences to the wrong loop)
    #   loop below unchanged, with: parent = select_next_collapse(pet, until, keep_unclassified)
    #                               new, removed = apply_collapse(pet, parent)
    #                               DEBUG row: parent columns -> new columns | removed ids
    logger.debug(_TARGET_HEADER)
    logger.info(f"collapsing until {until.name}")
    logger.info(_NUMBERS_HEADER)
    logger.info(_numbers(pet, "before"))
    steps = 0
    while max_steps is None or steps < max_steps:
        candidate = select_next_collapse(pet, until)
        if candidate is None:
            break
        node, into = (pet.node_at(node_id) for node_id in candidate)
        steps += 1
        logger.debug(f"{steps:>6} | {_node_columns(node)} -> {_node_columns(into)} | {node.name} -> {into.name}")
        removed = apply_collapse(pet, node.id, into.id)
        logger.info(_numbers(pet, str(steps), str(len(removed))))
        if not removed:
            warn(f"Collapse step {steps} removed no node, stopping")
            break
    logger.info(_numbers(pet, "after"))
    # DEBUG
    import sys

    sys.exit(0)
    # !DEBUG
    return steps
