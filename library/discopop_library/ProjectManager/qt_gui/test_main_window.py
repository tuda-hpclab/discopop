# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import sys
from pathlib import Path
from typing import Any, Callable, List, Tuple

import pytest
from pytestqt.qtbot import QtBot

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from discopop_library.ProjectManager.configurations.project_environment import (
    ProjectDirectories,
    record_instrumented_directories,
)
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.main_window import (
    TAB_AUTOTUNING,
    TAB_EDITOR,
    TAB_EXECUTE,
    TAB_HOTSPOT,
    TAB_ORDER,
    TAB_PATCH_REPAIR,
    TAB_PATTERN_DETECTION,
    TAB_BUILD,
    TAB_PROFILING,
    TAB_REPORT,
    TAB_SETUP,
    TAB_BLOCKER_RESOLUTION,
    MainWindow,
)
from discopop_library.ProjectManager.qt_gui.panel import Panel
from discopop_library.ProjectManager.qt_gui.panels.editor_panel import EditorPanel
from discopop_library.ProjectManager.qt_gui.panels.setup_panel import SetupPanel
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services.project_state import (
    AutotuningFinished,
    PatternsChanged,
    ResultsChanged,
)
from discopop_library.ProjectManager.services.workflow_status import StageState


def test_all_tabs_exist_in_order(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window.show()
    # the sidebar: the setup, the pipeline, the results
    assert window.tab_names() == [
        TAB_SETUP,
        TAB_EDITOR,
        TAB_BUILD,
        TAB_HOTSPOT,
        TAB_PROFILING,
        TAB_PATTERN_DETECTION,
        TAB_BLOCKER_RESOLUTION,
        TAB_PATCH_REPAIR,
        TAB_AUTOTUNING,
        TAB_EXECUTE,
        TAB_REPORT,
    ]
    assert window.tab_names() == list(TAB_ORDER)
    assert [window.stack.indexOf(window.tab(name)) for name in TAB_ORDER] == list(range(len(TAB_ORDER)))
    assert window.tab_title(TAB_SETUP) == "Project Setup" and window.tab_title(TAB_PROFILING) == "Profiling"
    assert window.tab_title(TAB_EDITOR) == "Configuration Setup" and window.current_tab() == TAB_EDITOR
    assert window.dot_dp_label.toolTip() == str(tmp_path / ".discopop")


def test_closing_the_window_cancels_the_jobs_of_the_panels(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    cancelled: List[str] = []

    class Busy(Panel):
        def cancel_jobs(self) -> None:
            cancelled.append("busy")

    window.add_tab(TAB_ORDER[1], Busy(window.arguments, window.project_state, window.status))
    assert isinstance(window.tab(TAB_ORDER[1]), Busy) and window.stack.indexOf(window.tab(TAB_ORDER[1])) == 1
    window.show()
    window.close()
    assert cancelled == ["busy"]


def test_the_toolkit_is_chosen_on_the_command_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from discopop_library.ProjectManager.__main__ import parse_args

    monkeypatch.setattr(sys, "argv", ["discopop_project_manager", "--gui", "-p", str(tmp_path)])
    assert parse_args().gui_toolkit == "qt"
    monkeypatch.setattr(sys, "argv", ["discopop_project_manager", "--gui", "--gui-toolkit", "tk", "-p", str(tmp_path)])
    assert parse_args().gui_toolkit == "tk"


def test_tab_host(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window.show_tab(TAB_ORDER[2])
    assert window.current_tab() == TAB_ORDER[2]
    assert window.nav.current_stage() == TAB_ORDER[2]
    window.set_tab_title(TAB_EDITOR, "Editor *")
    assert window.tab_title(TAB_EDITOR) == "Configuration Setup *" and window.current_tab() == TAB_ORDER[2]
    window.set_tab_title(TAB_EDITOR, "Editor")
    assert window.tab_title(TAB_EDITOR) == "Configuration Setup"
    window.set_tab_enabled(TAB_ORDER[4], False, "no profiling data")
    assert not window.is_tab_enabled(TAB_ORDER[4]) and window.tab_tooltip(TAB_ORDER[4]) == "no profiling data"
    assert window.nav.detail(TAB_ORDER[4]) == "no profiling data"
    # a stage that becomes disabled while it is shown gives way to the Configuration Setup stage
    window.show_tab(TAB_ORDER[4])
    window.set_tab_enabled(TAB_ORDER[4], False, "gone")
    assert window.current_tab() == TAB_EDITOR


def test_selecting_a_stage_in_the_sidebar_shows_its_panel(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window.nav.select_stage(TAB_REPORT)
    assert window.current_tab() == TAB_REPORT and window.stack.currentWidget() is window.report_panel


def test_the_configuration_selector_is_on_the_stages_that_use_it(qtbot: QtBot, tmp_path: Path) -> None:
    from discopop_library.ProjectManager.qt_gui.tabs import CONFIG_STAGES

    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window.show()
    titles_y = set()
    for name in TAB_ORDER:
        window.nav.select_stage(name)
        qtbot.wait(1)
        header = getattr(window.tab(name), "header")
        if name in CONFIG_STAGES:
            # the first content of the page, below its header
            layout = window.tab(name).layout()
            assert window.config_selector_stage() == name and window.config_list.isVisible()
            assert layout is not None and layout.indexOf(window.config_list) == layout.indexOf(header) + 1
        else:
            assert window.config_selector_stage() == "" and not window.config_list.isVisible()
        titles_y.add(header.title_label.mapTo(window, header.title_label.rect().topLeft()).y())
    # the titles of all stages are at the same height
    assert len(titles_y) == 1
    # a page holding it that is replaced leaves it to the window
    window.show_tab(TAB_EXECUTE)
    window.add_tab(TAB_EXECUTE, Panel(window.arguments, window.project_state, window.status))
    assert window.config_list.parentWidget() is not window.execute_panel


def test_the_sidebar_shows_what_the_stages_have_done(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    assert window.nav.stage_state(TAB_PROFILING) == StageState.NOT_RUN
    for name in ("Data.xml", "dynamic_dependencies.txt", "loop_counter_output.txt", "reduction.txt"):
        (tmp_path / ".discopop" / "profiler").mkdir(exist_ok=True)
        (tmp_path / ".discopop" / "profiler" / name).write_text("")
    (tmp_path / ".discopop" / "FileMapping.txt").write_text("")
    window.project_state.publish(ResultsChanged())
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_PROFILING) == StageState.DONE, timeout=2000)


def test_changed_project_directories_mark_the_profiling_data_stale(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    window = MainWindow(make_arguments(tmp_path / "project"))
    qtbot.addWidget(window)
    dot_dp = tmp_path / "project" / ".discopop"
    (dot_dp / "profiler").mkdir(parents=True, exist_ok=True)
    for name in ("Data.xml", "dynamic_dependencies.txt", "loop_counter_output.txt", "reduction.txt"):
        (dot_dp / "profiler" / name).write_text("")
    (dot_dp / "FileMapping.txt").write_text("")
    record_instrumented_directories(str(dot_dp), "dp", ProjectDirectories())
    window.project_state.publish(ResultsChanged())
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_PROFILING) == StageState.DONE, timeout=2000)
    shared = tmp_path / "shared"
    shared.mkdir()
    dialog_answers.answer("ask_directory", str(shared))
    window.setup_panel.included_directories.add_button.click()
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_PROFILING) == StageState.STALE, timeout=2000)


