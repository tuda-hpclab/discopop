# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The predicted next to the measured speedup of the selection, for every configuration."""

from typing import Any, Sequence

from discopop_library.ProjectManager.plots import interaction, mode_style
from discopop_library.ProjectManager.services.optimizer_selection import VALID
from discopop_library.ProjectManager.services.prediction_evaluation import Evaluation

PREDICTED_COLOR = mode_style.REFERENCE_COLOR
MEASURED_COLOR = mode_style.CONFIG_PALETTE[0]
_BAR_HEIGHT = 0.34
_MIN_ROWS = 4  # a few bars do not fill the height
_ROW_PX = 58
_FRAME_PX = 90  # title and axis


def needed_height(evaluations: Sequence[Evaluation]) -> int:
    return max(len(evaluations), _MIN_ROWS) * _ROW_PX + _FRAME_PX


def render_evaluations(figure: Any, evaluations: Sequence[Evaluation]) -> None:
    """Draw into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    ax = figure.add_subplot(111)
    names = []
    longest = 1.25
    for row, evaluation in enumerate(evaluations):
        name = evaluation.configuration
        if evaluation.predicted is not None:
            text = f"{evaluation.predicted:.2f}x"
            [bar] = ax.barh(row - 0.19, evaluation.predicted, _BAR_HEIGHT, color=PREDICTED_COLOR)
            interaction.attach(bar, f"{name}: predicted {text}")
            _label(ax, evaluation.predicted, row - 0.19, text + ("" if evaluation.is_own_prediction else " *"))
            longest = max(longest, evaluation.predicted)
        measurement = evaluation.measurement
        if measurement is None:
            _label(ax, 0, row + 0.19, "not measured")
        elif measurement.status != VALID:
            _label(ax, 0, row + 0.19, measurement.describe())
        else:
            [bar] = ax.barh(row + 0.19, measurement.speedup, _BAR_HEIGHT, color=MEASURED_COLOR)
            interaction.attach(bar, f"{name}: {measurement.describe()}")
            text = f"{measurement.speedup:.2f}x"
            if evaluation.deviation is not None:
                percent = round(evaluation.deviation * 100)
                text += f" ({percent:+d}%)" if percent else " (±0%)"
            _label(ax, measurement.speedup, row + 0.19, text)
            longest = max(longest, measurement.speedup)
        names.append(name)
    ax.set_yticks(range(len(names)), names)
    ax.set_ylim(max(len(names), _MIN_ROWS) - 0.4, -0.6)
    ax.set_xlim(0, longest * 1.2)
    ax.axvline(1, color=mode_style.REFERENCE_COLOR, linewidth=1.5, linestyle="--")
    ax.set_xlabel("speedup compared to the sequential program (dashed: 1x)")
    ax.set_title("Predicted and measured speedup of the selection", loc="left", fontsize=mode_style.AXIS_LABEL_SIZE)
    mode_style.style_axes(ax)
    interaction.setup_interaction(figure, str)


def _label(ax: Any, length: float, y: float, text: str) -> None:
    ax.annotate(
        text,
        (length, y),
        xytext=(4, 0),
        textcoords="offset points",
        va="center",
        fontsize=mode_style.ANNOTATION_SIZE,
        color="#3c4048",
    )
