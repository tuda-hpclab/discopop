# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The time of the program over the iterations of a loop, for the exploration of the cost functions."""

from typing import Any, List, Sequence, Tuple

import numpy
from matplotlib.ticker import MaxNLocator

from discopop_library.ProjectManager.plots import interaction, mode_style

np: Any = numpy  # its type stubs are incomplete

SEQUENTIAL_COLOR = mode_style.REFERENCE_COLOR
PARALLEL_COLOR = mode_style.CONFIG_PALETTE[0]
MAX_POINTS = 32
ANNOTATION_COLOR = "#5f6368"


def format_time(microseconds: float) -> str:
    for limit, unit in ((1e6, "s"), (1e3, "ms")):
        if abs(microseconds) >= limit:
            return f"{microseconds / limit:.3g} {unit}"
    return f"{microseconds:.3g} µs"


def get_thread_counts(maximum: int, current: int) -> List[int]:
    """All numbers of threads, or evenly spread ones if these are too many, and those at the steep start of a curve."""
    if maximum <= MAX_POINTS:
        return list(range(1, maximum + 1))
    return sorted({round(n) for n in np.linspace(1, maximum, MAX_POINTS)} | {1, 2, 3, 4, 6, 8, 12, 16, current})


def render_scaling(
    figure: Any,
    threads: Sequence[int],
    curves: Sequence[Tuple[str, Any]],
    reference_curves: Sequence[Any],
    current: int,
    measured: int,
) -> None:
    """Draw the time of the program (us) for the numbers of threads into ``figure`` (cleared first): of the sequential
    version and of the parallel one. Caller redraws the canvas.

    ``current``: the threads to be marked; ``measured``: the formulas are extrapolated beyond this number of threads;
    ``reference_curves``: without the changes of the user, to compare with; empty if they are the same."""
    figure.clear()
    ax = figure.add_subplot(111)
    x_values = np.asarray(threads)

    def spread(costs: Any) -> Any:
        """The sequential version does not depend on the threads."""
        return np.broadcast_to(np.asarray(costs, dtype=float), x_values.shape)

    (sequential_label, sequential), (parallel_label, parallel) = [(label, spread(costs)) for label, costs in curves]
    references = [spread(costs) for costs in reference_curves]
    highest = max(float(np.max(costs)) for costs in [sequential, parallel] + references)
    scale, unit = (1e6, "s") if highest >= 1e6 else (1e3, "ms") if highest >= 1e3 else (1.0, "µs")

    if len(threads) > 1:
        ax.plot(x_values, sequential / scale, color=SEQUENTIAL_COLOR, linewidth=2, label=sequential_label)
    else:
        ax.axhline(sequential[0] / scale, color=SEQUENTIAL_COLOR, linewidth=2, label=sequential_label)
    ax.plot(x_values, parallel / scale, color=PARALLEL_COLOR, linewidth=2, label=parallel_label)
    for x, time, reference in zip(threads, parallel, sequential):
        is_current = x == current
        [point] = ax.plot(x, time / scale, "o", color=PARALLEL_COLOR, markersize=9 if is_current else 5)
        speedup = f" ({reference / time:.2f}x)" if time else ""
        interaction.attach(point, f"{x} thread{'' if x == 1 else 's'}: {format_time(time)}{speedup}")
    for index, (costs, color) in enumerate(zip(references, (SEQUENTIAL_COLOR, PARALLEL_COLOR))):
        label = "without your changes" if index == 0 else "_nolegend_"
        ax.plot(x_values, costs / scale, color=color, linewidth=1.2, linestyle=":", label=label)

    if threads[-1] > measured:
        ax.axvspan(measured, threads[-1] + 1, color=SEQUENTIAL_COLOR, alpha=0.12, linewidth=0, label="extrapolated")
    ax.axvline(current, color=PARALLEL_COLOR, linewidth=1, linestyle="--", zorder=0)
    best = int(np.argmin(parallel))
    if len(threads) > 1 and threads[best] != current and parallel[best] < sequential[best]:
        ax.annotate(
            f"fastest: {threads[best]} threads",
            (threads[best], parallel[best] / scale),
            xytext=(0, -16),
            textcoords="offset points",
            ha="right" if best > len(threads) / 2 else "left",
            fontsize=mode_style.ANNOTATION_SIZE,
            color=ANNOTATION_COLOR,
        )
    ax.set_ylim(0, 1.08 * highest / scale)
    ax.set_xlim(1 - 0.01 * threads[-1] - 0.4, threads[-1] + 0.01 * threads[-1] + 0.4)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True, steps=[1, 2, 4, 5, 10]))
    mode_style.style_axes(ax)
    ax.set_xlabel("threads", fontsize=mode_style.TICK_LABEL_SIZE)
    ax.set_ylabel(f"time of the program [{unit}]", fontsize=mode_style.TICK_LABEL_SIZE)
    ax.legend(loc="lower left", fontsize=mode_style.LEGEND_SIZE)
    interaction.setup_interaction(figure, str)