def test_the_panels_are_wired(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window.show()
    # nothing was profiled: the Autotuning and Pattern Detection stages stay reachable and explain on their page what
    # is missing; the sidebar marks them locked, with the reason as detail and tooltip
    assert window.is_tab_enabled(TAB_AUTOTUNING) and window.tab_tooltip(TAB_AUTOTUNING) == "needs profiling data"
    assert window.nav.stage_state(TAB_AUTOTUNING) == StageState.LOCKED
    assert window.autotuning_panel.prerequisites_banner.isVisibleTo(window.autotuning_panel)
    assert window.is_tab_enabled(TAB_PATTERN_DETECTION)
    assert window.nav.stage_state(TAB_PATTERN_DETECTION) == StageState.LOCKED
    # the hotspot panel reads the timeouts of the Execute tab, the report writes into its console
    assert window.hotspot_panel._timeouts == window.execute_panel.timeouts  # type: ignore[attr-defined]
    window.report_panel._report_progress("from the report")
    assert "from the report" in window.execute_panel.console.text()
    # every panel's jobs are cancelled on close
    assert {type(panel).__name__ for panel in window.panels} >= {
        "ConfigListPanel",
        "EditorPanel",
        "ExecutePanel",
        "ReportPanel",
        "HotspotPanel",
        "PatternDetectionPanel",
        "BlockerResolutionPanel",
        "PatchRepairPanel",
        "AutotuningPanel",
    }


def test_profiling_data_unlocks_the_pattern_detection_stage(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    assert window.nav.stage_state(TAB_PATTERN_DETECTION) == StageState.LOCKED
    (tmp_path / ".discopop" / "profiler").mkdir()
    for name in ("Data.xml", "dynamic_dependencies.txt", "loop_counter_output.txt", "reduction.txt"):
        (tmp_path / ".discopop" / "profiler" / name).write_text("")
    (tmp_path / ".discopop" / "FileMapping.txt").write_text("")
    window.project_state.publish(ResultsChanged())
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_PATTERN_DETECTION) == StageState.NOT_RUN, timeout=2000)
    assert window.is_tab_enabled(TAB_PATTERN_DETECTION)


