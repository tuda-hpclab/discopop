# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from pathlib import Path
from typing import List

import pytest
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.system_setup import SystemSetupDialog, open_system_setup
from discopop_library.ProjectManager.services import system_setup as service


@pytest.fixture
def parent(qtbot: QtBot) -> QWidget:
    widget = QWidget()
    qtbot.addWidget(widget)
    return widget


def make_file(directory: Path, name: str = "system_configuration.json") -> str:
    """The default file: 16 threads and two disabled GPUs."""
    path = str(directory / name)
    generate_default_system_configuration(path)
    return path


def open_window(parent: QWidget, path: str, saved: List[bool]) -> SystemSetupDialog:
    window = open_system_setup(parent, path, lambda: saved.append(True), None)
    assert window is not None
    return window


def test_the_devices_are_shown(parent: QWidget, tmp_path: Path) -> None:
    window = open_window(parent, make_file(tmp_path), [])
    assert not window.isModal()
    assert window.host_card.isChecked() and window.host_card.text() == "Host CPU\n16 threads"
    assert [card.text() for card in window.other_cards] == ["GPU 1\n(not used)", "GPU 2\n(not used)"]
    assert not any(card.isEnabled() for card in window.other_cards)
    assert window.threads_label.text() == "16"
    assert window.edits["speedup"].text() == "9.5" and window.edits["doall_delay"].text() == "20"
    assert window.origin_label.text().startswith("Not measured")
    assert not window.save_button.isEnabled() and not window.is_modified()


def test_only_valid_changes_can_be_saved(parent: QWidget, tmp_path: Path) -> None:
    path = make_file(tmp_path)
    saved: List[bool] = []
    window = open_window(parent, path, saved)
    for text in ("", "abc", "0", "nan", "17"):
        window.edits["speedup"].setText(text)
        assert not window.save_button.isEnabled() and not window.error_label.isHidden()
    window.edits["speedup"].setText("9.50")  # the same value
    assert not window.save_button.isEnabled() and window.error_label.isHidden()

    window.edits["speedup"].setText("12")
    window.save_button.click()
    assert service.load(path).values.speedup == 12 and saved == [True]
    assert not window.save_button.isEnabled() and not window.is_modified()


def test_a_failed_save_is_reported(parent: QWidget, tmp_path: Path, dialog_answers: DialogRecorder) -> None:
    path = make_file(tmp_path)
    saved: List[bool] = []
    window = open_window(parent, path, saved)
    window.edits["speedup"].setText("12")
    Path(path).write_text("broken")
    window.save_button.click()
    assert dialog_answers.titles("show_error") == ["Set Up System"] and saved == []


def test_there_is_one_window(parent: QWidget, tmp_path: Path) -> None:
    path, other = make_file(tmp_path), make_file(tmp_path, "system_configuration_4_threads.json")
    first = open_window(parent, path, [])
    assert open_system_setup(parent, path, lambda: None, first) is first
    # unsaved changes are not thrown away for another file
    first.edits["speedup"].setText("3")
    assert open_system_setup(parent, other, lambda: None, first) is first
    first.edits["speedup"].setText("9.5")
    second = open_system_setup(parent, other, lambda: None, first)
    assert second is not None and second is not first and second.setup.path == other
    assert not first.isVisible()
    second.close_button.click()
    third = open_system_setup(parent, other, lambda: None, second)
    assert third is not None and third is not second and third.isVisible()


def test_a_broken_file_opens_no_window(parent: QWidget, tmp_path: Path, dialog_answers: DialogRecorder) -> None:
    path = tmp_path / "system_configuration.json"
    path.write_text("{}")
    assert open_system_setup(parent, str(path), lambda: None, None) is None
    assert dialog_answers.titles("show_error") == ["Set Up System"]
