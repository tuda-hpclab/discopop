# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

import pytest
from pytestqt.qtbot import QtBot
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout

from discopop_library.ProjectManager.configurations.project_environment import (
    ProjectDirectories,
    record_instrumented_directories,
)
from discopop_library.ProjectManager.services.excluded_directories import save_excluded_directories
from discopop_library.ProjectManager.plots import hotspot_data
from discopop_library.ProjectManager.qt_gui import main_window, suggestion_browser, widgets
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.panels import pattern_detection_panel
from discopop_library.ProjectManager.qt_gui.panels.pattern_detection_panel import PatternDetectionPanel
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services.explorer_state import required_explorer_files
from discopop_library.ProjectManager.services.project_state import (
    HotspotsChanged,
    PatternsChanged,
    ProjectDirectoriesChanged,
    ProjectState,
    ResultsChanged,
)
from discopop_library.ProjectManager.services.requests import ExplorerRequest
from discopop_library.ProjectManager.services.suggestions import ORIGIN_ALL, ORIGIN_BLOCKED


class FakeTabs:
    def __init__(self) -> None:
        self.enabled: Dict[str, Tuple[bool, str]] = {}
        self.shown: List[str] = []

    def show_tab(self, name: str) -> None:
        self.shown.append(name)

    def current_tab(self) -> str:
        return ""

    def set_tab_enabled(self, name: str, enabled: bool, tooltip: str = "") -> None:
        self.enabled[name] = (enabled, tooltip)

    def set_tab_title(self, name: str, title: str) -> None:
        pass


def program(code: str) -> List[str]:
    return [sys.executable, "-u", "-c", code]


@pytest.fixture
def panel(qtbot: QtBot, tmp_path: Path) -> PatternDetectionPanel:
    status = StatusLine()
    qtbot.addWidget(status)
    created = PatternDetectionPanel(make_arguments(tmp_path), ProjectState(), status, FakeTabs())
    qtbot.addWidget(created)
    return created


def profile(panel: PatternDetectionPanel, complete: bool = True) -> None:
    """Create the profiling files (all of them, or only the profiler directory)."""
    dot_dp = Path(panel.arguments.dot_dp)
    (dot_dp / "profiler").mkdir(parents=True, exist_ok=True)
    if complete:
        for path in required_explorer_files(str(dot_dp)):
            Path(path).write_text("")
    panel.refresh()


def tab_state(panel: PatternDetectionPanel) -> Tuple[bool, str]:
    assert isinstance(panel.tabs, FakeTabs)
    return panel.tabs.enabled[main_window.TAB_PATTERN_DETECTION]


def run_with(panel: PatternDetectionPanel, qtbot: QtBot, code: str) -> List[ExplorerRequest]:
    """Run the detection with a small Python program as the explorer; returns the requests it was built from."""
    requests: List[ExplorerRequest] = []

    def command(request: ExplorerRequest, *_a: Any, **_k: Any) -> List[str]:
        requests.append(request)
        return program(code)

    with mock.patch.object(pattern_detection_panel, "explorer_command", command):
        panel.run_button.click()
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)
    return requests


def test_without_profiling_data_the_panel_says_why_and_leads_to_execute(panel: PatternDetectionPanel) -> None:
    assert tab_state(panel) == (True, "")  # the tab stays reachable, it explains itself
    assert not panel.run_button.isEnabled() and not panel.vscode_button.isEnabled()
    assert panel.results_stack.currentIndex() == 1
    assert panel.locked_title.text() == "Needs profiling data"
    assert "Data.xml" in panel.locked_reason.text() and "FileMapping.txt" in panel.locked_reason.text()
    assert panel.header.chip.text() == "Not run yet"
    panel.goto_profiling_button.click()
    assert isinstance(panel.tabs, FakeTabs) and panel.tabs.shown == [main_window.TAB_PROFILING]


def test_profiling_data_enables_run_and_tab(panel: PatternDetectionPanel) -> None:
    profile(panel)
    panel.project_state.publish(ResultsChanged())
    assert panel.run_button.isEnabled() and tab_state(panel) == (True, "")
    assert panel.results_stack.currentIndex() == 0