def test_unsure_suggestions_unlock_the_blocker_resolution_stage(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    assert window.nav.stage_state(TAB_BLOCKER_RESOLUTION) == StageState.LOCKED
    assert window.tab_title(TAB_BLOCKER_RESOLUTION) == "Blocker Resolution"
    (tmp_path / ".discopop" / "explorer").mkdir()
    (tmp_path / ".discopop" / "explorer" / "unsure_suggestions.json").write_text(
        '{"format_version": 1, "suggestions": []}'
    )
    window.project_state.publish(PatternsChanged())
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_BLOCKER_RESOLUTION) == StageState.NOT_RUN, timeout=2000)
    assert window.blocker_resolution_panel.run_button.isEnabled()


def test_ctrl_s_saves_the_stage_in_front(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved: List[str] = []

    def recorder(name: str) -> Callable[[object], bool]:
        def save(_self: object) -> bool:
            saved.append(name)
            return True

        return save

    monkeypatch.setattr(EditorPanel, "save", recorder("editor"))
    monkeypatch.setattr(SetupPanel, "save", recorder("setup"))
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    qtbot.keyClick(window.stack, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    window.show_tab(TAB_SETUP)
    qtbot.keyClick(window.stack, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    window.show_tab(TAB_REPORT)
    qtbot.keyClick(window.stack, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert saved == ["editor", "setup"]


def test_execute_and_profiling_block_each_other(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window._run_state_changed(window.profiling_panel, True)
    assert window.profiling_panel._blocked and window.report_panel is not None
    window._run_state_changed(window.profiling_panel, False)
    assert not window.profiling_panel._blocked
    window._run_state_changed(window.execute_panel, True)
    assert window.execute_panel._blocked and not window.execute_panel.run_button.isEnabled()
    window._run_state_changed(window.execute_panel, False)
    assert not window.execute_panel._blocked


def test_a_fresh_project_opens_the_wizard_after_showing(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    window = MainWindow(make_arguments(tmp_path), was_initialized=True)
    qtbot.addWidget(window)
    window.show()
    window.after_show()
    assert dialog_answers.titles("show_message") == ["Project Initialized"]
    wizard = window.config_list._wizard  # type: ignore[attr-defined]
    assert wizard is not None and wizard.isVisible()
    wizard.done(0)


def test_the_report_follows_the_autotuner_and_waits_for_executions(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    refreshed: List[bool] = []
    window.report_panel.update_display = lambda force=True: refreshed.append(True)  # type: ignore[method-assign]
    window.project_state.publish(AutotuningFinished())
    assert refreshed == [True]

    window.report_panel.generate_report_button.setEnabled(True)
    window.execute_panel._begin_run("running", "running")
    assert not window.report_panel.generate_report_button.isEnabled()


def test_switching_the_configuration_leaves_the_report_alone(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments = make_arguments(tmp_path)
    for name in ("small", "large"):
        config = Path(arguments.project_config_dir, name)
        config.mkdir(parents=True)
        (config / "execute.sh").write_text("#!/bin/bash\n./prog " + name + "\n")
    window = MainWindow(arguments)
    qtbot.addWidget(window)
    window.config_list.refresh()
    loaded: List[bool] = []

    def records() -> List[object]:
        loaded.append(True)
        return []

    monkeypatch.setattr(window.report_panel, "records", records)
    for name in ("large", "small", "large"):
        assert window.config_list.select(name)
        assert window.editor_panel.editors["execute.sh"].text().endswith(name + "\n")
    # the report shows all configurations: another selection is no reason to read the results again
    assert loaded == []


def test_a_running_job_shows_a_spinner_on_its_stage(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    panels = {
        TAB_BUILD: window.build_panel,
        TAB_HOTSPOT: window.hotspot_panel,
        TAB_PROFILING: window.profiling_panel,
        TAB_PATTERN_DETECTION: window.pattern_detection_panel,
        TAB_BLOCKER_RESOLUTION: window.blocker_resolution_panel,
        TAB_PATCH_REPAIR: window.patch_repair_panel,
        TAB_AUTOTUNING: window.autotuning_panel,
        TAB_EXECUTE: window.execute_panel,
    }
    assert not any(window.nav.is_running(name) for name in panels)
    assert not window.nav._spinner.isActive()
    for name, panel in panels.items():
        panel.set_busy(True)
        assert window.nav.is_running(name), name
        assert window.nav._spinner.isActive()
        angle = window.nav._delegate.angle
        qtbot.waitUntil(lambda: window.nav._delegate.angle != angle, timeout=2000)
        panel.set_busy(False)
        assert not window.nav.is_running(name), name
        assert not window.nav._spinner.isActive()
        assert window.nav._delegate.angle == 0
    # the other stages are unaffected, and the spinner runs while any stage does
    window.build_panel.set_busy(True)
    window.execute_panel.set_busy(True)
    window.build_panel.set_busy(False)
    assert window.nav.is_running(TAB_EXECUTE) and window.nav._spinner.isActive()
    window.execute_panel.set_busy(False)
    assert not window.nav._spinner.isActive()


def test_a_run_of_the_build_panel_marks_its_stage_busy(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    window.build_panel.set_busy(True)
    window.build_panel.set_busy(True)  # no second signal
    assert window.build_panel.is_busy()
    window.build_panel.set_busy(False)
    assert not window.build_panel.is_busy() and not window.nav.is_running(TAB_BUILD)


def test_view_menu_reset_undoes_manual_resizing(qtbot: QtBot, tmp_path: Path) -> None:
    from discopop_library.ProjectManager.qt_gui import widgets

    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    assert [a.text() for a in window.menuBar().actions()] == ["&View", "&Settings", "&Help"]
    assert not window.menuBar().isNativeMenuBar()
    handles = window.findChildren(widgets.ResizeHandle)
    assert handles
    for handle in handles:
        handle.set_target_height(handle.default_height + 200)
    window.reset_view_action.trigger()
    for handle in handles:
        assert handle.target.minimumHeight() == handle.default_height


def test_suggestions_changed_outside_the_gui_are_announced_on_activation(qtbot: QtBot, tmp_path: Path) -> None:
    """E.g. approvals published by discopop_blocker_resolution in a terminal: the suggestion lists refresh only on
    PatternsChanged, which the window publishes when it is activated and finds the suggestions changed."""
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    events: List[object] = []
    window.project_state.subscribe(PatternsChanged, events.append)
    window._check_suggestions_changed()
    assert events == []
    approved = Path(window.arguments.dot_dp, "patch_generator", "17")
    approved.mkdir(parents=True)
    (approved / "1.patch").write_text("+#pragma omp parallel for\n")
    window._check_suggestions_changed()
    assert len(events) == 1
    window._check_suggestions_changed()  # announced once
    assert len(events) == 1


def test_the_stages_that_need_another_configuration_copy_the_selected_one(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    arguments = make_arguments(tmp_path)
    Path(arguments.project_config_dir, "a").mkdir(parents=True)
    window = MainWindow(arguments)
    qtbot.addWidget(window)
    window.show()
    panels: Tuple[Tuple[str, Any], ...] = (
        (TAB_AUTOTUNING, window.autotuning_panel),
        (TAB_HOTSPOT, window.hotspot_panel),
        (TAB_EXECUTE, window.execute_panel),
    )
    for index, (stage, panel) in enumerate(panels):
        window.show_tab(stage)
        button = next(b for b in panel.header.findChildren(QPushButton) if b.text() == "Copy configuration\u2026")
        assert button.isEnabled() and button.toolTip() == "Copy 'a' and open the copy in Configuration Setup"
        name = f"copy{index}"
        dialog_answers.answer("ask_string", name)
        button.click()
        assert window.project_state.current_config == name and window.current_tab() == TAB_EDITOR
        assert Path(arguments.project_config_dir, name).is_dir()
        # the next stage copies the configuration selected now
        assert window.config_list.select("a")
