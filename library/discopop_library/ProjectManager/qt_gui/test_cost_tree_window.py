# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from typing import Any, Dict, List

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTreeWidgetItem
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.cost_tree_window import PARALLEL, SEQUENTIAL, CostTreeWindow
from discopop_library.ProjectManager.services.cost_tree import CostTree
from discopop_library.ProjectManager.services.test_cost_tree import NO_MODELS, make_data, make_models


@pytest.fixture
def window(qtbot: QtBot) -> CostTreeWindow:
    window = CostTreeWindow(CostTree(make_data()))
    qtbot.addWidget(window)
    return window


def _find(window: CostTreeWindow, name: str) -> QTreeWidgetItem:
    window.find_edit.setText(name)
    window.find_next()
    item = window.tree.currentItem()
    assert item is not None and item.text(0) == name
    return item


def _texts(item: QTreeWidgetItem) -> List[str]:
    return [item.text(column) for column in range(6)]


def test_it_starts_with_the_predicted_selection(window: CostTreeWindow) -> None:
    assert "with 1 suggestion 2.91 ms" in window.summary.text() and "sequential 11.1 ms" in window.summary.text()
    assert not window.reset_button.isEnabled() and window.banner.isHidden()
    assert _texts(_find(window, "a.cpp:4"))[1:4] == ["100", "140 do_all", "9.0%"]


