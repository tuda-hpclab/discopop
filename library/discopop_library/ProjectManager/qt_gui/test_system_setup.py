# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
from dataclasses import replace
from pathlib import Path
from typing import Callable, List, Optional

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit, QWidget
from pytestqt.qtbot import QtBot

from discopop_library.discopop_optimizer.classes.system import system_store as store
from discopop_library.ProjectManager.qt_gui.measurement_review import ACCEPTED, FormulasWindow, MeasurementReview
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.system_setup import SystemSetupDialog, open_system_setup
from discopop_library.ProjectManager.services import computer_measurement
from discopop_library.ProjectManager.services.computer_measurement import ComputerMeasurement
from discopop_library.ProjectManager.services.test_computer_measurement import make_measurement
from discopop_library.ProjectManager.services.system_setup import PROJECT, SPEEDUP, TO_DEVICE, USER

MEASURED = {"speedup": 3.5, "compute_init_delays[us]": {"doall": 9.0, "reduction": 8.0}, "compiler": "clang++-19"}


class Windows:
    """Opens the window of a project which uses the system of the user, measured for 4 threads."""

    def __init__(self, parent: QWidget, dot_dp: str) -> None:
        self.parent, self.dot_dp = parent, dot_dp
        self.saved: List[bool] = []
        self.log: List[str] = []
        self.busy = False

    def open(self, window: Optional[SystemSetupDialog] = None, threads: int = 4) -> SystemSetupDialog:
        result = open_system_setup(
            self.parent,
            self.dot_dp,
            threads,
            lambda: self.saved.append(True),
            lambda: self.busy,
            self.log.append,
            window,
        )
        assert result is not None
        return result


@pytest.fixture
def windows(qtbot: QtBot, tmp_path: Path) -> Windows:
    parent = QWidget()
    qtbot.addWidget(parent)
    dot_dp = str(tmp_path / ".discopop")
    store.store_host_values(dot_dp, 4, MEASURED)
    return Windows(parent, dot_dp)


def enter(edit: QLineEdit, text: str) -> None:
    edit.selectAll()
    QTest.keyClick(edit, Qt.Key.Key_Delete)
    QTest.keyClicks(edit, text)


