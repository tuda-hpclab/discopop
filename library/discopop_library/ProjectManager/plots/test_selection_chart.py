# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from typing import Any, List

import pytest
from matplotlib.figure import Figure

from discopop_library.ProjectManager.plots import selection_chart
from discopop_library.ProjectManager.services.optimizer_selection import RatedLoop, Selection, SelectionMeasurement


def _texts(axes: Any) -> List[str]:
    return [text.get_text() for text in axes.texts]


def test_the_selected_loops_come_first_and_the_rest_is_cut() -> None:
    loops = [RatedLoop(str(i), f"a.cpp:{i} do_all", i in (3, 30), 0.5 - i / 100, ()) for i in range(80)]
    shown = selection_chart.shown_loops(loops)
    assert [loop.suggestion for loop in shown[:3]] == ["3", "30", "0"] and len(shown) == selection_chart.MAX_LOOPS
    figure: Any = Figure()
    selection_chart.render_loops(figure, Selection(tuple(loops), (), ("3", "30")), 60)
    [axes] = figure.axes
    assert "(60 of 80 loops)" in axes.get_title(loc="left")
    few = Selection(tuple(loops[:2]), (), ())
    assert selection_chart.needed_height(few, []) < selection_chart.needed_height(Selection(tuple(loops), (), ()), [])


@pytest.mark.parametrize("count", [2, 15])
def test_the_history_starts_with_the_sequential_program(count: int) -> None:
    figure: Any = Figure()
    selection_chart.render_history(figure, [(f"a.cpp:{i} do_all", 1 - i / 20) for i in range(1, count + 1)])
    [axes] = figure.axes
    assert _texts(axes)[:3] == ["100%", "95%", "90%"]
    names = [label.get_text() for label in axes.get_xticklabels()]
    assert (names[:2] == ["sequential", "+ a.cpp:1"]) == (count == 2)


def test_the_selected_loops_are_shown_together_as_well() -> None:
    loops = [RatedLoop(str(i), f"a.cpp:{i} do_all", i < 2, 0.2, ()) for i in range(3)]
    for selected, names in ((loops, [selection_chart.COMBINED, "a.cpp:0 do_all"]), (loops[2:], ["a.cpp:2 do_all"])):
        figure: Any = Figure()
        selection = Selection(tuple(selected), (), ())
        selection_chart.render_loops(figure, selection, selection_chart.count_rows(selection, []))
        [axes] = figure.axes
        assert [label.get_text() for label in axes.get_yticklabels()][:2] == names
        assert _texts(axes)[0] == ("40%" if len(selected) == 3 else "20%")


def test_the_measured_speedups_are_shown_next_to_the_prediction() -> None:
    loops = (RatedLoop("1", "a.cpp:1 do_all", True, 0.4, ()), RatedLoop("2", "a.cpp:2 do_all", False, -20.0, ()))
    measurements = [
        SelectionMeasurement("large", "valid", 10.0, 5.0),
        SelectionMeasurement("small", "valid", 1.0, 2.0),
        SelectionMeasurement("wrong", "invalid", 1.0, 0.1),
    ]
    selection = Selection(loops, (), ("1",))
    rows = selection_chart.count_rows(selection, measurements)
    figures: List[Any] = [Figure(), Figure()]
    selection_chart.render_loops(figures[0], selection, rows)
    selection_chart.render_measurements(figures[1], measurements, rows)
    [prediction], [measured] = figures[0].axes, figures[1].axes
    assert prediction.get_ylim() == measured.get_ylim()
    # a loop which gets much slower does not hide the others, the label tells the value
    assert min(bar.get_width() for bar in prediction.patches) == -100 and "-2000%" in _texts(prediction)
    assert [bar.get_width() for bar in measured.patches] == [2.0, 0.5, 0.0]
    assert _texts(measured)[:3] == ["2.00x", "0.50x", "wrong output"]
