# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from typing import List

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTreeWidgetItem
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.qt_gui.cost_tree_window import CostTreeWindow
from discopop_library.ProjectManager.services.cost_tree import CostTree
from discopop_library.ProjectManager.services.test_cost_tree import make_data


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


def test_the_plot_does_not_depend_on_the_selected_loop(window: CostTreeWindow) -> None:
    assert (window.loop, window.axis_loop) == (4, 4)  # the most expensive one of the selected suggestions
    assert window.figure.axes[0].get_xlabel() == "iterations of a.cpp:4" and not window.axis_button.isEnabled()
    _find(window, "a.cpp:2")
    axes = window.figure.axes[0]
    assert window.loop == 2 and axes.get_xlabel() == "iterations of a.cpp:4"
    assert "without your changes" not in axes.get_legend_handles_labels()[1]

    # the change of another loop moves the curves, and the old ones stay for comparison
    window.iterations_spin.setValue(20)
    axes = window.figure.axes[0]
    assert axes.get_xlabel() == "iterations of a.cpp:4"
    assert "without your changes" in axes.get_legend_handles_labels()[1]

    window.axis_button.click()
    assert window.figure.axes[0].get_xlabel() == "iterations of a.cpp:2"
    # only the loop of the axis was changed, which is a point of the same curve
    assert "without your changes" not in window.figure.axes[0].get_legend_handles_labels()[1]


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


def test_the_axis_can_stand_for_linked_loops(qtbot: QtBot) -> None:
    data = make_data()
    data["nodes"]["5"]["iterations"] = 100
    window = CostTreeWindow(CostTree(data))
    qtbot.addWidget(window)
    window.linked_check.setChecked(True)
    assert window.figure.axes[0].get_xlabel() == "iterations of a.cpp:4 and 1 other loop"
    _find(window, "a.cpp:5")
    assert not window.linked_check.isChecked()
    window.iterations_spin.setValue(7)  # has a number of its own now
    assert window.figure.axes[0].get_xlabel() == "iterations of a.cpp:4"


def test_a_program_without_loops(qtbot: QtBot) -> None:
    nodes = {"1": {"kind": "function", "name": "main"}}
    window = CostTreeWindow(CostTree({"main": 1, "nodes": nodes, "definitions": {"p1": [[5.0]]}, "selection": []}))
    qtbot.addWidget(window)
    assert window.loop_card.isHidden() and window.canvas_widget.isHidden()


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
