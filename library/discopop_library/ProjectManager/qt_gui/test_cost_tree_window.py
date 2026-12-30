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
    assert item.isHidden()
    window.small_check.setChecked(True)
    assert not item.isHidden()


def test_nothing_is_edited_for_a_function(window: CostTreeWindow) -> None:
    _find(window, "work")
    assert window.loop is None and window.loop_card.isHidden() and not window.empty_label.isHidden()
    window.find_edit.setText("missing")
    window.find_next()
    assert window.find_label.text() == "not found"
