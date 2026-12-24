# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Debugging plot of the PET with the hotspot class of every node (cf. PEGraphX.show).

The nodes are laid out as the trees of their CHILD edges (one per function, children in source order). Every node is
a box filled with the color of its hotspot_type (see collapsing.assign_hotspot_types) and framed in the color of its
type. Use: ``show_hotspots(pet)`` opens a window, ``show_hotspots(pet, "pet.svg")`` writes a file.
"""

from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import matplotlib.pyplot as plt  # type: ignore
import networkx as nx  # type: ignore
from matplotlib.figure import Figure  # type: ignore
from matplotlib.lines import Line2D  # type: ignore
from matplotlib.patches import Patch  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.CUNode import CUNode
from discopop_explorer.classes.PEGraph.DummyNode import DummyNode
from discopop_explorer.classes.PEGraph.FunctionNode import FunctionNode
from discopop_explorer.classes.PEGraph.LoopNode import LoopNode
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_library.HostpotLoader.HotspotType import HotspotType

_CLASS_COLORS = {HotspotType.YES: "#ff8a80", HotspotType.MAYBE: "#ffd180", HotspotType.NO: "#80d8ff", None: "#eeeeee"}
_TYPE_COLORS = {FunctionNode: "#cf65ff", LoopNode: "#ff5151", CUNode: "#2B85FD", DummyNode: "grey"}
_EDGE_COLORS = {
    EdgeType.CHILD: "black",
    EdgeType.SUCCESSOR: "green",
    EdgeType.CALLSNODE: "orange",
    EdgeType.PRODUCE_CONSUME: "brown",
    EdgeType.DATA: "red",
}


def _children(pet: PEGraphX, node_id: NodeID, regions_only: bool = False) -> List[NodeID]:
    """The CHILD successors in source order; with regions_only the nearest functions and loops below (through CUs)."""
    children: Set[NodeID] = set()
    stack = [node_id]
    while stack:
        for _, child, data in pet.g.out_edges(stack.pop(), data="data"):
            if data.etype != EdgeType.CHILD or child in children:
                continue
            if regions_only and not isinstance(pet.node_at(child), (FunctionNode, LoopNode)):
                stack.append(child)
            else:
                children.add(child)
    return sorted(children, key=lambda child: (pet.node_at(child).start_line, child))


def tree_layout(
    pet: PEGraphX, roots: Union[None, NodeID, Sequence[NodeID]] = None, regions_only: bool = False
) -> Dict[NodeID, Tuple[float, float]]:
    """Positions along the CHILD edges: y is minus the depth, the leaves are placed side by side in source order and
    a parent above the middle of its children. Only the subtrees of roots (side by side), if given; only functions and
    loops with regions_only."""
    if isinstance(roots, str):  # one node id (a str is a Sequence too)
        starts = [NodeID(roots)]
    elif roots is not None:
        starts = list(roots)
    elif regions_only:
        starts = sorted(n for n in pet.g.nodes if isinstance(pet.node_at(n), FunctionNode))
    else:
        has_parent: Set[NodeID] = {v for _, v, data in pet.g.edges(data="data") if data.etype == EdgeType.CHILD}
        starts = sorted(
            (n for n in pet.g.nodes if n not in has_parent), key=lambda n: (isinstance(pet.node_at(n), DummyNode), n)
        )
    pos: Dict[NodeID, Tuple[float, float]] = {}
    next_x = 0.0

    def place(node_id: NodeID, depth: int) -> None:
        nonlocal next_x
        pos[node_id] = (0.0, 0.0)  # visited
        children = [child for child in _children(pet, node_id, regions_only) if child not in pos]
        for child in children:
            place(child, depth + 1)
        if children:
            x = sum(pos[child][0] for child in children) / len(children)
        else:
            x, next_x = next_x, next_x + 1
        pos[node_id] = (x, -float(depth))

    for node_id in starts:
        if node_id not in pos:
            place(node_id, 0)
    return pos


def show_hotspots(
    pet: PEGraphX,
    file: Optional[str] = None,
    roots: Union[None, NodeID, Sequence[NodeID]] = None,
    data_edges: bool = False,
    regions_only: bool = False,
) -> None:
    """Plots the PET (or the subtrees of roots, side by side) with the hotspot classes; writes file if given,
    otherwise opens a window. DATA edges only if data_edges (there are many); only functions and loops if regions_only
    (a CHILD edge then leads to the nearest function or loop below)."""
    pos = tree_layout(pet, roots, regions_only)
    # a column of 1.5 inches holds a label of 20 characters; one more column on the left for the legend
    columns = max(x for x, _ in pos.values()) + 1
    width = min(600.0, max(6.0, 1.5 * (columns + 1)))
    height = min(600.0, max(4.0, 1.2 * (1 - min(y for _, y in pos.values()))))
    figure: Any = Figure(figsize=(width, height)) if file is not None else plt.figure(figsize=(width, height))
    ax: Any = figure.add_subplot()  # matplotlib's annotations of Axes are incomplete for mypy
    ax.axis("off")
    figure.subplots_adjust(left=0, right=1, bottom=0, top=1)  # the columns get the whole width

    for edge_type, color in _EDGE_COLORS.items():
        if edge_type == EdgeType.DATA and not data_edges:
            continue
        if edge_type == EdgeType.CHILD:
            edges = {(u, v) for u in pos for v in _children(pet, u, regions_only) if v in pos}
        else:
            edges = {(u, v) for u, v, d in pet.g.edges(data="data") if d.etype == edge_type and u in pos and v in pos}
        if edges:
            nx.draw_networkx_edges(pet.g, pos, edgelist=sorted(edges), edge_color=color, ax=ax, node_size=0)

    for node_id, (x, y) in pos.items():
        node = pet.node_at(node_id)
        if isinstance(node, FunctionNode):
            label = f"{node_id}\n{node.name if len(node.name) <= 20 else node.name[:19] + '…'}"
        elif isinstance(node, LoopNode):
            label = f"{node_id}\nlines {node.start_line}-{node.end_line}"
        else:
            label = node_id
        ax.text(
            x,
            y,
            label,
            ha="center",
            va="center",
            fontsize=7,
            zorder=3,
            bbox=dict(
                boxstyle="round",
                facecolor=_CLASS_COLORS[node.hotspot_type],
                edgecolor=_TYPE_COLORS.get(type(node), "black"),
                linewidth=1.5,
            ),
        )

    legend: List[Any] = [
        Patch(facecolor=c, label=t.name if t is not None else "no class") for t, c in _CLASS_COLORS.items()
    ]
    legend += [Patch(facecolor="white", edgecolor=c, linewidth=1.5, label=t.__name__) for t, c in _TYPE_COLORS.items()]
    legend += [
        Line2D([], [], color=c, label=t.name) for t, c in _EDGE_COLORS.items() if t != EdgeType.DATA or data_edges
    ]
    ax.legend(handles=legend, loc="upper left", fontsize=7)
    ax.margins(0.05)
    ax.set_xlim(-1.5, columns - 0.5)

    if file is not None:
        figure.savefig(file, bbox_inches="tight")
    else:
        plt.show()
