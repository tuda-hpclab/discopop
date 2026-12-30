# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The charts of the predicted selection: the saving per loop and, once it was measured, its speedups."""

from typing import Any, List, Sequence, Tuple

from discopop_library.ProjectManager.plots import interaction, mode_style
from discopop_library.ProjectManager.services.optimizer_selection import RatedLoop, Selection, SelectionMeasurement

SELECTED_COLOR = mode_style.CONFIG_PALETTE[0]
OTHER_COLOR = mode_style.REFERENCE_COLOR
COMBINED = "selected, combined"
# drawing more takes too long; the table lists all
MAX_LOOPS = 60
_BAR_HEIGHT = 0.55
_MAX_NAMED_STEPS = 10  # of the history; the names of more would overlap
_MIN_ROWS = 7  # a few bars do not fill the height
_ROW_PX = 22
_FRAME_PX = 90  # title and axis


def shown_loops(loops: Sequence[RatedLoop]) -> List[RatedLoop]:
    """The selected loops first, then the others, each by their saving; the least interesting ones are left out."""
    return sorted(loops, key=lambda loop: (not loop.selected, -loop.saved_share))[:MAX_LOOPS]


def count_rows(selection: Selection, measurements: Sequence[SelectionMeasurement]) -> int:
    return max(min(len(selection.loops), MAX_LOOPS) + _count_combined(selection), len(measurements) + 1, _MIN_ROWS)


def _count_combined(selection: Selection) -> int:
    """The rows for all selected loops together, above the single loops."""
    return int(any(loop.selected for loop in selection.loops))


def needed_height(selection: Selection, measurements: Sequence[SelectionMeasurement]) -> int:
    """The height in pixels below which the labels of the loops would overlap."""
    return count_rows(selection, measurements) * _ROW_PX + _FRAME_PX


def render_loops(figure: Any, selection: Selection, rows: int) -> None:
    """Draw the predicted savings into ``figure`` (cleared first). Caller redraws the canvas.

    ``rows``: see :func:`count_rows`; the same for both charts, so their bars are equally thick next to each other.
    """
    figure.clear()
    ax = figure.add_subplot(111)
    loops = shown_loops(selection.loops)
    first = _count_combined(selection)
    if first:
        saving = selection.saved_share
        count = sum(loop.selected for loop in selection.loops)
        [bar] = ax.barh(0, saving * 100, _BAR_HEIGHT, color=SELECTED_COLOR)
        interaction.attach(bar, f"The {count} selected loops together: {saving:.1%}")
        _label_bar(ax, saving * 100, 0, f"{saving:.0%}")
        ax.axhline(0.5, color=OTHER_COLOR, linewidth=1)
    for row, loop in enumerate(loops, first):
        # slower than sequential by a multiple says no more than "slower", but would hide the other bars
        length = max(loop.saved_share, -1.0) * 100
        [bar] = ax.barh(row, length, _BAR_HEIGHT, color=SELECTED_COLOR if loop.selected else OTHER_COLOR)
        interaction.attach(bar, f"{loop.loop} (id {loop.suggestion})\n{loop.saved_share:.1%}: {loop.reason}")
        _label_bar(ax, length, row, f"{loop.saved_share:.0%}")
    title = "Predicted time saving compared to sequential execution"
    if len(selection.loops) > len(loops):
        title += f" ({len(loops)} of {len(selection.loops)} loops)"
    _finish(ax, [COMBINED] * first + [loop.loop for loop in loops], title, "time saved [%]", rows)
    if first:
        ax.get_yticklabels()[0].set_fontweight("bold")
    ax.axvline(0, color=OTHER_COLOR, linewidth=1)
    interaction.setup_interaction(figure, str)


def render_measurements(figure: Any, measurements: Sequence[SelectionMeasurement], rows: int) -> None:
    """Draw the measured speedups into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    ax = figure.add_subplot(111)
    names = []
    for row, measurement in enumerate(measurements):
        valid = measurement.status == mode_style.STATUS_ORDER[0]
        length = measurement.speedup if valid else 0.0
        [bar] = ax.barh(row, length, _BAR_HEIGHT, color=SELECTED_COLOR if measurement.is_good else OTHER_COLOR)
        interaction.attach(bar, measurement.configuration + ": " + measurement.describe())
        _label_bar(ax, length, row, f"{length:.2f}x" if valid else measurement.describe())
        names.append(measurement.configuration)
    _finish(ax, names, "Measured speedup", "speedup", rows)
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
    interaction.setup_interaction(figure, str)


def render_history(figure: Any, steps: Sequence[Tuple[str, float]]) -> None:
    """Draw the best solution after every step of the prediction (the added loop and the time relative to the sequential
    program) into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    ax = figure.add_subplot(111)
    shares = [100.0] + [share * 100 for _, share in steps]
    numbers = list(range(len(shares)))
    ax.axhline(100, color=OTHER_COLOR, linewidth=1.5, linestyle="--")
    # a loop takes effect at its step, the last value is held a bit
    ax.step(numbers + [len(steps) + 0.5], shares + shares[-1:], where="post", color=SELECTED_COLOR, linewidth=2)
    for number, share in zip(numbers, shares):
        [point] = ax.plot(number, share, "o", color=SELECTED_COLOR, markersize=6)
        name = steps[number - 1][0] if number else "sequential program"
        interaction.attach(point, f"{name}\n{share:.1f}% of the time of the sequential program")
        ax.annotate(
            f"{share:.0f}%",
            (number, share),
            xytext=(4, 5),
            textcoords="offset points",
            fontsize=mode_style.ANNOTATION_SIZE,
            color="#3c4048",
        )
    if len(steps) <= _MAX_NAMED_STEPS:
        ax.set_xticks(numbers, ["sequential"] + [f"+ {name.split(' ')[0]}" for name, _ in steps])
    else:
        ax.xaxis.get_major_locator().set_params(integer=True)
        ax.set_xlabel("number of loops")
    ax.set_xlim(-0.2, len(steps) + 0.5)
    ax.set_ylim(0, 112)
    ax.set_ylabel("predicted time [%]")
    ax.set_title("Best solution compared to the sequential program", loc="left", fontsize=mode_style.AXIS_LABEL_SIZE)
    mode_style.style_axes(ax)
    interaction.setup_interaction(figure, str)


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
    ax.margins(x=0.2)  # room for the labels of the bars
    ax.set_xlabel(label)
    ax.set_title(title, loc="left", fontsize=mode_style.AXIS_LABEL_SIZE)
    mode_style.style_axes(ax)
