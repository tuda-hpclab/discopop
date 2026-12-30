# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The predicted and the measured speedup of the selection over the number of threads, a plot for each configuration."""

import math
from typing import Any, Sequence, Tuple

from matplotlib.ticker import MaxNLocator

from discopop_library.ProjectManager.plots import interaction, mode_style
from discopop_library.ProjectManager.services.optimizer_selection import FAILURES, VALID
from discopop_library.ProjectManager.services.prediction_evaluation import Evaluation

PREDICTED_COLOR = mode_style.REFERENCE_COLOR
MEASURED_COLOR = mode_style.CONFIG_PALETTE[0]
_MAX_COLUMNS = 3
_COLUMN_PX = 300
_ROW_PX = 230
_TEXT_COLOR = "#3c4048"


def _get_grid(count: int) -> Tuple[int, int]:
    """(rows, columns)"""
    columns = 2 if count == 4 else min(max(count, 1), _MAX_COLUMNS)
    return math.ceil(max(count, 1) / columns), columns


def get_needed_size(evaluations: Sequence[Evaluation]) -> Tuple[int, int]:
    rows, columns = _get_grid(len(evaluations))
    return columns * _COLUMN_PX, rows * _ROW_PX


def render_evaluations(figure: Any, evaluations: Sequence[Evaluation]) -> None:
    """Draw into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    rows, columns = _get_grid(len(evaluations))
    # the same scales everywhere: the configurations can be compared
    speedups = [speedup for e in evaluations for speedup in e.predicted.values()]
    speedups += [point.speedup for e in evaluations for point in e.points if point.status == VALID]
    counts = [count for e in evaluations for count in e.predicted]
    counts += [point.threads for e in evaluations for point in e.points]
    for index, evaluation in enumerate(evaluations):
        ax = figure.add_subplot(rows, columns, index + 1)
        _render(ax, evaluation)
        ax.axhline(1, color=mode_style.REFERENCE_COLOR, linewidth=1, linestyle=":", zorder=0)
        ax.set_ylim(0, 1.2 * max([1.0, *speedups]))
        ax.set_xlim(0.5, max([2, *counts]) + 0.5)
        ax.xaxis.set_major_locator(MaxNLocator(integer=True, steps=[1, 2, 4, 5, 10]))
        mode_style.style_axes(ax)
        ax.set_xlabel("threads", fontsize=mode_style.TICK_LABEL_SIZE)
        if index % columns == 0:
            ax.set_ylabel("speedup", fontsize=mode_style.TICK_LABEL_SIZE)
    interaction.setup_interaction(figure, str)


def _render(ax: Any, evaluation: Evaluation) -> None:
    name = evaluation.configuration + ("" if evaluation.is_own_prediction else " *")
    predicted = evaluation.predicted
    ax.plot(list(predicted), list(predicted.values()), color=PREDICTED_COLOR, linewidth=2, linestyle="--")
    for threads, speedup in predicted.items():
        [marker] = ax.plot(threads, speedup, "o", color=PREDICTED_COLOR, markersize=6 if len(predicted) == 1 else 3)
        interaction.attach(marker, f"{name}, {_format_threads(threads)}: predicted {speedup:.2f}x")

    points = [point for point in evaluation.points if point.status == VALID]
    ax.plot([p.threads for p in points], [p.speedup for p in points], color=MEASURED_COLOR, linewidth=2)
    for point in points:
        text = f"{point.speedup:.2f}x"
        deviation = evaluation.get_deviation(point)
        details = f"{name}, {_format_threads(point.threads)}: measured {text}"
        details += f" (sequential {point.sequential:.3g} s → {point.parallel:.3g} s)"
        if deviation is not None:
            details += f", predicted {predicted[point.threads]:.2f}x"
            percent = round(deviation * 100)
            text += f"\n{percent:+d}%" if percent else "\n±0%"
        [marker] = ax.plot(point.threads, point.speedup, "o", color=MEASURED_COLOR, markersize=7)
        interaction.attach(marker, details)
        if point.threads == 1 and len(points) > 1:
            continue  # close to 1x, and there is no room for the text
        # at the side which is not the one of the other line
        is_above = deviation is None or deviation >= 0
        ax.annotate(
            text,
            (point.threads, point.speedup),
            xytext=(0, 7 if is_above else -7),
            textcoords="offset points",
            ha="center",
            va="bottom" if is_above else "top",
            fontsize=mode_style.ANNOTATION_SIZE,
            color=_TEXT_COLOR,
        )
    title = name
    if evaluation.deviations:
        average = sum(abs(deviation) for deviation in evaluation.deviations) / len(evaluation.deviations)
        title += f": {average:.0%} off"
    elif not evaluation.points:
        title += ": not measured"
    ax.set_title(title, loc="left", fontsize=mode_style.AXIS_LABEL_SIZE)


def _format_threads(threads: int) -> str:
    return f"{threads} thread{'' if threads == 1 else 's'}"


def describe_failures(evaluation: Evaluation) -> str:
    """The numbers of threads the plot has no point for."""
    failed = [
        f"{_format_threads(point.threads)}: {FAILURES.get(point.status, point.status)}"
        for point in evaluation.points
        if point.status != VALID
    ]
    return f"{evaluation.configuration}, {', '.join(failed)}." if failed else ""