def test_changed_iterations_are_shown_at_every_position(window: CostTreeWindow) -> None:
    _find(window, "a.cpp:4")
    window.iterations_spin.setValue(200)
    assert "sequential 22.1 ms" in window.summary.text() and window.reset_button.isEnabled()

    items = window.tree.findItems("a.cpp:4", Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
    assert [item.text(1) for item in items] == ["200", "200"]  # in both calls of the function
    window.reset()
    assert window.iterations == {} and "sequential 11.1 ms" in window.summary.text()


def test_the_suggestion_of_a_loop_can_be_changed(window: CostTreeWindow) -> None:
    item = _find(window, "a.cpp:4")
    window.option_combo.setCurrentIndex(0)
    assert window.options == set() and item.text(2) == "(2 available)"
    window.option_combo.setCurrentIndex(2)
    assert window.options == {41}
    _find(window, "a.cpp:2")
    window.option_combo.setCurrentIndex(1)
    assert window.options == {20, 41}
    # both are parallel, one inside of the other
    assert not window.banner.isHidden() and "a.cpp:4" in window.banner.text()


def test_the_suggestions_can_be_reset_without_the_iterations(window: CostTreeWindow) -> None:
    window.iterations_spin.setValue(200)
    assert not window.reset_options_button.isEnabled() and window.reset_button.isEnabled()
    window.option_combo.setCurrentIndex(0)
    window.reset_options_button.click()
    assert window.options == {40} and window.iterations == {4: 200}
    assert window.option_combo.currentText() == "140 do_all" and not window.reset_options_button.isEnabled()


def test_loops_with_the_same_iterations_can_be_linked(qtbot: QtBot) -> None:
    data = make_data()
    data["nodes"]["5"]["iterations"] = 100
    window = CostTreeWindow(CostTree(data))
    qtbot.addWidget(window)
    _find(window, "a.cpp:4")
    window.linked_check.setChecked(True)
    window.iterations_spin.setValue(50)
    assert window.iterations == {4: 50, 5: 50}
    window.iterations_spin.setValue(100)
    assert window.iterations == {}
    _find(window, "a.cpp:2")
    assert window.linked_check.isHidden()


def test_small_parts_are_other_code_until_they_are_searched(qtbot: QtBot) -> None:
    data = make_data()
    data["nodes"]["6"] = {"kind": "function", "name": "tiny"}
    data["definitions"]["p6"] = [[0.5]]
    data["definitions"]["p1"].append([1.0, "p6"])
    window = CostTreeWindow(CostTree(data))
    qtbot.addWidget(window)
    root = window.tree.topLevelItem(0)
    assert root is not None
    other = root.child(root.childCount() - 1)
    assert other is not None
    assert other.text(0) == "other code and 1 small part" and other.text(4) == "50.5 µs"

    item = _find(window, "tiny")
    assert not item.isHidden() and other.text(0) == "other code" and other.text(4) == "50 µs"
    _find(window, "a.cpp:2")
    window.iterations_spin.setValue(9)
    assert item.isHidden()
    window.small_check.setChecked(True)
    assert not item.isHidden()


def _get_plot(window: CostTreeWindow) -> Dict[str, List[List[float]]]:
    """The x and y values of the lines."""
    axes = window.figure.axes[0]
    assert axes.get_xlabel() == "threads"
    lines = {line.get_label(): line for line in axes.get_lines() if not line.get_label().startswith("_")}
    return {label: [list(line.get_xdata()), list(line.get_ydata())] for label, line in lines.items()}


def test_the_plot_shows_the_scaling(qtbot: QtBot) -> None:
    window = CostTreeWindow(CostTree({**make_data(), "parallel_loop_models": make_models()}))
    qtbot.addWidget(window)
    plot = _get_plot(window)
    assert list(plot) == [SEQUENTIAL, PARALLEL] and plot[PARALLEL][0] == list(range(1, 9))
    assert set(plot[SEQUENTIAL][1]) == {11.05}
    assert plot[PARALLEL][1][3] == pytest.approx((50 + 11 * (1000 / 4 + 250 + 4)) / 1000)
    assert "for 4 threads" in window.scaling_label.text() and window.measure_button.isHidden()

    # selecting a loop does not change the plot, its iterations do: the old curves stay for comparison
    _find(window, "a.cpp:2")
    assert _get_plot(window) == plot
    window.iterations_spin.setValue(20)
    changed = _get_plot(window)
    assert "without your changes" in changed and max(changed[PARALLEL][1]) > max(plot[PARALLEL][1])
    window.reset_button.click()
    assert _get_plot(window) == plot


def test_the_threads_can_be_changed(qtbot: QtBot) -> None:
    window = CostTreeWindow(CostTree({**make_data(), "parallel_loop_models": make_models()}))
    qtbot.addWidget(window)
    plot, slider = _get_plot(window), window.threads_slider
    assert "on 4 threads" in window.summary.text() and not window.reset_button.isEnabled()

    window.threads_spin.setValue(2)
    # 50 us + 11 * (1000 us / 2 + 250 us + 2 us)
    assert "8.32 ms" in window.summary.text() and "on 2 threads" in window.summary.text()
    assert "/ 2 (threads)" in window.formula_label.text() and _find(window, "main").text(5) == "8.32 ms"
    assert _get_plot(window) == plot and "measured with up to" not in window.scaling_label.text()

    # beyond the measured threads, the plot grows
    slider.setValue(slider.maximum())
    qtbot.waitUntil(lambda: window.threads == 128)
    counts = _get_plot(window)[PARALLEL][0]
    assert counts[:4] == [1, 2, 3, 4] and counts[-1] == 128 and "up to 8 threads" in window.scaling_label.text()
    assert "extrapolated" in window.figure.axes[0].get_legend_handles_labels()[1]
    window.threads_spin.setValue(1000)  # beyond the slider
    assert window.threads == 1000 and slider.value() == slider.maximum()

    window.reset_button.click()
    assert window.threads == 4 and _get_plot(window) == plot and window.threads_spin.value() == 4


def test_the_computer_can_be_measured(qtbot: QtBot, dialog_answers: DialogRecorder) -> None:
    """Without the formulas, only the threads of the prediction are known."""
    results: List[Any] = [RuntimeError("no OpenMP"), make_models(2), make_models()]
    busy, measured = [True], []

    def measure() -> Dict[str, Any]:
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return dict(result)

    window = CostTreeWindow(CostTree(make_data()), measure, lambda: busy[0], lambda: measured.append(True))
    qtbot.addWidget(window)
    assert _get_plot(window)[PARALLEL][0] in ([4], [])
    assert (
        window.threads_row.isHidden()
        and "only measured for 4 threads" in window.scaling_label.text()
        and not window.measure_button.isHidden()
    )

    window.measure_button.click()
    assert len(results) == 3 and "Wait until" in dialog_answers.messages("show_error")[-1]
    busy[0] = False
    for message in ("no OpenMP", "more than there are CPUs"):
        window.measure_button.click()
        assert not window.measure_button.isEnabled()
        qtbot.waitUntil(window.measure_button.isEnabled)
        assert message in dialog_answers.messages("show_error")[-1]
    window.measure_button.click()
    qtbot.waitUntil(window.measure_button.isHidden)
    assert len(_get_plot(window)[PARALLEL][0]) == 8 and len(measured) == 2
    assert "(threads)" in window.formula_label.text()


def test_values_entered_by_hand_are_not_measured(window: CostTreeWindow) -> None:
    assert window.measure_button.isHidden() and "entered by hand" in window.scaling_label.text()


def test_a_loop_with_few_iterations(window: CostTreeWindow) -> None:
    window.iterations_spin.setValue(3)
    assert "/ 3 (one iteration per thread)" in window.formula_label.text()


def test_a_selected_function_keeps_the_loop(window: CostTreeWindow) -> None:
    _find(window, "work")
    assert window.loop == 4 and window.loop_label.text() == "Loop a.cpp:4"
    window.find_edit.setText("missing")
    window.find_next()
    assert window.find_label.text() == "not found"


def test_the_iterations_can_be_changed_with_the_slider(window: CostTreeWindow, qtbot: QtBot) -> None:
    slider = window.iterations_slider
    profiled = slider.value()
    slider.setValue(slider.maximum())
    qtbot.waitUntil(lambda: window.iterations == {4: 10000})
    slider.setValue(slider.minimum())
    # the last position counts, also if another loop is selected before it was evaluated
    _find(window, "a.cpp:2")
    assert window.iterations == {4: 1}
    _find(window, "a.cpp:4")
    assert slider.value() == slider.minimum()
    slider.setValue(profiled + 3)
    qtbot.waitUntil(lambda: window.iterations == {})

    window.iterations_spin.setValue(10**9)  # beyond the slider
    assert window.iterations == {4: 10**9} and slider.value() == slider.maximum()


def test_a_program_without_loops(qtbot: QtBot) -> None:
    nodes = {"1": {"kind": "function", "name": "main"}}
    window = CostTreeWindow(
        CostTree({"main": 1, "nodes": nodes, "definitions": {"p1": [[5.0]]}, "selection": []} | NO_MODELS)
    )
    qtbot.addWidget(window)
    assert window.loop_card.isHidden() and window.plot_side.isHidden()


def test_the_color_of_the_share_follows_the_values(window: CostTreeWindow) -> None:
    def hue(name: str) -> int:
        item, *_ = window.tree.findItems(name, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive, 0)
        return item.background(3).color().hue()

    _find(window, "a.cpp:4")
    before = hue("a.cpp:4")
    assert hue("main") == 0 < before < 120  # red for the entire program
    window.iterations_spin.setValue(1)
    assert hue("a.cpp:4") > before  # greener
    window.reset_button.click()
    assert hue("a.cpp:4") == before
