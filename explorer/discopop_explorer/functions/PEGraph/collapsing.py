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
(select_next_collapse, taken from a _Worklist, and apply_collapse), each logged (shown with --log INFO), until no
candidate is left or max_steps are done.
"""

import heapq
import logging
from collections import Counter
from typing import Callable, Dict, List, Optional, Set, Tuple

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.Dependency import Dependency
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


def _children(pet: PEGraphX, node_id: NodeID) -> List[Node]:
    return [pet.node_at(t) for _, t, d in pet.g.out_edges(node_id, data="data") if d.etype == EdgeType.CHILD]


def _parent(pet: PEGraphX, node_id: NodeID) -> Optional[NodeID]:
    return next((s for s, _, d in pet.g.in_edges(node_id, data="data") if d.etype == EdgeType.CHILD), None)


def _ancestors(pet: PEGraphX, node_id: NodeID) -> List[Node]:
    result: List[Node] = []
    parent = _parent(pet, node_id)
    while parent is not None:
        result.append(pet.node_at(parent))
        parent = _parent(pet, parent)
    return result


def _depth(pet: PEGraphX, node_id: NodeID) -> int:
    depth = 0
    parent = _parent(pet, node_id)
    while parent is not None:
        depth, parent = depth + 1, _parent(pet, parent)
    return depth


def _too_hot(until: HotspotType, keep_unclassified: bool) -> Callable[[Node], bool]:
    def too_hot(node: Node) -> bool:
        return at_least(node.hotspot_type, until) or (keep_unclassified and node.hotspot_type is None)

    return too_hot


def _ready(pet: PEGraphX, parent: Node, too_hot: Callable[[Node], bool]) -> bool:
    """The conditions of a candidate on parent and its children (the enclosing loops and function aside)."""
    children = _children(pet, parent.id)
    if not children or too_hot(parent) or any(too_hot(child) for child in children):
        return False
    if any(_children(pet, child.id) for child in children):
        return False
    return not (isinstance(parent, FunctionNode) and len(children) == 1 and children[0].collapsed)


def select_next_collapse(pet: PEGraphX, until: HotspotType, keep_unclassified: bool = False) -> Optional[NodeID]:
    """The function or loop whose children are collapsed next, None if nothing is left to collapse.

    A candidate and its children are all below until (unclassified code too, unless keep_unclassified), and its
    children are leaves: a child loop is collapsed first, after which it is a leaf CU (bottom-up). A function whose
    only child is a collapsed CU is done. Deepest first, then by position and id, so that runs are reproducible.

    A loop is a candidate only if every enclosing loop and its function are below until as well: the pattern
    detection of hot code needs the loops in it (loop headers and indices, the scopes of tasks), so hot functions keep
    their structure; cold code is collapsed where everything around it is cold.

    Scans the whole PET; collapse_cold_regions takes the same steps from a _Worklist.
    """
    too_hot = _too_hot(until, keep_unclassified)
    candidates = [
        parent
        for parent in all_nodes(pet, (FunctionNode, LoopNode))
        if _ready(pet, parent, too_hot) and not any(too_hot(ancestor) for ancestor in _ancestors(pet, parent.id))
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda n: (-_depth(pet, n.id), n.file_id, n.start_line, n.node_id)).id


class _Worklist:
    """The candidates of select_next_collapse in its order, without scanning the PET for every step.

    A collapse changes the children of one node only, the node the new CU hangs from: only it can become a candidate.
    Depth and hot enclosing nodes do not change (the new CU takes the place and class of what it replaces), so they
    are computed once. A node made ready is never deeper than one taken before (deepest first), so the heap yields the
    order of select_next_collapse.
    """

    def __init__(self, pet: PEGraphX, until: HotspotType, keep_unclassified: bool) -> None:
        self.pet = pet
        self.too_hot = _too_hot(until, keep_unclassified)
        # node id -> (depth, whether an enclosing node is too hot), filled from the top
        self.above: Dict[NodeID, Tuple[int, bool]] = {}
        self.heap: List[Tuple[int, int, int, int, NodeID]] = []
        for node in all_nodes(pet, (FunctionNode, LoopNode)):
            self.update(node.id)

    def _above(self, node_id: NodeID) -> Tuple[int, bool]:
        chain: List[NodeID] = []
        current: Optional[NodeID] = node_id
        while current is not None and current not in self.above:
            chain.append(current)
            current = _parent(self.pet, current)
        depth, hot = (-1, False) if current is None else self.above[current]
        hot_node = current is not None and self.too_hot(self.pet.node_at(current))
        for link in reversed(chain):
            depth, hot = depth + 1, hot or hot_node
            self.above[link] = (depth, hot)
            hot_node = self.too_hot(self.pet.node_at(link))
        return self.above[node_id]

    def update(self, node_id: NodeID) -> None:
        """Adds node_id if it is a candidate now."""
        node = self.pet.node_at(node_id)
        if not isinstance(node, (FunctionNode, LoopNode)) or not _ready(self.pet, node, self.too_hot):
            return
        depth, hot_above = self._above(node_id)
        if not hot_above:
            heapq.heappush(self.heap, (-depth, node.file_id, node.start_line, node.node_id, node_id))

    def pop(self) -> Optional[NodeID]:
        return heapq.heappop(self.heap)[-1] if self.heap else None


def _fresh_id(pet: PEGraphX, file_id: int, last_numbers: Optional[Dict[int, int]] = None) -> NodeID:
    """A node id of file_id above every id of the file. last_numbers (file id -> highest number given, filled from the
    PET when empty) saves the scan of the PET per id and never gives an id again, even once its node is collapsed."""
    if last_numbers is None:
        numbers = (node.node_id for _, node in pet.g.nodes(data="data") if node.file_id == file_id)
        return NodeID(f"{file_id}:{max(numbers, default=0) + 1}")
    if not last_numbers:
        for _, node in pet.g.nodes(data="data"):
            last_numbers[node.file_id] = max(last_numbers.get(node.file_id, 0), node.node_id)
    last_numbers[file_id] = last_numbers.get(file_id, 0) + 1
    return NodeID(f"{file_id}:{last_numbers[file_id]}")


# lines of CUs without a location: 0 (compiler generated code) and 262143, -1 in the 18 bits of a line in Data.xml
# ("16383:262143", see profiler/share/lib/DPUtils.cpp)
_NO_LINE = (0, 262143)


def _collapsed_cu(
    pet: PEGraphX, parent: Node, region: List[Node], last_numbers: Optional[Dict[int, int]] = None
) -> CUNode:
    """The CU replacing the region: lines of the loop resp. of the function's children, the code of all CUs."""
    cus = sorted((n for n in region if isinstance(n, CUNode)), key=lambda n: (n.start_line, n.node_id))
    # the file of the code: a function's id can belong to another file than its body (functions of headers)
    new = CUNode(_fresh_id(pet, cus[0].file_id if cus else parent.file_id, last_numbers))
    new.collapsed = True
    new.collapsed_from = [n.id for n in region]
    new.name = f"collapsed_{parent.name}"
    new.hotspot_type = parent.hotspot_type
    new.source_file_id = parent.source_file_id
    if isinstance(parent, LoopNode):
        new.start_line, new.end_line = parent.start_line, parent.end_line
    else:
        # the lines of the code: a CU without a location (compiler generated code) would stretch them to the whole
        # file, and the TaskGraph indexes every line of a CU for every context holding it
        known = [line for n in cus for line in (n.start_line, n.end_line) if line not in _NO_LINE]
        lines = known if known else [line for n in cus for line in (n.start_line, n.end_line)]
        new.start_line, new.end_line = min(lines), max(lines)
    new.instructions_count = sum(max(n.instructions_count, 0) for n in cus)
    new.return_instructions_count = sum(max(n.return_instructions_count, 0) for n in cus)
    workloads = [n.workload for n in cus if n.workload is not None]
    new.workload = sum(workloads) if workloads else None
    # the TaskGraph maps the dependences of dynamic_dependencies.txt onto the CUs by their instructions and lines
    new.instruction_ids = sorted({i for n in cus for i in n.instruction_ids})
    # by name and definition: several variables of a region can share a name (the i of consecutive loops)
    new.local_vars = list({(v.name, v.defLine): v for n in cus for v in n.local_vars}.values())
    new.global_vars = list({(v.name, v.defLine): v for n in cus for v in n.global_vars}.values())
    new.performs_file_io = any(n.performs_file_io for n in cus)
    new.node_calls = [call for n in cus for call in n.node_calls]
    new.recursive_function_calls = [call for n in cus for call in n.recursive_function_calls]
    return new


