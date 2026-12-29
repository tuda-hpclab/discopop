# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The chart of the predicted selection: the saving per loop and, once it was validated, the measured speedups."""

from typing import Any, List, Sequence

from discopop_library.ProjectManager.plots import interaction, mode_style
from discopop_library.ProjectManager.services.optimizer_selection import RatedLoop, Selection, SelectionMeasurement

SELECTED_COLOR = mode_style.CONFIG_PALETTE[0]
OTHER_COLOR = mode_style.REFERENCE_COLOR
# more loops do not fit; the table lists all
MAX_LOOPS = 15
_BAR_HEIGHT = 0.55
_MIN_ROWS = 7  # a few bars do not fill the height


def shown_loops(loops: Sequence[RatedLoop]) -> List[RatedLoop]:
    """The selected loops first, then the others, each by their saving; the least interesting ones are left out."""
    return sorted(loops, key=lambda loop: (not loop.selected, -loop.saved_share))[:MAX_LOOPS]


def render(figure: Any, selection: Selection, measurements: Sequence[SelectionMeasurement]) -> None:
    """Draw into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    if measurements:
        grid = figure.add_gridspec(1, 2, width_ratios=[3, 2])
        _render_loops(figure.add_subplot(grid[0]), selection)
        _render_measurements(figure.add_subplot(grid[1]), measurements)
    else:
        _render_loops(figure.add_subplot(111), selection)
    interaction.setup_interaction(figure, str)


def _render_loops(ax: Any, selection: Selection) -> None:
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
    _finish(ax, [loop.loop for loop in loops], title, "time saved [%]")
    ax.axvline(0, color=OTHER_COLOR, linewidth=1)
    if any(loop.selected for loop in loops) and not all(loop.selected for loop in loops):
        from matplotlib.patches import Patch

        handles = [Patch(color=SELECTED_COLOR, label="selected"), Patch(color=OTHER_COLOR, label="not selected")]
        mode_style.style_legend(ax.legend(handles=handles, loc="lower right"))


def _render_measurements(ax: Any, measurements: Sequence[SelectionMeasurement]) -> None:
    names = []
    for row, measurement in enumerate(measurements):
        valid = measurement.status == mode_style.STATUS_ORDER[0]
        length = measurement.speedup if valid else 0.0
        [bar] = ax.barh(row, length, _BAR_HEIGHT, color=SELECTED_COLOR if measurement.is_good else OTHER_COLOR)
        interaction.attach(bar, measurement.configuration + ": " + measurement.describe())
        _label_bar(ax, length, row, f"{length:.2f}x" if valid else measurement.describe())
        names.append(measurement.configuration)
    _finish(ax, names, "Measured speedup of the selection", "speedup")
    ax.set_xlim(0, max(1.25, 1.2 * max(m.speedup for m in measurements)))
    ax.axvline(1, color=OTHER_COLOR, linewidth=1.5, linestyle="--")
    ax.annotate(
        "sequential 1x",
        (1, 0),
        xycoords=("data", "axes fraction"),
        xytext=(4, 4),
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


def _finish(ax: Any, names: Sequence[str], title: str, label: str) -> None:
    ax.set_yticks(range(len(names)), names)
    ax.set_ylim(max(len(names), _MIN_ROWS) - 0.4, -0.6)
    ax.margins(x=0.15)
    ax.set_xlabel(label)
    ax.set_title(title, loc="left", fontsize=mode_style.AXIS_LABEL_SIZE)
    mode_style.style_axes(ax)
