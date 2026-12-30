# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The measured overhead of parallel loops and the formula derived from it, as surfaces over threads and iterations."""

from typing import Any, List, Sequence, Tuple

import numpy

from discopop_library.ProjectManager.plots import mode_style
from discopop_library.ProjectManager.plots.cost_chart import format_time
from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import LoopPoint, ParallelLoopModel

np: Any = numpy  # its type stubs are incomplete

OVERHEAD = "Overhead"
SPEEDUP = "Speedup"
SURFACE_COLOR = mode_style.CONFIG_PALETTE[0]
POINT_COLOR = mode_style.CONFIG_PALETTE[1]
_LABEL_COLOR = "#3c4048"
_TICK_COLOR = "#5f6368"
_VIEW = (22, -130)
# us; the noise of the measurements can exceed a small overhead, which has no place on a logarithmic axis
_MIN_OVERHEAD = 1.0
# shown for formulas without measured points
_ITERATIONS = (8, 32, 128, 512, 2048, 8192)
WORKLOADS = (2, 8, 32, 128, 512, 2048)


def render_models(
    figure: Any,
    loops: Sequence[Tuple[str, ParallelLoopModel, Sequence[LoopPoint]]],
    workload: int,
    quantity: str,
) -> None:
    """Draw the loops, given as (title, formula, measured points), with the given ``workload`` per iteration next to
    each other into ``figure`` (cleared first, the view is kept). Caller redraws the canvas. ``quantity``: the overhead
    on a logarithmic axis, or the resulting speedup."""
    view = (figure.axes[0].elev, figure.axes[0].azim) if figure.axes else _VIEW
    figure.clear()
    first: Any = None
    for index, (title, model, points) in enumerate(loops):
        ax: Any = figure.add_subplot(1, len(loops), index + 1, projection="3d")
        ax.view_init(*view)
        if first is None:
            first = ax
        else:
            ax.shareview(first)
        _render(ax, model, [point for point in points if point.workload == workload], workload, quantity)
        # above the plot: the title of 3D axes is inside of them
        figure.text(
            (index + 0.5) / len(loops),
            0.96,
            f"{title}: {quantity.lower()}",
            ha="center",
            va="center",
            fontsize=mode_style.LEGEND_SIZE + 1,
            color=_LABEL_COLOR,
        )
    if first is not None:
        handles, labels = first.get_legend_handles_labels()
        figure.legend(
            handles, labels, loc="outside lower center", ncols=2, fontsize=mode_style.LEGEND_SIZE, frameon=False
        )


def _render(ax: Any, model: ParallelLoopModel, points: Sequence[LoopPoint], workload: int, quantity: str) -> None:
    ax.set_facecolor((0, 0, 0, 0))
    ax.set_box_aspect((1, 1, 0.8), zoom=1.12)
    counts = sorted({point.iterations for point in points}) or list(_ITERATIONS)
    threads, exponents = np.meshgrid(
        np.arange(min((p.threads for p in points), default=2), model.max_threads + 1),
        np.linspace(*np.log2([counts[0], counts[-1]]), 25),
    )
    iterations = 2.0**exponents
    time = workload * model.time_per_workload

    def convert(overhead: Any, sequential: Any, used: Any) -> Any:
        if quantity == OVERHEAD:
            return np.log10(np.maximum(overhead, _MIN_OVERHEAD))
        return sequential / np.maximum(sequential / used + overhead, 1e-9)

    surface = convert(model.get_overhead(threads, time, iterations), time * iterations, threads)
    ax.plot_surface(
        threads,
        exponents,
        surface,
        color=SURFACE_COLOR,
        alpha=0.35,
        linewidth=0.4,
        edgecolor=SURFACE_COLOR,
        label="formula",
    )
    values = surface.ravel().tolist()
    if points:
        x = np.array([point.threads for point in points])
        y = np.log2([point.iterations for point in points])
        measured = convert(
            np.array([point.overhead for point in points]), np.array([point.sequential for point in points]), x
        )
        expected = convert(model.get_overhead(x, time, 2.0**y), time * 2.0**y, x)
        ax.scatter(x, y, measured, color=POINT_COLOR, s=16, depthshade=False, label="measured")
        for position in zip(x, y, measured, expected):
            ax.plot([position[0]] * 2, [position[1]] * 2, position[2:], color=POINT_COLOR, linewidth=0.9)
        values += measured.tolist()

    ax.set_xticks(sorted({point.threads for point in points}) or list(range(2, model.max_threads + 1)))
    ax.set_yticks(np.log2(counts), [f"{count:,}" for count in counts])
    if quantity == OVERHEAD:
        lowest, highest = (float(f(values)) for f in (min, max))
        ticks: List[int] = list(range(int(np.floor(lowest)), int(np.ceil(highest)) + 1))
        ax.set_zticks(ticks, [format_time(10.0**tick) for tick in ticks])
    else:
        ax.set_zlim(0, None)
    ax.tick_params(labelsize=mode_style.ANNOTATION_SIZE, colors=_TICK_COLOR, pad=1)
    for axis, label in ((ax.xaxis, "threads"), (ax.yaxis, "iterations")):
        axis.set_label_text(label, fontsize=mode_style.ANNOTATION_SIZE + 1, color=_LABEL_COLOR)
    for axis in (ax.xaxis, ax.yaxis, ax.zaxis):
        axis.set_pane_color((1, 1, 1, 0.6))
    ax.zaxis.set_tick_params(pad=6)
