# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The chart of the predicted selection: the saving per loop and, once it was measured, its speedups."""

from typing import Any, List, Sequence

from discopop_library.ProjectManager.plots import interaction, mode_style
from discopop_library.ProjectManager.services.optimizer_selection import RatedLoop, Selection, SelectionMeasurement

SELECTED_COLOR = mode_style.CONFIG_PALETTE[0]
OTHER_COLOR = mode_style.REFERENCE_COLOR
# drawing more takes too long; the table lists all
MAX_LOOPS = 60
_BAR_HEIGHT = 0.55
_MIN_ROWS = 7  # a few bars do not fill the height
_ROW_PX = 22
_FRAME_PX = 90  # title and axis


def shown_loops(loops: Sequence[RatedLoop]) -> List[RatedLoop]:
    """The selected loops first, then the others, each by their saving; the least interesting ones are left out."""
    return sorted(loops, key=lambda loop: (not loop.selected, -loop.saved_share))[:MAX_LOOPS]


def count_rows(selection: Selection, measurements: Sequence[SelectionMeasurement]) -> int:
    return max(min(len(selection.loops), MAX_LOOPS), len(measurements) + 1, _MIN_ROWS)


def needed_height(selection: Selection, measurements: Sequence[SelectionMeasurement]) -> int:
    """The height in pixels below which the labels of the loops would overlap."""
    return count_rows(selection, measurements) * _ROW_PX + _FRAME_PX


def render(figure: Any, selection: Selection, measurements: Sequence[SelectionMeasurement]) -> None:
    """Draw into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    rows = count_rows(selection, measurements)
    if measurements:
        grid = figure.add_gridspec(1, 2, width_ratios=[3, 2])
        _render_loops(figure.add_subplot(grid[0]), selection, rows)
        _render_measurements(figure.add_subplot(grid[1]), measurements, rows)
    else:
        _render_loops(figure.add_subplot(111), selection, rows)
    interaction.setup_interaction(figure, str)


def _render_loops(ax: Any, selection: Selection, rows: int) -> None:
    loops = shown_loops(selection.loops)
    for row, loop in enumerate(loops):
        # slower than sequential by a multiple says no more than "slower", but would hide the other bars
        length = max(loop.saved_share, -1.0) * 100
        [bar] = ax.barh(row, length, _BAR_HEIGHT, color=SELECTED_COLOR if loop.selected else OTHER_COLOR)
        interaction.attach(bar, f"{loop.loop} (id {loop.suggestion})\n{loop.saved_share:.1%}: {loop.reason}")
        _label_bar(ax, length, row, f"{loop.saved_share:.0%}")
    title = "Predicted time saving compared to sequential execution"
    if len(selection.loops) > len(loops):
        title += f" ({len(loops)} of {len(selection.loops)} loops)"
    _finish(ax, [loop.loop for loop in loops], title, "time saved [%]", rows)
    ax.axvline(0, color=OTHER_COLOR, linewidth=1)


def _render_measurements(ax: Any, measurements: Sequence[SelectionMeasurement], rows: int) -> None:
    names = []
    for row, measurement in enumerate(measurements):
        valid = measurement.status == mode_style.STATUS_ORDER[0]
        length = measurement.speedup if valid else 0.0
        [bar] = ax.barh(row, length, _BAR_HEIGHT, color=SELECTED_COLOR if measurement.is_good else OTHER_COLOR)
        interaction.attach(bar, measurement.configuration + ": " + measurement.describe())
        _label_bar(ax, length, row, f"{length:.2f}x" if valid else measurement.describe())
        names.append(measurement.configuration)
    _finish(ax, names, "Measured speedup of the selection", "speedup", rows)
    ax.set_xlim(0, max(1.25, 1.2 * max(m.speedup for m in measurements)))
    ax.axvline(1, color=OTHER_COLOR, linewidth=1.5, linestyle="--")
    ax.annotate(
        "sequential 1x",
        (1, len(measurements)),
        xytext=(4, 0),
        va="center",
        textcoords="offset points",
        fontsize=mode_style.ANNOTATION_SIZE,
        color="#5f6368",
    )


def _label_bar(ax: Any, length: float, row: int, text: str) -> None:
    ax.annotate(
        text,
        (length, row),
        xytext=(4 if length >= 0 else -4, 0),
        textcoords="offset points",
        va="center",
        ha="left" if length >= 0 else "right",
        fontsize=mode_style.ANNOTATION_SIZE,
        color="#3c4048",
    )


def _finish(ax: Any, names: Sequence[str], title: str, label: str, rows: int) -> None:
    ax.set_yticks(range(len(names)), names)
    ax.set_ylim(rows - 0.4, -0.6)
    ax.margins(x=0.15)
    ax.set_xlabel(label)
    ax.set_title(title, loc="left", fontsize=mode_style.AXIS_LABEL_SIZE)
    mode_style.style_axes(ax)
