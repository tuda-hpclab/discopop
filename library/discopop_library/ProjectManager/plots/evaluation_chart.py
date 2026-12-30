# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The predicted (dashed) and the measured speedup of the selection over the number of threads. Every configuration has
a color of its own."""

import html
from typing import Any, Dict, List, Sequence, Tuple

from matplotlib.ticker import MaxNLocator

from discopop_library.ProjectManager.plots import interaction, mode_style
from discopop_library.ProjectManager.services.optimizer_selection import FAILURES, VALID
from discopop_library.ProjectManager.services.prediction_evaluation import Curve, Evaluation

# the prediction for all inputs together, which belongs to no configuration
OVERALL_COLOR = mode_style.REFERENCE_COLOR
NEEDED_SIZE = (480, 280)
_TEXT_COLOR = "#3c4048"


def _get_colors(evaluations: Sequence[Evaluation]) -> Dict[str, str]:
    return mode_style.assign_config_colors([evaluation.configuration for evaluation in evaluations])


def describe_lines(evaluations: Sequence[Evaluation]) -> str:
    """The legend, as rich text."""
    colors = _get_colors(evaluations)
    entries = ["- - predicted", "— measured"]
    for evaluation in evaluations:
        text = html.escape(evaluation.configuration) + ("" if evaluation.is_own_prediction else " *")
        deviations = evaluation.deviations
        if deviations:
            text += f" ({sum(abs(deviation) for deviation in deviations) / len(deviations):.0%} off)"
        elif not evaluation.points:
            text += " (not measured)"
        entries.append(f'<span style="color:{colors[evaluation.configuration]}">■</span> {text}')
    if _uses_overall(evaluations):
        entries.append(f'<span style="color:{OVERALL_COLOR}">■</span> all inputs together')
    return "&nbsp;&nbsp; ".join(entries)


def _uses_overall(evaluations: Sequence[Evaluation]) -> bool:
    return any(not evaluation.is_own_prediction and evaluation.predicted for evaluation in evaluations)


def render_evaluations(figure: Any, evaluations: Sequence[Evaluation]) -> None:
    """Draw into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    ax = figure.add_subplot(111)
    colors = _get_colors(evaluations)
    curves: List[Tuple[str, str, Curve]] = [
        (e.configuration, colors[e.configuration], e.predicted) for e in evaluations if e.is_own_prediction
    ]
    if _uses_overall(evaluations):
        # the same one for all configurations without hotspot data
        overall = next(e.predicted for e in evaluations if not e.is_own_prediction)
        curves.insert(0, ("all inputs together", OVERALL_COLOR, overall))
    for name, color, curve in curves:
        ax.plot(list(curve), list(curve.values()), color=color, linewidth=2, linestyle="--")
        for threads, speedup in curve.items():
            [marker] = ax.plot(threads, speedup, "o", color=color, markersize=6 if len(curve) == 1 else 3)
            interaction.attach(marker, f"{name}, {_format_threads(threads)}: predicted {speedup:.2f}x")
    is_single = sum(bool(evaluation.points) for evaluation in evaluations) == 1
    for evaluation in evaluations:
        _render_points(ax, evaluation, colors[evaluation.configuration], is_single)

    points = [point for evaluation in evaluations for point in evaluation.points]
    speedups = [speedup for _, _, curve in curves for speedup in curve.values()]
    speedups += [point.speedup for point in points if point.status == VALID]
    counts = [count for _, _, curve in curves for count in curve] + [point.threads for point in points]
    ax.axhline(1, color=mode_style.REFERENCE_COLOR, linewidth=1, linestyle=":", zorder=0)
    ax.set_ylim(0, 1.2 * max([1.0, *speedups]))
    ax.set_xlim(0.5, max([2, *counts]) + 0.5)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True, steps=[1, 2, 4, 5, 10]))
    mode_style.style_axes(ax)
    ax.set_xlabel("threads", fontsize=mode_style.TICK_LABEL_SIZE)
    ax.set_ylabel("speedup (dotted: sequential)", fontsize=mode_style.TICK_LABEL_SIZE)
    interaction.setup_interaction(figure, str)


def _render_points(ax: Any, evaluation: Evaluation, color: str, has_labels: bool) -> None:
    """``has_labels``: the texts of several configurations would cover each other, their values are in the tooltips."""
    points = [point for point in evaluation.points if point.status == VALID]
    ax.plot([p.threads for p in points], [p.speedup for p in points], color=color, linewidth=2)
    for point in points:
        text = f"{point.speedup:.2f}x"
        deviation = evaluation.get_deviation(point)
        details = f"{evaluation.configuration}, {_format_threads(point.threads)}: measured {text}"
        details += f" (sequential {point.sequential:.3g} s → {point.parallel:.3g} s)"
        if deviation is not None:
            percent = round(deviation * 100)
            difference = f"{percent:+d}%" if percent else "±0%"
            details += f", predicted {evaluation.predicted[point.threads]:.2f}x ({difference})"
            text += "\n" + difference
        [marker] = ax.plot(point.threads, point.speedup, "o", color=color, markersize=7)
        interaction.attach(marker, details)
        if not has_labels or (point.threads == 1 and len(points) > 1):
            continue  # a single thread is close to 1x, and there is no room for the text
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