def _has_edge(pet: PEGraphX, source: NodeID, target: NodeID, dep: Dependency) -> bool:
    """Whether an equal edge exists: same type and, for dependences, equal in every attribute (instructions, states)."""
    for existing in (pet.g.get_edge_data(source, target) or {}).values():
        other: Dependency = existing["data"]
        if other.etype == dep.etype and (dep.etype != EdgeType.DATA or vars(other) == vars(dep)):
            return True
    return False


def _region(pet: PEGraphX, parent_id: NodeID) -> List[Node]:
    """The nodes a collapse of parent replaces: its children, and a loop itself."""
    parent = pet.node_at(parent_id)
    children = _children(pet, parent_id)
    return children + [parent] if isinstance(parent, LoopNode) else children


def apply_collapse(
    pet: PEGraphX, parent_id: NodeID, last_numbers: Optional[Dict[int, int]] = None
) -> Tuple[NodeID, List[NodeID]]:
    """Replaces the children of parent (and a loop itself) by one collapsed CU; returns its id and the removed ids.

    The new CU hangs where the region hung. Edges into and out of the region are moved to it, once each; successor
    edges inside the region are dropped (a self successor would be a loop for the TaskGraph), dependences inside it
    become self dependences, all of them. pet.collapsed_into records old id -> new id. last_numbers: see _fresh_id.
    """
    parent = pet.node_at(parent_id)
    region = _region(pet, parent_id)
    region_ids = {n.id for n in region}
    new = _collapsed_cu(pet, parent, region, last_numbers)
    pet.g.add_node(new.id, data=new)

    hung_from = _parent(pet, parent_id) if isinstance(parent, LoopNode) else parent_id
    if hung_from is not None:
        pet.g.add_edge(hung_from, new.id, data=Dependency(EdgeType.CHILD))

    edges = [e for n in region for e in pet.g.out_edges(n.id, data="data")]
    edges += [e for n in region for e in pet.g.in_edges(n.id, data="data") if e[0] not in region_ids]
    for source, target, dep in edges:
        if dep.etype == EdgeType.CHILD:
            continue
        source = new.id if source in region_ids else source
        target = new.id if target in region_ids else target
        if dep.etype == EdgeType.SUCCESSOR and source == target:
            continue
        if not _has_edge(pet, source, target, dep):
            pet.g.add_edge(source, target, data=dep)

    pet.g.remove_nodes_from(region_ids)
    for old in region_ids:
        pet.collapsed_into[old] = new.id
    return new.id, [n.id for n in sorted(region, key=lambda n: (n.file_id, n.node_id))]