def test_the_hotspot_hint_follows_the_hotspot_results(panel: PatternDetectionPanel) -> None:
    assert not panel.hotspot_hint.isHidden()
    with mock.patch.object(hotspot_data, "hotspots_available_for_explorer", lambda _d: True):
        panel.project_state.publish(HotspotsChanged())
    assert panel.hotspot_hint.isHidden()


def test_the_hotspot_hint_leads_to_the_hotspot_tab(panel: PatternDetectionPanel) -> None:
    panel.goto_hotspot_button.click()
    assert isinstance(panel.tabs, FakeTabs)
    assert panel.tabs.shown == [main_window.TAB_HOTSPOT]


def test_the_request_reads_the_widgets(panel: PatternDetectionPanel) -> None:
    assert panel.snapshot_request() == ExplorerRequest("reduction,doall", "auto", False, False, True)
    for check in panel.pattern_checks.values():
        check.setChecked(False)
    assert panel.snapshot_request().enable_patterns == "reduction,doall"
    panel.pattern_checks["task"].setChecked(True)
    panel.mode_buttons["no_states"].setChecked(True)
    panel.jobs_selector.setCurrentText("4")
    panel.gui_dump_check.setChecked(True)
    # Deprecated
    # panel.visualize_check.setChecked(True)
    panel.unsure_check.setChecked(False)
    assert panel.snapshot_request() == ExplorerRequest("task", "4", True, True, False)
    panel.mode_buttons["default"].setChecked(True)
    assert not panel.snapshot_request().ignore_dependency_states


def test_gui_dump_option_explains_where_task_graphs_are_saved(panel: PatternDetectionPanel) -> None:
    assert ".discopop/explorer/dumps/task_graph" in panel.gui_dump_check.toolTip()


# Deprecated
# def test_the_visualization_option_says_where_the_graphs_open(panel: PatternDetectionPanel) -> None:
#     assert "window of its own" in panel.visualize_check.toolTip()


def test_run_without_profiling_data_is_refused(panel: PatternDetectionPanel, dialog_answers: DialogRecorder) -> None:
    panel.run_pattern_detection()
    assert dialog_answers.titles("show_error") == ["Prerequisites Not Met"]
    assert not panel.explorer_running


def test_missing_profiling_files_are_listed_in_the_output(panel: PatternDetectionPanel) -> None:
    profile(panel, complete=False)
    panel.project_state.publish(ResultsChanged())
    published: List[PatternsChanged] = []
    panel.project_state.subscribe(PatternsChanged, published.append)
    panel.run_button.click()
    text = panel.console.text()
    assert "Data.xml" in text and "Missing required profiling data files" in text
    assert not panel.explorer_running and panel.run_button.text() == "Run Pattern Detection"
    assert panel.status.text() == "Pattern detection failed" and panel.status.color == widgets.STATUS_FAIL
    assert len(published) == 1


def test_a_run_shows_the_output_and_publishes_patterns_changed(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    panel.project_state.publish(ResultsChanged())
    published: List[PatternsChanged] = []
    panel.project_state.subscribe(PatternsChanged, published.append)
    with mock.patch.object(pattern_detection_panel, "explorer_command", lambda *_a, **_k: program("print('found')")):
        panel.run_button.click()
        assert panel.explorer_running and panel.run_button.is_running() and panel.run_button.isEnabled()
        assert panel.run_button.text() == "■ Stop" and panel.header.chip.text() == "Running..."
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)
    text = panel.console.text()
    assert "  Patterns: reduction,doall\n" in text and "  Dependency data: default\n" in text
    assert "found" in text and "Pattern detection completed." in text
    assert panel.run_button.isEnabled() and panel.run_button.text() == "Run Pattern Detection"
    assert not panel.run_button.is_running()
    assert panel.status.text() == "Pattern detection completed successfully"
    assert len(published) == 1


