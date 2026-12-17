# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from typing import Dict, List, Optional, Tuple, Set, Any, cast

import networkx as nx  # type: ignore
import jsonpickle  # type: ignore
from matplotlib.axes import Axes
from matplotlib.patches import Rectangle
import matplotlib.lines as mlines

from discopop_explorer.classes.TaskGraph.TaskGraph import TaskGraph
from discopop_explorer.classes.TaskGraph.Contexts.Context import Context
from discopop_explorer.classes.TaskGraph.TGNode import TGNode
from discopop_explorer.enums.DepOrigin import DepOrigin
from discopop_explorer.classes.TaskGraph.Contexts.WorkContext import WorkContext

from discopop_gui.Enums.EdgeType import EdgeType as TreeEdgeType
from discopop_gui.Objects.Frames.CanvasViewerWithTrees import CanvasViewerWithTrees


class TaskGraphForGUI:
    graph: nx.MultiDiGraph
    contexts: List[Context]
    positions: Dict[TGNode, Tuple[float, float]]
    work_context_labels: Dict[int, str]

    def _rehash_context_sets(self, contexts_to_rehash: List[Context]) -> None:
        for context in contexts_to_rehash:
            context.contained_contexts = {contained_context for contained_context in context.contained_contexts}
            context.outgoing_dependencies = {dependency for dependency in context.outgoing_dependencies}
            context.incoming_dependencies = {dependency for dependency in context.incoming_dependencies}

    def plot(self, axis: Axes, highlight_nodes: Optional[List[TGNode]] = None) -> None:
        graph = self.graph

        # signal.signal(signal.SIGINT, signal.SIG_DFL)

        # TODO implement custon positioning for cases where only contexts are printed
        # positions = nx.nx_pydot.pydot_layout(graph, prog="dot")
        positions = self.positions

        # draw context patches
        min_patch_width = 1.0

        ax = axis

        for ctx in self.contexts:
            # calculate bounding box
            x_min = None
            x_max = None
            y_min = None
            y_max = None

            for ctx_node in ctx.get_contained_nodes(inclusive=True):
                if not graph.has_node(ctx_node):  # in case subgraphs are plotted
                    continue

                x, y = positions[ctx_node]

                if x_min is None:
                    x_min = x
                else:
                    x_min = min(x_min, x)

                if x_max is None:
                    x_max = x
                else:
                    x_max = max(x_max, x)

                if y_min is None:
                    y_min = y
                else:
                    y_min = min(y_min, y)

                if y_max is None:
                    y_max = y
                else:
                    y_max = max(y_max, y)

            if x_min is None:
                continue

            if x_max is None:
                continue

            if y_min is None:
                continue

            if y_max is None:
                continue

            # draw bounding box
            x_span = x_max - x_min
            y_span = y_max - y_min

            # force minimum x_span
            if x_span < min_patch_width:
                difference = min_patch_width - x_span
                x_span = min_patch_width
                x_min = x_min - (difference / 2)

            axis.add_patch(  # type: ignore
                Rectangle(
                    (x_min, y_min),
                    width=x_span,
                    height=y_span,
                    linewidth=1,
                    edgecolor=ctx.get_plot_border_color(),
                    facecolor=ctx.get_plot_face_color(),
                    alpha=ctx.get_plot_face_alpha(),
                )
            )

        # TODO add option to show contexts only
        # draw regular nodes
        if highlight_nodes is None:
            nx.draw_networkx_nodes(graph, positions, ax=ax)
        else:
            nx.draw_networkx_nodes(
                graph, positions, nodelist=[n for n in graph.nodes() if n not in highlight_nodes], ax=ax
            )

        # draw highlighted nodes
        if highlight_nodes is not None:
            nx.draw_networkx_nodes(graph, positions, nodelist=highlight_nodes, node_color="red", ax=ax)

        # draw edges
        nx.draw_networkx_edges(graph, positions, ax=ax)

        # get node labels
        labels = {}

        for node in graph.nodes():
            labels[node] = node.get_label()

        nx.draw_networkx_labels(graph, positions, labels, font_size=7, ax=ax)
        self.plotting_graph_buffer = graph
        self.plotting_postions_buffer = positions

        # plt.pause(0.01)

    def plot_context_graph(self, axis: Axes) -> None:
        ctx_graph = nx.MultiDiGraph()

        for ctx in self.contexts:
            ctx_graph.add_node(ctx)

        # add contained edges for positioning
        for ctx in self.contexts:
            for contained_ctx in ctx.contained_contexts:
                ctx_graph.add_edge(ctx, contained_ctx)

        # add successor edges for positioning
        for ctx in self.contexts:
            if ctx.successor is not None:
                ctx_graph.add_edge(ctx, ctx.successor)

        # calculate layout
        positions = nx.nx_pydot.pydot_layout(ctx_graph, prog="dot")

        # remove successor edges for plotting contained edges
        for ctx in self.contexts:
            if ctx.successor is not None:
                ctx_graph.remove_edge(ctx, ctx.successor)

        # draw nodes
        node_colors = [ctx.get_plot_face_color() for ctx in self.contexts]
        nx.draw_networkx_nodes(ctx_graph, positions, nodelist=self.contexts, node_color=node_colors, ax=axis)

        # draw contained edges
        nx.draw_networkx_edges(ctx_graph, positions, ax=axis)

        # remove contained edges
        to_be_removed: List[Tuple[Any, Any]] = []

        for edge in ctx_graph.edges:
            to_be_removed.append(edge)

        for tbr in to_be_removed:
            ctx_graph.remove_edge(tbr[0], tbr[1])

        # draw successor edges
        for ctx in self.contexts:
            if ctx.successor is not None:
                ctx_graph.add_edge(ctx, ctx.successor)

        nx.draw_networkx_edges(ctx_graph, positions, edge_color="green", ax=axis)

        # remove successor edges
        to_be_removed = []

        for edge in ctx_graph.edges:
            to_be_removed.append(edge)

        for tbr in to_be_removed:
            ctx_graph.remove_edge(tbr[0], tbr[1])

        # draw static dependency edges
        for ctx in self.contexts:
            targets: Set[Any] = set()

            for outgoing_dependency in ctx.outgoing_dependencies:
                if outgoing_dependency[1].origin == DepOrigin.STATIC_ANALYSIS:
                    targets.add(outgoing_dependency[0])
                if outgoing_dependency[1].origin is None:
                    raise ValueError("HERE")

            for target in targets:
                ctx_graph.add_edge(ctx, target)

        nx.draw_networkx_edges(
            ctx_graph,
            positions,
            edge_color="blue",
            ax=axis,
            connectionstyle="arc3,rad=0.3",
        )

        # remove dependency edges
        to_be_removed = []
        for edge in ctx_graph.edges:
            to_be_removed.append(edge)

        for tbr in to_be_removed:
            ctx_graph.remove_edge(tbr[0], tbr[1])

        # draw dynamic dependency edges
        for ctx in self.contexts:
            targets_dyn: Set[Any] = set()

            for outgoing_dependency in ctx.outgoing_dependencies:
                if outgoing_dependency[1].origin == DepOrigin.DYNAMIC_ANALYSIS:
                    targets.add(outgoing_dependency[0])
                if outgoing_dependency[1].origin is None:
                    raise ValueError("HERE")

            for target in targets_dyn:
                ctx_graph.add_edge(ctx, target)

        nx.draw_networkx_edges(
            ctx_graph,
            positions,
            edge_color="red",
            ax=axis,
            connectionstyle="arc3,rad=0.2",
        )

        # draw labels
        labels: Dict[Any, str] = {}

        for ctx in self.contexts:
            if isinstance(ctx, WorkContext):
                labels[ctx] = self.work_context_labels[ctx.creation_index]
            else:
                labels[ctx] = ctx.get_label()

        nx.draw_networkx_labels(ctx_graph, positions, labels, font_size=7, ax=axis)

        # define legend
        black_line = mlines.Line2D([], [], color="black", markersize=15, label="contained")  # marker='*',
        red_line = mlines.Line2D([], [], color="red", markersize=15, label="dynamic dep")  # marker='*',
        blue_line = mlines.Line2D([], [], color="blue", markersize=15, label="static dep")  # marker='*',

        green_line = mlines.Line2D(
            [],
            [],
            color="green",
            markersize=15,
            label="successor",
        )  # marker='*',

        axis.legend(
            loc="upper left", handles=[black_line, red_line, blue_line, green_line]
        )  # labels=["control", "data", "control + data", "imaginary"], labelcolor=["black", "red", "blue", "green"], )

    def plot_context_debug_graph(self, axis: Axes) -> None:
        ctx_graph = nx.MultiDiGraph()

        for ctx in self.contexts:
            ctx_graph.add_node(ctx)
            for ctx_cont_node in ctx.contained_nodes:
                ctx_graph.add_node(ctx_cont_node)

        # add contained edges for positioning
        for ctx in self.contexts:
            for contained_ctx in ctx.contained_contexts:
                ctx_graph.add_edge(ctx, contained_ctx)
            for ctx_cont_node in ctx.contained_nodes:
                ctx_graph.add_edge(ctx, ctx_cont_node)

        # calculate layout
        positions = nx.nx_pydot.pydot_layout(ctx_graph, prog="dot")

        # draw nodes
        nx.draw_networkx_nodes(ctx_graph, positions, nodelist=self.contexts, node_color="orange", ax=axis)
        nx.draw_networkx_nodes(
            ctx_graph,
            positions,
            nodelist=[n for n in ctx_graph.nodes if n not in self.contexts],
            node_color="cyan",
            ax=axis,
        )

        # draw contained edges
        nx.draw_networkx_edges(ctx_graph, positions, ax=axis)

        # draw dependency edges
        tbr = []

        for edge in ctx_graph.edges:
            tbr.append(edge)

        for edge in tbr:
            ctx_graph.remove_edge(edge[0], edge[1])

        for ctx in self.contexts:
            for deps in ctx.outgoing_dependencies:
                ctx_graph.add_edge(ctx, deps[0])

        nx.draw_networkx_edges(ctx_graph, positions, edge_color="red", ax=axis)

        # draw labels
        labels = {}

        for node in ctx_graph.nodes:
            labels[node] = node.get_label()

        nx.draw_networkx_labels(ctx_graph, positions, labels, font_size=7, ax=axis)

    def new_plot_context_debug_graph(self, canvas: CanvasViewerWithTrees) -> None:
        ctx_graph = nx.MultiDiGraph()

        for ctx in self.contexts:
            ctx_graph.add_node(ctx)

            for node in ctx.contained_nodes:
                ctx_graph.add_node(node)

        for ctx in self.contexts:
            for contained_ctx in ctx.contained_contexts:
                ctx_graph.add_edge(
                    ctx,
                    contained_ctx,
                    edge_type=TreeEdgeType.MAIN,
                )

            for node in ctx.contained_nodes:
                ctx_graph.add_edge(
                    ctx,
                    node,
                    edge_type=TreeEdgeType.MAIN,
                )

        for ctx in self.contexts:
            for dep in ctx.outgoing_dependencies:
                ctx_graph.add_edge(
                    ctx,
                    dep[0],
                    edge_type=TreeEdgeType.DEPENDENCY,
                )

        canvas.build_initial(ctx_graph)

    def serialize(self) -> str:
        return cast(
            str,
            jsonpickle.encode(
                {
                    "graph": self.graph,
                    "positions": self.positions,
                    "contexts": self.contexts,
                    "work_context_labels": self.work_context_labels,
                },
                keys=True,
            ),
        )

    def deserialize(self, full: bool, content: str) -> None:
        if full:
            task_graph: TaskGraph = jsonpickle.decode(content, keys=True)
            self.graph = task_graph.graph
            self.positions = task_graph.quick_layout(self.graph)
            self.contexts = task_graph.contexts
            self._rehash_context_sets(self.contexts)
            self.work_context_labels = task_graph.get_work_context_labels()
        else:
            decoded_content = jsonpickle.decode(content, keys=True)

            if not isinstance(decoded_content, dict):
                raise TypeError("Partial task graph content must decode to a dictionary.")

            self.graph = decoded_content["graph"]
            self.positions = decoded_content["positions"]
            self.contexts = decoded_content["contexts"]
            self._rehash_context_sets(self.contexts)
            self.work_context_labels = decoded_content["work_context_labels"]