def _class_name(node: Node) -> str:
    return node.hotspot_type.name if node.hotspot_type is not None else "none"


# fixed-width columns, labels once, so that consecutive rows can be compared. INFO: the numbers of the PET before,
# after every step and after the collapsing; DEBUG: what a step collapsed into which new CU (removed ids, any length,
# last)
_TYPES = {"CUNode": "CUs", "LoopNode": "loops", "FunctionNode": "funcs", "DummyNode": "dummies"}
_CLASSES = ("YES", "MAYBE", "NO", "none")
_NUMBERS_HEADER = (
    f"{'step':>6} | {'removed':>7} | {'nodes':>7}"
    + "".join(f" {label:>7}" for label in _TYPES.values())
    + " |"
    + "".join(f" {'CU ' + name:>8}" for name in _CLASSES)
)
_NODE_HEADER = f"{'type':<12} {'id':<10} {'lines':<15} {'class':<5}"
_TARGET_HEADER = f"{'step':>6} | {_NODE_HEADER} -> {_NODE_HEADER} | removed"


def _node_columns(node: Node) -> str:
    location = f"{node.file_id}:{node.start_line}-{node.end_line}"
    return f"{type(node).__name__:<12} {node.id:<10} {location:<15} {_class_name(node):<5}"


def _count(nodes: List[Node]) -> Counter[str]:
    """The numbers of a row: all nodes, per type and the CUs per class; kept up to date per step from the regions."""
    counts: Counter[str] = Counter(type(n).__name__ for n in nodes)
    counts.update("CU " + _class_name(n) for n in nodes if isinstance(n, CUNode))
    counts["nodes"] = len(nodes)
    return counts


def _numbers(counts: Counter[str], label: str, removed: str = "") -> str:
    return (
        f"{label:>6} | {removed:>7} | {counts['nodes']:>7}"
        + "".join(f" {counts[name]:>7}" for name in _TYPES)
        + " |"
        + "".join(f" {counts['CU ' + name]:>8}" for name in _CLASSES)
    )


def collapse_cold_regions(
    pet: PEGraphX,
    until: HotspotType = HotspotType.MAYBE,
    max_steps: Optional[int] = None,
    keep_unclassified: bool = False,
) -> int:
    """Collapses cold regions of the PET in place, one logged row per step; returns the number of steps.
    Expects the hotspot classes of the nodes to be set (assign_hotspot_types)."""
    logger.debug(_TARGET_HEADER)
    logger.info(f"collapsing until {until.name}" + (", keeping unclassified code" if keep_unclassified else ""))
    logger.info(_NUMBERS_HEADER)
    counts = _count([n for _, n in pet.g.nodes(data="data")])
    logger.info(_numbers(counts, "before"))
    worklist = _Worklist(pet, until, keep_unclassified)
    last_numbers: Dict[int, int] = {}
    steps = 0
    while max_steps is None or steps < max_steps:
        parent_id = worklist.pop()
        if parent_id is None:
            break
        steps += 1
        parent_columns = _node_columns(pet.node_at(parent_id))
        counts.subtract(_count(_region(pet, parent_id)))
        new_id, removed = apply_collapse(pet, parent_id, last_numbers)
        counts.update(_count([pet.node_at(new_id)]))
        hung_from = _parent(pet, new_id)
        if hung_from is not None:
            worklist.update(hung_from)
        logger.debug(f"{steps:>6} | {parent_columns} -> {_node_columns(pet.node_at(new_id))} | {' '.join(removed)}")
        logger.info(_numbers(counts, str(steps), str(len(removed))))
        if not removed:
            warn(f"Collapse step {steps} removed no node, stopping")
            break
    logger.info(_numbers(counts, "after"))
    return steps