def test_a_second_start_while_running_is_refused(
    qtbot: QtBot, panel: PatternDetectionPanel, dialog_answers: DialogRecorder
) -> None:
    profile(panel)
    with mock.patch.object(
        pattern_detection_panel, "explorer_command", lambda *_a, **_k: program("import time; time.sleep(60)")
    ):
        panel.run_button.click()
        panel.run_pattern_detection()
        assert dialog_answers.titles("show_error") == ["Already Running"]
        panel.run_button.click()  # while running, the button is Stop
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)


def test_stop_ends_the_run(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    with mock.patch.object(
        pattern_detection_panel, "explorer_command", lambda *_a, **_k: program("import time; time.sleep(60)")
    ):
        panel.run_button.click()
        qtbot.waitUntil(lambda: panel._explorer_job is not None)
        panel.run_button.click()
        assert not panel.run_button.isEnabled() and panel.run_button.text() == "Stopping…"
        assert panel.status.text() == "Stopping pattern detection..."
        assert panel.status.color == widgets.STATUS_STOP
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)
    # a stop is not a failure
    assert "Pattern detection completed." not in panel.console.text() and "Error:" not in panel.console.text()
    assert "Pattern detection stopped." in panel.console.text() and panel.status.text() == "Pattern detection stopped"


def test_a_failing_explorer_is_reported(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    run_with(panel, qtbot, "import sys; print('boom'); sys.exit(3)")
    assert "Error: Explorer exited with return code 3" in panel.console.text()
    assert panel.status.color == widgets.STATUS_FAIL and panel.run_button.isEnabled()


def test_an_explorer_that_cannot_start_is_reported(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    with mock.patch.object(pattern_detection_panel, "explorer_command", lambda *_a, **_k: ["/nonexistent/explorer"]):
        panel.run_button.click()
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)
    assert "Error:" in panel.console.text() and panel.status.text() == "Pattern detection failed"


def test_a_gui_dump_run_is_a_job_with_a_working_stop_button(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    panel.gui_dump_check.setChecked(True)
    requests: List[ExplorerRequest] = []

    def command(request: ExplorerRequest, *_a: Any, **_k: Any) -> List[str]:
        requests.append(request)
        return program("import time; time.sleep(60)")

    with mock.patch.object(pattern_detection_panel, "explorer_command", command):
        panel.run_button.click()
        assert panel.run_button.is_running()
        qtbot.waitUntil(lambda: panel._explorer_job is not None)
        panel.run_button.click()
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)
    assert requests[0].gui_dump and "GUI data dump: enabled" in panel.console.text()


# Deprecated
# def test_a_visualized_run_is_a_job_with_a_working_stop_button(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
#     profile(panel)
#     panel.visualize_check.setChecked(True)
#     requests: List[ExplorerRequest] = []

#     def command(request: ExplorerRequest, *_a: Any, **_k: Any) -> List[str]:
#         requests.append(request)
#         return program("import time; time.sleep(60)")

#     with (
#         mock.patch.object(pattern_detection_panel, "visualizer_available", lambda: True),
#         mock.patch.object(pattern_detection_panel, "explorer_command", command),
#     ):
#         panel.run_button.click()
#         assert panel.run_button.is_running()
#         qtbot.waitUntil(lambda: panel._explorer_job is not None)
#         panel.run_button.click()
#         qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)
#     assert requests[0].visualize and "Graph visualization: enabled" in panel.console.text()


def test_gui_dump_starts_detection_without_visualizer_preflight(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    panel.gui_dump_check.setChecked(True)
    requests: List[ExplorerRequest] = []

    def command(request: ExplorerRequest, *_a: Any, **_k: Any) -> List[str]:
        requests.append(request)
        return program("print('dumped')")

    with mock.patch.object(pattern_detection_panel, "explorer_command", command):
        panel.run_button.click()
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)

    assert requests[0].gui_dump


# Deprecated
# def test_a_visualized_run_without_the_gui_package_does_not_start(
#     panel: PatternDetectionPanel, dialog_answers: DialogRecorder
# ) -> None:
#     profile(panel)
#     panel.visualize_check.setChecked(True)
#     with mock.patch.object(pattern_detection_panel, "visualizer_available", lambda: False):
#         panel.run_button.click()
#     assert dialog_answers.titles("show_warning") == ["Graph Visualization Not Available"]
#     assert "discopop_gui" in panel.console.text()
#     assert not panel.explorer_running and panel.run_button.isEnabled()


def write_suggestions(panel: PatternDetectionPanel, ids: List[str]) -> Path:
    dot_dp = Path(panel.arguments.dot_dp)
    (dot_dp / "explorer").mkdir(exist_ok=True)
    entries = [
        {
            "pattern_id": int(sid),
            "start_line": f"1:{10 + int(sid)}",
            "end_line": f"1:{12 + int(sid)}",
            "pragma": "#pragma omp parallel for",
            "private": ["i"],
            "affected_functions": ["1:3:work"],
        }
        for sid in ids
    ]
    (dot_dp / "explorer" / "patterns.json").write_text(json.dumps({"patterns": {"do_all": entries}}))
    (dot_dp / "FileMapping.txt").write_text("1\t/src/main.c\n")
    for sid in ids:
        patch_dir = dot_dp / "patch_generator" / sid
        patch_dir.mkdir(parents=True, exist_ok=True)
        (patch_dir / "a.patch").write_text(f"--- a/main.c\n+++ b/main.c\n@@ -1 +1 @@\n+#pragma omp for {sid}\n")
    return dot_dp


def test_the_empty_states_follow_the_result(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    assert panel.table.empty_label.text().startswith("No suggestions yet")
    explorer_dir = Path(panel.arguments.dot_dp, "explorer")
    explorer_dir.mkdir()
    panel.refresh()
    assert panel.table.empty_label.text() == "No patterns found."
    assert panel.header.chip.text() == "No suggestions found"
    (explorer_dir / "patterns.json").write_text(json.dumps({"patterns": {"do_all": [{"id": 1}]}}))
    panel.refresh()
    assert panel.table.empty_label.text().startswith("No suggestions yet")


def test_suggestions_fill_the_table_the_chip_and_the_vscode_action(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_suggestions(panel, ["2", "10"])
    panel.project_state.publish(PatternsChanged())
    assert [info.id for info in panel.table.suggestions()] == ["2", "10"]
    assert panel.header.chip.text() == "2 suggestions" and panel.vscode_button.isEnabled()
    assert not panel.open_vscode_button.isEnabled() and panel.details.stack.currentWidget() is panel.details.placeholder


def test_selecting_a_suggestion_shows_its_details_and_patch(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_suggestions(panel, ["2", "10"])
    panel.refresh()
    assert panel.table.select_id("10")
    assert panel.details.title.text() == "Suggestion 10" and panel.open_vscode_button.isEnabled()
    assert panel.details.stack.currentWidget() is panel.details.body
    assert "+#pragma omp for 10" in panel.details.patch_view.toPlainText()
    labels = []
    for row in range(3):
        item = panel.details.form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        widget = item.widget() if item is not None else None
        labels.append(widget.property("text") if widget is not None else "")
    assert labels == ["Pattern:", "File:", "Lines:"]


def test_a_refresh_keeps_the_selected_suggestion(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_suggestions(panel, ["2", "10"])
    panel.refresh()
    panel.table.select_id("10")
    panel.refresh()
    current = panel.table.current_suggestion()
    assert current is not None and current.id == "10"


def test_the_open_button_opens_the_source_at_the_suggestion(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_suggestions(panel, ["2"])
    panel.refresh()
    panel.table.select_id("2")
    with (
        mock.patch.object(pattern_detection_panel, "find_code_executable", lambda: "code"),
        mock.patch.object(pattern_detection_panel, "open_file_at") as opened,
    ):
        panel.open_vscode_button.click()
    opened.assert_called_once_with("code", "/src/main.c", 12)


def test_new_results_after_a_run_are_shown(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    with mock.patch.object(pattern_detection_panel, "explorer_command", lambda *_a, **_k: program("print('x')")):
        panel.run_button.click()
        write_suggestions(panel, ["1"])
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)
    assert [info.id for info in panel.table.suggestions()] == ["1"]


def test_published_approvals_are_listed_marked_and_counted(panel: PatternDetectionPanel) -> None:
    """A suggestion the blocker resolution put into use joins the list as soon as PatternsChanged arrives."""
    profile(panel)
    dot_dp = write_suggestions(panel, ["2"])
    assert not panel.agent_approved_hint.isVisibleTo(panel)
    approved = dot_dp / "patch_generator" / "17"
    approved.mkdir()
    (approved / "1.patch").write_text("--- a/main.c\n+++ b/main.c\n@@ -1 +1 @@\n+#pragma omp parallel for\n")
    (approved / "agent_approved.json").write_text(json.dumps({"assumption": "order is free"}))
    panel.project_state.publish(PatternsChanged())
    infos = {info.id: info for info in panel.table.suggestions()}
    assert set(infos) == {"2", "17"} and infos["17"].agent_approved and not infos["2"].agent_approved
    assert panel.header.chip.text() == "2 suggestions (1 agent-approved)"
    assert panel.agent_approved_hint.isVisibleTo(panel)


def test_the_chip_reports_profiling_data_newer_than_the_results(panel: PatternDetectionPanel) -> None:
    import os

    profile(panel)
    write_suggestions(panel, ["1"])
    result = Path(panel.arguments.dot_dp, "explorer", "patterns.json")
    os.utime(result, (1_000_000, 1_000_000))
    panel.refresh()
    assert panel.header.chip.text() == "Profiling data newer than the results"
    os.utime(result, None)
    panel.refresh()
    assert panel.header.chip.text() == "1 suggestion"


def test_the_console_belongs_to_the_output_pane(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    assert panel.output_console() is panel.console and panel.output_title == "Patterns"
    profile(panel)
    requested: List[bool] = []
    panel.output_requested.connect(lambda: requested.append(True))
    run_with(panel, qtbot, "print('x')")
    assert requested == [True]


def test_the_browser_can_still_be_opened(panel: PatternDetectionPanel) -> None:
    with mock.patch.object(suggestion_browser, "open_suggestion_browser") as opened:
        panel.open_suggestion_browser()
    assert opened.call_args.args == (panel, panel.arguments.dot_dp)


def test_vscode_opens_the_project(panel: PatternDetectionPanel) -> None:
    with (
        mock.patch.object(pattern_detection_panel, "find_code_executable", lambda: "code"),
        mock.patch.object(pattern_detection_panel, "open_project") as opened,
    ):
        panel.open_in_vscode()
    opened.assert_called_once_with("code", panel.arguments.dot_dp)
    assert panel.status.text() == "Opening project in VSCode..."


def test_vscode_problems_are_reported(panel: PatternDetectionPanel, dialog_answers: DialogRecorder) -> None:
    with mock.patch.object(pattern_detection_panel, "find_code_executable", lambda: None):
        panel.open_in_vscode()
    with (
        mock.patch.object(pattern_detection_panel, "find_code_executable", lambda: "code"),
        mock.patch.object(pattern_detection_panel, "open_project", side_effect=OSError("denied")),
    ):
        panel.open_in_vscode()
    assert dialog_answers.titles("show_error") == ["VSCode Not Found", "Failed to open VSCode"]
    assert "denied" in dialog_answers.messages("show_error")[1]


def test_cancel_jobs_stops_a_running_detection(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    panel.cancel_jobs()  # nothing running: no error
    with mock.patch.object(
        pattern_detection_panel, "explorer_command", lambda *_a, **_k: program("import time; time.sleep(60)")
    ):
        panel.run_button.click()
        qtbot.waitUntil(lambda: panel._explorer_job is not None)
        panel.cancel_jobs()
        qtbot.waitUntil(lambda: not panel.explorer_running, timeout=20000)


def _record(panel: PatternDetectionPanel, scope: str, mode: str = "dp") -> None:
    record_instrumented_directories(panel.arguments.dot_dp, mode, ProjectDirectories(excluded=(scope,)))


def _exclude(panel: PatternDetectionPanel, directory: str) -> None:
    save_excluded_directories(panel.arguments.project_dir, [directory])


def _directories_warning(panel: PatternDetectionPanel) -> str:
    """The detail of the header chip if it warns about changed project directories, else ""."""
    chip = panel.header.chip
    return chip.detail() if chip.text() == "Project directories changed" else ""


def test_the_stale_warning_is_hidden_without_a_record(panel: PatternDetectionPanel) -> None:
    _exclude(panel, "src")
    panel.refresh()
    assert _directories_warning(panel) == ""


def test_the_stale_warning_is_hidden_for_an_equal_scope(panel: PatternDetectionPanel) -> None:
    _exclude(panel, "./src/")
    _record(panel, "src")
    panel.refresh()
    assert _directories_warning(panel) == ""


def test_the_stale_warning_is_hidden_for_the_other_mode(panel: PatternDetectionPanel) -> None:
    _exclude(panel, "lib")
    _record(panel, "src", "hd")
    panel.refresh()
    assert _directories_warning(panel) == ""


def test_the_stale_warning_shows_a_different_recorded_scope(panel: PatternDetectionPanel) -> None:
    _exclude(panel, "lib")
    _record(panel, "src")
    panel.refresh()
    assert panel.header.chip.level == widgets.CHIP_WARN
    assert "src" in _directories_warning(panel) and "lib" in _directories_warning(panel)


def test_the_stale_warning_follows_the_project_environment(panel: PatternDetectionPanel) -> None:
    _exclude(panel, "src")
    _record(panel, "src")
    panel.project_state.publish(ProjectDirectoriesChanged())
    assert _directories_warning(panel) == ""
    _exclude(panel, "lib")
    panel.project_state.publish(ProjectDirectoriesChanged())
    assert _directories_warning(panel) != ""
    _exclude(panel, "src")
    panel.project_state.publish(ProjectDirectoriesChanged())
    assert _directories_warning(panel) == ""


def test_the_panel_names_the_run_the_detection_is_based_on(panel: PatternDetectionPanel) -> None:
    import os
    import time

    from discopop_library.ProjectManager.configurations.runs import (
        ACTIVE_RUN_FILE,
        RunRecord,
        runs_directory_of,
        write_run,
    )

    assert panel.basis_label.text() == "No profiling data."
    profile(panel)
    assert "not a kept run" in panel.basis_label.text()
    # a run that was put into the project is named, until the data is profiled again
    dot = Path(panel.arguments.dot_dp)
    run_dot = Path(runs_directory_of(panel.arguments.project_root, "tiny_dp")) / "r1"
    run_dot.mkdir(parents=True)
    write_run(RunRecord("r1", "tiny_dp", "tiny", "dp", 1, "", time.time(), str(run_dot), return_code=0))
    note = dot / ACTIVE_RUN_FILE
    note.write_text(json.dumps({"active": {"dp": {"run_ids": ["r1"], "build_id": "tiny_dp", "configuration": "tiny"}}}))
    future = time.time() + 10
    os.utime(note, (future, future))
    panel.refresh()
    assert "Run r1 of the configuration tiny" in panel.basis_label.text()
    for path in required_explorer_files(str(dot)):
        os.utime(path, (future + 100, future + 100))
    panel.refresh()
    assert "not a kept run" in panel.basis_label.text()


def test_a_run_is_chosen_here_and_not_in_the_profiling_stage(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    assert not panel.runs.activate_button.isHidden() and panel.runs.delete_runs_button.isHidden()
    from discopop_library.ProjectManager.qt_gui.panels.profiling_panel import ProfilingPanel
    from discopop_library.ProjectManager.qt_gui.panels.test_profiling_panel import FakeTabs as ProfilingTabs

    profiling = ProfilingPanel(panel.arguments, ProjectState(), StatusLine(), ProfilingTabs())
    qtbot.addWidget(profiling)
    assert profiling.builds_and_runs.activate_button.isHidden()
    assert not profiling.builds_and_runs.delete_runs_button.isHidden()


def test_the_advanced_summary_names_the_settings_that_are_not_the_defaults(panel: PatternDetectionPanel) -> None:
    assert not panel.advanced.is_expanded() and panel.advanced._summary == "all defaults"
    panel.unsure_check.setChecked(False)
    panel.jobs_selector.setCurrentText("4")
    panel.mode_buttons["no_states"].setChecked(True)
    assert panel.advanced._summary == "4 threads, unsure suggestions off, no_states"


def write_blocked(panel: PatternDetectionPanel, ids: List[str], max_blockers: int = 4) -> Path:
    """Unsure suggestions: loops with blockers, no patch."""
    dot_dp = Path(panel.arguments.dot_dp)
    (dot_dp / "explorer").mkdir(exist_ok=True)
    (dot_dp / "FileMapping.txt").write_text("1\t/src/main.c\n")
    entries = [
        {
            "pattern_id": int(sid),
            "start_line": f"1:{50 + int(sid)}",
            "end_line": f"1:{50 + int(sid)}",
            "type": "do_all",
            "affected_functions": ["1:3:work"],
            "blockers": [
                {
                    "type": "RAW",
                    "source_line": f"1:{52 + int(sid)}",
                    "sink_line": f"1:{51 + int(sid)}",
                    "origin": "static",
                    "accesses": [{"variable": "total", "memory_region": "S1"}],
                }
            ],
        }
        for sid in ids
    ]
    (dot_dp / "explorer" / "unsure_suggestions.json").write_text(
        json.dumps({"format_version": 1, "max_blockers": max_blockers, "suggestions": entries})
    )
    return dot_dp


def test_blocked_loops_are_counted_in_the_chip_but_not_mixed_into_the_suggestions(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_suggestions(panel, ["2", "10"])
    write_blocked(panel, ["20", "21", "22"])
    panel.project_state.publish(PatternsChanged())
    assert panel.header.chip.text() == "2 suggestions, 3 blocked"
    assert panel.table.visible_ids() == ["2", "10"]  # "All origins" shows the suggestions only
    assert panel.table.proxy.rowCount() == 2
    assert not panel.blocked_hint.isVisibleTo(panel)


def test_the_blocked_filter_shows_the_loops_grayed_out_with_a_note(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_suggestions(panel, ["2"])
    write_blocked(panel, ["20", "21"], max_blockers=3)
    panel.refresh()
    panel.table.origin_combo.setCurrentText(ORIGIN_BLOCKED)
    assert panel.table.proxy.rowCount() == 2 and panel.table.visible_ids() == []
    assert panel.table.count_label.text() == "2 blocked loops"
    assert panel.blocked_hint.isVisibleTo(panel) and "at most 3 blockers" in panel.blocked_hint.text()
    index = panel.table.proxy.index(0, 0)
    assert index.data() == "20" and index.data(Qt.ItemDataRole.ForegroundRole) is not None
    assert panel.table.proxy.index(0, 1).data() == "doall (blocked)"
    assert "at most 3 blockers" in panel.table.proxy.index(0, 2).data(Qt.ItemDataRole.ToolTipRole)


def test_a_blocked_loop_shows_its_blockers_instead_of_a_patch(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_suggestions(panel, ["2"])
    write_blocked(panel, ["20"])
    panel.refresh()
    panel.table.origin_combo.setCurrentText(ORIGIN_BLOCKED)
    assert panel.table.select_blocked_id("20")
    assert panel.details.title.text() == "Blocked loop 20"
    assert panel.details.patch_stack.currentWidget() is panel.blockers_table
    cells = [getattr(panel.blockers_table.item(0, column), "text")() for column in range(5)]
    assert cells == ["RAW", "main.c:72", "main.c:71", "total", "static"]
    assert panel.resolve_button.isVisibleTo(panel) and panel.open_vscode_button.isEnabled()
    # a suggestion shows its patch again, without the button
    panel.table.origin_combo.setCurrentText(ORIGIN_ALL)
    assert panel.table.select_id("2")
    assert (
        panel.details.patch_stack.currentWidget() is panel.details.patch_view
        and not panel.resolve_button.isVisibleTo(panel)
    )


def test_the_resolve_button_switches_to_the_blocker_resolution(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_blocked(panel, ["20"])
    panel.refresh()
    panel.table.origin_combo.setCurrentText(ORIGIN_BLOCKED)
    panel.table.select_blocked_id("20")
    panel.resolve_button.click()
    assert isinstance(panel.tabs, FakeTabs) and panel.tabs.shown == [main_window.TAB_BLOCKER_RESOLUTION]


def test_the_open_button_opens_a_blocked_loop_in_the_source(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_blocked(panel, ["20"])
    panel.refresh()
    panel.table.origin_combo.setCurrentText(ORIGIN_BLOCKED)
    panel.table.select_blocked_id("20")
    with (
        mock.patch.object(pattern_detection_panel, "find_code_executable", lambda: "code"),
        mock.patch.object(pattern_detection_panel, "open_file_at") as opened,
    ):
        panel.open_vscode_button.click()
    opened.assert_called_once_with("code", "/src/main.c", 70)


def test_only_blocked_loops_say_where_to_find_them(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_blocked(panel, ["20"])
    panel.refresh()
    assert panel.table.empty_label.text().startswith("No suggestions.") and "Blocked" in panel.table.empty_label.text()
    assert panel.table.stack.currentWidget() is panel.table.empty_label
    # nothing for the buttons that act on suggestions
    assert not panel.browse_button.isEnabled() and not panel.vscode_button.isEnabled()


def test_a_run_without_unsure_suggestions_removes_a_leftover_file(qtbot: QtBot, panel: PatternDetectionPanel) -> None:
    profile(panel)
    dot_dp = write_blocked(panel, ["20"])
    leftover = dot_dp / "explorer" / "unsure_suggestions.json"
    panel.unsure_check.setChecked(True)
    run_with(panel, qtbot, "print('x')")
    assert leftover.exists()
    panel.unsure_check.setChecked(False)
    run_with(panel, qtbot, "print('x')")
    assert not leftover.exists() and panel.table.blocked() == []


def test_a_leftover_older_than_the_patterns_shows_nothing(panel: PatternDetectionPanel) -> None:
    profile(panel)
    dot_dp = write_blocked(panel, ["20"])
    write_suggestions(panel, ["2"])
    patterns = dot_dp / "explorer" / "patterns.json"
    os.utime(patterns, ns=(0, (dot_dp / "explorer" / "unsure_suggestions.json").stat().st_mtime_ns + 10**9))
    panel.refresh()
    assert panel.table.blocked() == [] and panel.header.chip.text() == "1 suggestion"


def test_the_hint_below_the_table_shows_the_blocked_loops(panel: PatternDetectionPanel) -> None:
    profile(panel)
    assert not panel.show_blocked_button.isVisibleTo(panel)
    write_suggestions(panel, ["2"])
    write_blocked(panel, ["20", "21"])
    panel.refresh()
    assert panel.show_blocked_button.isVisibleTo(panel) and "2 blocked loops" in panel.show_blocked_button.text()
    assert panel.table.visible_ids() == ["2"]
    panel.show_blocked_button.click()
    assert panel.table.origin_combo.currentText() == ORIGIN_BLOCKED and panel.table.proxy.rowCount() == 2
    assert not panel.show_blocked_button.isVisibleTo(panel)
    assert panel.resolve_button.text() == "Open Blocker Resolution"


def test_the_details_are_built_once_per_row_and_survive_a_filter_edit(panel: PatternDetectionPanel) -> None:
    profile(panel)
    write_blocked(panel, ["20", "21"])
    panel.refresh()
    panel.table.origin_combo.setCurrentText(ORIGIN_BLOCKED)
    with mock.patch.object(panel, "_show_blocked", wraps=panel._show_blocked) as shown:
        assert panel.table.select_blocked_id("21")
        assert shown.call_count == 1
        panel.table.filter_edit.setText("21")  # the row stays visible
        assert shown.call_count == 1 and panel.details.title.text() == "Blocked loop 21"
        panel.table.filter_edit.setText("nothing")  # now it is gone
    assert panel.details.stack.currentWidget() is panel.details.placeholder
