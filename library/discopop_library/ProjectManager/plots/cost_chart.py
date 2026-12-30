# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The time of the program over the iterations of a loop, for the exploration of the cost functions."""

from typing import Any, List, Optional, Sequence, Tuple

import numpy

from discopop_library.ProjectManager.plots import interaction, mode_style

np: Any = numpy  # its type stubs are incomplete

SEQUENTIAL_COLOR = mode_style.REFERENCE_COLOR
PARALLEL_COLOR = mode_style.CONFIG_PALETTE[0]
SAMPLES = 60


def format_time(microseconds: float) -> str:
    for limit, unit in ((1e6, "s"), (1e3, "ms")):
        if abs(microseconds) >= limit:
            return f"{microseconds / limit:.3g} {unit}"
    return f"{microseconds:.3g} µs"


def get_samples(current: int, profiled: int) -> Any:
    return np.linspace(1, max(10, 2 * current, 2 * profiled), SAMPLES)


def get_break_even(x_values: Any, sequential: Any, parallel: Any) -> Optional[float]:
    """Where the curves cross first, None if one of them is always the lower one."""
    difference = np.asarray(sequential) - np.asarray(parallel)
    for i in range(len(x_values) - 1):
        if difference[i] * difference[i + 1] < 0:
            share = difference[i] / (difference[i] - difference[i + 1])
            return float(x_values[i] + share * (x_values[i + 1] - x_values[i]))
    return None


def render_costs(
    figure: Any,
    axis: str,
    x_values: Any,
    curves: Sequence[Tuple[str, Any]],
    profiled_curves: Sequence[Any],
    current: int,
    current_costs: Sequence[float],
    profiled: int,
) -> None:
    """Draw the time of the program (us) for the sequential and the parallel version into ``figure`` (cleared first).
    Caller redraws the canvas.

    ``axis``: whose iterations vary; ``profiled_curves``: without the changes of the user, to compare with; empty if
    they are the same."""
    figure.clear()
    ax = figure.add_subplot(111)
    highest = max(float(np.max(costs)) for costs in [c for _, c in curves] + list(profiled_curves))
    scale, unit = (1e6, "s") if highest >= 1e6 else (1e3, "ms") if highest >= 1e3 else (1.0, "µs")
    sampled: List[Any] = [np.broadcast_to(np.asarray(costs, dtype=float), np.shape(x_values)) for _, costs in curves]
    for (label, _), costs, value, color in zip(curves, sampled, current_costs, (SEQUENTIAL_COLOR, PARALLEL_COLOR)):
        ax.plot(x_values, costs / scale, color=color, linewidth=2, label=label)
        [point] = ax.plot(current, value / scale, "o", color=color, markersize=8)
        interaction.attach(point, f"{label}\n{current:,} iterations: {format_time(value)}")
    for index, (costs, color) in enumerate(zip(profiled_curves, (SEQUENTIAL_COLOR, PARALLEL_COLOR))):
        costs = np.broadcast_to(np.asarray(costs, dtype=float), np.shape(x_values))
        label = "without your changes" if index == 0 else "_nolegend_"
        ax.plot(x_values, costs / scale, color=color, linewidth=1.2, linestyle=":", label=label)
    if current != profiled:
        ax.axvline(profiled, color=SEQUENTIAL_COLOR, linewidth=1, linestyle=":")
        _annotate(ax, "profiled", profiled)
    break_even = get_break_even(x_values, *sampled) if len(sampled) == 2 else None
    if break_even is not None:
        ax.axvline(break_even, color=PARALLEL_COLOR, linewidth=1, linestyle="--")
        _annotate(ax, f"break-even: {break_even:,.0f}", break_even)
    ax.set_ylim(0, 1.08 * highest / scale)
    ax.set_xlim(0, float(x_values[-1]))
    mode_style.style_axes(ax)
    ax.set_xlabel(f"iterations of {axis}", fontsize=mode_style.TICK_LABEL_SIZE)
    ax.set_ylabel(f"time of the program [{unit}]", fontsize=mode_style.TICK_LABEL_SIZE)
    ax.legend(loc="lower right", fontsize=mode_style.LEGEND_SIZE)
    interaction.setup_interaction(figure, str)


def _annotate(ax: Any, text: str, x: float) -> None:
    ax.annotate(
        text,
        (x, 1),
        xycoords=("data", "axes fraction"),
        xytext=(4, -12),
        textcoords="offset points",
        fontsize=mode_style.ANNOTATION_SIZE,
        color="#5f6368",
    )
