# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
from pathlib import Path

from pytestqt.qtbot import QtBot

from discopop_library.BlockerResolution import mode_settings
from discopop_library.ProjectManager.qt_gui.main_window import MainWindow
from discopop_library.ProjectManager.qt_gui.mode_settings_dialog import ModeSettingsDialog
from discopop_library.ProjectManager.qt_gui.testing import make_arguments


def _window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    return window


def test_the_defaults_leave_optimistic_out_and_say_what_it_may_gain(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = ModeSettingsDialog(str(tmp_path / ".discopop"))
    qtbot.addWidget(dialog)
    assert dialog.selected() == ("accurate", "rounding", "relaxed")
    assert "additional speedups" in dialog.optimistic_hint.text()


def test_saved_modes_are_kept_in_the_project_and_selected_in_the_stage(qtbot: QtBot, tmp_path: Path) -> None:
    window = _window(qtbot, tmp_path)
    window.mode_settings_action.trigger()
    dialog = window.mode_settings_dialog
    assert dialog is not None and dialog.isVisible()
    dialog.mode_checks["rounding"].setChecked(False)
    dialog.mode_checks["optimistic"].setChecked(True)
    assert dialog.save()
    stored = json.loads(Path(mode_settings.settings_path(window.arguments.dot_dp)).read_text())
    assert stored == {"default_modes": ["accurate", "relaxed", "optimistic"]}
    # the stage selects them at once, and a new window starts with them
    assert window.blocker_resolution_panel.selected_modes() == ("accurate", "relaxed", "optimistic")
    dialog.close()
    assert _window(qtbot, tmp_path).blocker_resolution_panel.selected_modes() == ("accurate", "relaxed", "optimistic")


def test_no_mode_cannot_be_saved_and_the_defaults_are_not_stored(qtbot: QtBot, tmp_path: Path) -> None:
    dot = tmp_path / ".discopop"
    dialog = ModeSettingsDialog(str(dot))
    qtbot.addWidget(dialog)
    for check in dialog.mode_checks.values():
        check.setChecked(False)
    assert not dialog.save_button.isEnabled() and dialog.problem_label.text() == "Select at least one mode."
    dialog.mode_checks["optimistic"].setChecked(True)
    assert dialog.save() and Path(mode_settings.settings_path(str(dot))).exists()
    dialog.restore_default()
    assert dialog.save() and not Path(mode_settings.settings_path(str(dot))).exists()