def test_the_selected_device_is_edited(windows: Windows) -> None:
    window = windows.open()
    assert not window.isModal() and window.scope_radios[USER].isChecked()
    assert window.diagram.texts == {
        0: "Host CPU\n4 threads, 3.5x",
        1: "GPU 1\nnot used",
        2: "GPU 2\nnot used",
    }
    assert window.host_card.isVisible() and not window.gpu_card.isVisible()
    assert "clang++-19" in window.origin_label.text() and not window.save_button.isEnabled()

    item = window.diagram.device_items[1]
    position = window.diagram.mapFromScene(item.sceneBoundingRect().center())
    QTest.mouseClick(window.diagram.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert window.device == 1 and window.gpu_card.isVisible() and window.connection_card.isVisible()
    assert not window.host_card.isVisible() and window.edits[TO_DEVICE].text() == "3600"
    window.enabled_check.click()
    enter(window.name_edit, "Fast")
    assert window.diagram.texts[1] == "Fast\n160.3x"
    QTest.keyClick(window.diagram, Qt.Key.Key_Up)
    assert window.device == 0

    window.save_button.click()
    assert windows.saved == [True] and not window.save_button.isEnabled()
    device = store.resolve(windows.dot_dp, 4)["devices"][1]
    assert device["enabled"] and device["name"] == "Fast"


def test_a_click_on_a_connection_selects_its_device(windows: Windows) -> None:
    window = windows.open()
    device = window.diagram.device_items[2].sceneBoundingRect()
    position = window.diagram.mapFromScene(device.left() - 10, device.center().y() + 3)
    QTest.mouseClick(window.diagram.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert window.device == 2


def test_only_valid_changes_can_be_saved(windows: Windows) -> None:
    window = windows.open()
    for text in ("", "abc", "0", "5"):
        enter(window.edits[SPEEDUP], text)
        assert not window.save_button.isEnabled() and not window.error_label.isHidden()
    enter(window.edits[SPEEDUP], "3")
    assert window.error_label.isHidden() and window.origin_label.text() == "Entered by hand."
    window.save_button.click()
    assert store.resolve(windows.dot_dp, 4)["devices"][0]["speedup"] == 3


def test_devices_can_be_added_and_removed(windows: Windows) -> None:
    window = windows.open()
    window.add_button.click()
    assert window.device == 3 and list(window.diagram.texts) == [1, 2, 3, 0]
    window.duplicate_button.click()
    assert window.device == 4
    window.remove_button.click()
    assert window.device == 0 and list(window.diagram.texts) == [1, 2, 3, 0]


def test_the_system_can_be_stored_in_the_project(windows: Windows) -> None:
    window = windows.open()
    window.scope_radios[PROJECT].click()
    assert "project" in window.path_label.text() and window.edits[SPEEDUP].text() == "3.5"
    enter(window.edits[SPEEDUP], "2")
    window.scope_radios[USER].click()  # both are kept until the window is closed
    assert window.edits[SPEEDUP].text() == "3.5"
    window.scope_radios[PROJECT].click()
    window.save_button.click()
    assert store.load_project_settings(windows.dot_dp).scope == PROJECT
    user_system = store.load_user_system()
    assert user_system is not None and user_system["host_values"]["4"]["speedup"] == 3.5


def test_this_computer_can_be_measured(
    windows: Windows, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, dialog_answers: DialogRecorder
) -> None:
    calls: List[int] = []

    def measure(threads: int, log: Callable[[str], object]) -> ComputerMeasurement:
        calls.append(threads)
        log(f"run {len(calls)}")
        if len(calls) > 2:
            raise RuntimeError("no OpenMP")
        values = {**MEASURED, "speedup": 7.0}
        if len(calls) == 1:
            return ComputerMeasurement(threads, values, problem="too few CPUs")
        return replace(make_measurement(threads), values=values)

    monkeypatch.setattr(computer_measurement, "measure", measure)
    window = windows.open(threads=8)
    assert window.origin_label.text().startswith("Not measured yet") and window.show_formulas_button.isHidden()
    windows.busy = True
    window.measure_button.click()
    assert dialog_answers.titles("show_error") == ["Set Up System"] and calls == []

    windows.busy = False
    window.measure_button.click()
    assert not window.measure_button.isEnabled()
    qtbot.waitUntil(window.measure_button.isEnabled)
    assert calls == [8] and window.edits[SPEEDUP].text() == "7" and "clang++-19" in window.origin_label.text()
    assert store.resolve(windows.dot_dp, 8)["devices"][0]["speedup"] == 8  # not saved yet
    window.save_button.click()
    assert store.resolve(windows.dot_dp, 8)["calibration"]["threads"] == 8
    assert "uses the values above" in window.formulas_label.text() and "too few CPUs" in window.formulas_label.text()

    window.measure_button.click()
    qtbot.waitUntil(lambda: bool(window.findChildren(MeasurementReview)))
    window.findChildren(MeasurementReview)[0].accept_button.click()
    qtbot.waitUntil(window.measure_button.isEnabled)
    assert "uses the measured formulas" in window.formulas_label.text()
    window.show_formulas_button.click()
    [formulas] = window.findChildren(FormulasWindow)
    assert formulas.isVisible() and not formulas.isModal() and "Do-all 0%" in formulas.view.deviation_label.text()
    formulas.close_button.click()
    window.save_button.click()
    assert set(store.resolve(windows.dot_dp, 8)["devices"][0]["parallel_loop_models"]) == {"do_all", "reduction"}
    again = windows.open()  # they can be checked later
    assert not again.show_formulas_button.isHidden()
    again.close()
    enter(window.edits[SPEEDUP], "6")
    assert "uses the values above" in window.formulas_label.text()
    enter(window.edits[SPEEDUP], "7")

    window.measure_button.click()
    qtbot.waitUntil(window.measure_button.isEnabled)
    log = "".join(windows.log)
    assert [text in log for text in ("run 1\n", "too few CPUs", "run 2\n", ACCEPTED, "Traceback")] == [True] * 5
    assert "no OpenMP" in dialog_answers.messages("show_error")[-1] and window.edits[SPEEDUP].text() == "7"


def test_a_window_closed_while_measuring(windows: Windows, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(computer_measurement, "measure", lambda threads, _log: make_measurement(threads))
    window = windows.open(threads=8)
    window.measure_button.click()
    window.close_button.click()
    qtbot.wait(150)
    assert windows.open(window) is not window


def test_there_is_one_window(windows: Windows) -> None:
    window = windows.open()
    store.store_host_values(windows.dot_dp, 8, {**MEASURED, "speedup": 6.0})
    assert windows.open(window, threads=8) is window and window.edits[SPEEDUP].text() == "6"
    # changes which are not saved are not thrown away
    enter(window.edits[SPEEDUP], "5")
    assert windows.open(window) is window and window.edits[SPEEDUP].text() == "5" and window.setup.threads == 8


def test_problems_with_the_files_are_shown(windows: Windows, dialog_answers: DialogRecorder) -> None:
    window = windows.open()
    enter(window.edits[SPEEDUP], "2")
    Path(store.user_path()).write_text(json.dumps({}))
    window.save_button.click()
    assert dialog_answers.titles("show_error") == ["Set Up System"] and windows.saved == []
    window.close_button.click()
    assert open_system_setup(windows.parent, windows.dot_dp, 4, lambda: None, lambda: False, print, None) is None
