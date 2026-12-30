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
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple, Type, TypeVar
from unittest import mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from pytestqt.qtbot import QtBot

from discopop_library.Cluster.settings import Cluster, save_cluster
from discopop_library.discopop_optimizer.classes.system import system_store
from discopop_library.EmpiricalAutotuning.slurm import SlurmStatus
from discopop_library.ProjectManager.plots.hotspot_data import sidecar_path
from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.panels import autotuning_panel
from discopop_library.ProjectManager.qt_gui.panels.autotuning_panel import AutotuningPanel
from discopop_library.ProjectManager.qt_gui.cost_tree_window import CostTreeWindow
from discopop_library.ProjectManager.qt_gui.evaluation_view import ConfigurationDialog
from discopop_library.ProjectManager.qt_gui.help_dialogs import HelpDialog
from discopop_library.ProjectManager.qt_gui.optimizer_section import PREDICTION, SEARCH
from discopop_library.ProjectManager.qt_gui.selected_suggestions import SelectedSuggestions
from discopop_library.ProjectManager.qt_gui.suggestion_table import COLUMNS
from discopop_library.ProjectManager.qt_gui.system_setup import SystemSetupDialog
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services import cluster_access
from discopop_library.ProjectManager.services.jobs import CancelPolicy
from discopop_library.ProjectManager.services.requests import AutotunerRequest
from discopop_library.ProjectManager.qt_gui.measurement_review import MeasurementReview
from discopop_library.ProjectManager.services import computer_measurement
from discopop_library.ProjectManager.services.test_computer_measurement import make_measurement
from discopop_library.ProjectManager.services.test_cost_tree import make_data
from discopop_library.ProjectManager.services.project_state import (
    AutotuningChanged,
    AutotuningFinished,
    ConfigChanged,
    HotspotsChanged,
    PatternsChanged,
    ProjectState,
    ResultsChanged,
)

E = TypeVar("E")


class FakeTabs:
    def __init__(self) -> None:
        self.enabled: List[Tuple[str, bool, str]] = []

    def show_tab(self, name: str) -> None:
        pass

    def current_tab(self) -> str:
        return ""

    def set_tab_enabled(self, name: str, enabled: bool, tooltip: str = "") -> None:
        self.enabled.append((name, enabled, tooltip))

    def set_tab_title(self, name: str, title: str) -> None:
        pass


class Fixture:
    def __init__(self, panel: AutotuningPanel, tabs: FakeTabs, status: StatusLine) -> None:
        self.panel = panel
        self.tabs = tabs
        self.status = status
        self.events: List[object] = []

    @property
    def dot_dp(self) -> Path:
        return Path(self.panel.arguments.dot_dp)

    def listen(self, event_type: Type[E]) -> None:
        self.panel.project_state.subscribe(event_type, self.events.append)


def program(code: str) -> List[str]:
    return [sys.executable, "-u", "-c", code]


def make_fixture(qtbot: QtBot, tmp_path: Path) -> Fixture:
    status = StatusLine()
    qtbot.addWidget(status)
    tabs = FakeTabs()
    state = ProjectState()
    state.current_config = "tiny"
    panel = AutotuningPanel(make_arguments(tmp_path), state, status, tabs)
    qtbot.addWidget(panel)
    return Fixture(panel, tabs, status)


@pytest.fixture
def fixture(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fixture:
    """A panel whose prerequisites count as met (the tests of the runs need no profiling data on disk)."""
    monkeypatch.setattr(autotuning_panel, "autotuning_missing", lambda _dot_dp: None)
    return make_fixture(qtbot, tmp_path)


@pytest.fixture
def unready(qtbot: QtBot, tmp_path: Path) -> Fixture:
    """A panel of a project without profiling data and suggestions."""
    return make_fixture(qtbot, tmp_path)


def add_patches(fixture: Fixture, *ids: str) -> None:
    for sid in ids:
        directory = fixture.dot_dp / "patch_generator" / sid
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "a.patch").write_text("x")


def run_with(fixture: Fixture, qtbot: QtBot, code: str, finished: bool = True) -> None:
    with mock.patch.object(autotuning_panel, "autotuner_command", lambda *_a, **_k: program(code)):
        fixture.panel.run()
        if finished:
            qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)


def test_defaults(fixture: Fixture) -> None:
    panel = fixture.panel
    assert panel.run_button.isEnabled() and not panel.run_button.is_running()
    assert list(panel.hotspot_type_checks) == ["yes", "maybe", "no"]
    assert panel.output_console() is panel.console and panel.output_title == "Autotuning"
    assert panel.plot_stack.currentWidget() is panel.plot_empty_label
    assert panel.plot_empty_label.text() == autotuning_panel.NO_PLOT_TEXT
    assert panel.threads.value() == widgets.THREAD_AUTO and panel.repetitions.value() == 1
    assert [t for t, check in panel.hotspot_type_checks.items() if check.isChecked()] == ["yes"]
    assert panel.algorithm_combo.currentText() == "Hotspot-guided region descent"
    assert panel.log_level.currentText() == "WARNING"
    assert panel.kept_build_trees_check.isChecked()
    assert panel.mode() == "search"
    assert panel.header.chip.text() == "Autotuner not yet executed"
    assert panel.suggestions_count_label.text() == "No suggestions available"
    assert not panel.browse_button.isEnabled()


def test_missing_prerequisites_are_shown_on_the_page(unready: Fixture, dialog_answers: DialogRecorder) -> None:
    panel = unready.panel
    panel.show()
    # the stage stays reachable; the page says what is missing and where to get it
    assert unready.tabs.enabled[-1] == ("Autotuning", True, "")
    assert panel.prerequisites_banner.isVisible() and "no profiling data" in panel.prerequisites_banner.title()
    assert "Profiling stage" in panel.prerequisites_banner.text()
    assert panel.goto_profiling_button.isVisible() and not panel.goto_pattern_detection_button.isVisible()
    assert not panel.run_button.isEnabled()
    panel.run()
    assert dialog_answers.titles("show_error") == ["Prerequisites Not Met"] and not panel.running

    (unready.dot_dp / "profiler").mkdir()
    panel.project_state.publish(PatternsChanged())
    assert "no parallelization suggestions" in panel.prerequisites_banner.title()
    assert panel.goto_pattern_detection_button.isVisible() and not panel.goto_profiling_button.isVisible()
    assert not panel.run_button.isEnabled()

    add_patches(unready, "1")
    panel.project_state.publish(PatternsChanged())
    assert not panel.prerequisites_banner.isVisible() and panel.run_button.isEnabled()
    assert unready.tabs.enabled[-1] == ("Autotuning", True, "")


def test_the_buttons_of_the_warning_open_the_stages(unready: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: List[str] = []
    monkeypatch.setattr(unready.tabs, "show_tab", shown.append)
    unready.panel.goto_profiling_button.click()
    unready.panel.goto_pattern_detection_button.click()
    assert shown == ["Profiling", "Pattern Detection"]


def test_the_algorithm_hint_follows_the_hotspot_results(fixture: Fixture) -> None:
    panel = fixture.panel
    assert "run Hotspot Detection first" in panel.algorithm_hint.text()
    assert widgets.STATUS_FAIL in panel.algorithm_hint.styleSheet()
    hotspots = fixture.dot_dp / "hotspot_detection"
    hotspots.mkdir()
    (hotspots / "Hotspots.json").write_text(json.dumps({"loops": [{"hotness": "YES", "file_id": 1, "start_line": 3}]}))
    with mock.patch.object(autotuning_panel, "hotspots_available_for_explorer", lambda _dot_dp: True):
        fixture.panel.project_state.publish(HotspotsChanged())
    assert "Reproducible across runs" in panel.algorithm_hint.text()
    panel.algorithm_combo.setCurrentText("Greedy combination")
    assert panel.algorithm_hint.text() == ""


def test_the_evaluate_mode_swaps_the_selectors_and_disables_the_algorithm(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    panel.settings_buttons[SEARCH].click()
    panel.show()
    assert panel.search_space_container.isVisible() and not panel.evaluate_container.isVisible()
    assert panel.algorithm_combo.isEnabled()
    panel.evaluate_mode_radio.click()
    assert panel.mode() == "evaluate"
    assert panel.evaluate_container.isVisible() and not panel.search_space_container.isVisible()
    assert not panel.algorithm_combo.isEnabled()
    panel.search_mode_radio.click()
    assert panel.algorithm_combo.isEnabled() and panel.search_space_container.isVisible()


def test_the_suggestion_overview_counts_the_active_selector(fixture: Fixture) -> None:
    panel = fixture.panel
    add_patches(fixture, "1", "2", "3")
    fixture.panel.project_state.publish(AutotuningChanged())
    assert panel.suggestions_count_label.text() == "3 of 3 selected"
    assert panel.browse_button.isEnabled()
    panel.search_space_selector.entry.setText("1")
    panel.search_space_selector.apply_button.click()
    assert panel.suggestions_count_label.text() == "1 of 3 selected"
    panel.evaluate_mode_radio.click()
    assert panel.suggestions_count_label.text() == "3 of 3 selected"


def test_the_browse_button_opens_the_suggestion_browser(fixture: Fixture) -> None:
    add_patches(fixture, "1")
    fixture.panel.project_state.publish(AutotuningChanged())
    with mock.patch.object(autotuning_panel, "open_suggestion_browser") as opened:
        fixture.panel.browse_button.click()
    opened.assert_called_once_with(fixture.panel, str(fixture.dot_dp))


def test_the_autotuner_results_are_shown_and_follow_the_configuration(fixture: Fixture) -> None:
    panel = fixture.panel
    results = fixture.dot_dp / "auto_tuner" / "results.json"
    results.parent.mkdir()
    results.write_text(json.dumps({"tiny": {"applied_suggestions": [10, 2]}, "other": {"applied_suggestions": []}}))
    fixture.listen(AutotuningChanged)
    panel.project_state.publish(AutotuningFinished())
    assert panel.header.chip.text() == "Best combination: 2, 10" and panel.header.chip.detail() == "2, 10"
    panel.project_state.current_config = "other"
    panel.project_state.publish(ConfigChanged("other"))
    assert panel.header.chip.text() == "No suggestions selected"
    panel.project_state.current_config = None
    panel.project_state.publish(ConfigChanged(None))


def test_the_request_is_read_from_the_widgets(fixture: Fixture) -> None:
    panel = fixture.panel
    add_patches(fixture, "1", "2", "3")
    panel.project_state.publish(AutotuningChanged())
    panel.threads.setCurrentText("4")
    panel.repetitions.setValue(3)
    panel.hotspot_type_checks["maybe"].setChecked(True)
    panel.algorithm_combo.setCurrentText("Greedy combination")
    panel.log_level.setCurrentText("INFO")
    panel.search_space_selector.entry.setText("1,3")
    panel.search_space_selector.apply_button.click()
    request = panel._snapshot_request()
    assert (request.configuration, request.hotspot_types, request.threads, request.repetitions) == (
        "tiny",
        "yes,maybe",
        "4",
        3,
    )
    assert (request.algorithm, request.log_level, request.mode) == ("4", "INFO", "search")
    assert request.search_space_ids == ("1", "3") and request.evaluate_ids == ()
    panel.evaluate_mode_radio.click()
    panel.evaluate_selector.entry.setText("2")
    panel.evaluate_selector.apply_button.click()
    request = panel._snapshot_request()
    assert request.mode == "evaluate" and request.evaluate_ids == ("2",) and request.search_space_ids is None
    for check in panel.hotspot_type_checks.values():
        check.setChecked(False)
    assert panel._snapshot_request().hotspot_types == "yes,no,maybe"


def test_running_without_a_configuration_is_refused(fixture: Fixture, dialog_answers: DialogRecorder) -> None:
    fixture.panel.project_state.current_config = None
    fixture.panel.run()
    assert dialog_answers.titles("show_error") == ["No Configuration Selected"]
    assert not fixture.panel.running


def test_a_second_run_is_refused(fixture: Fixture, dialog_answers: DialogRecorder) -> None:
    fixture.panel.running = True
    fixture.panel.run()
    assert dialog_answers.titles("show_error") == ["Already Running"]


def test_success_and_progress(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    fixture.listen(AutotuningFinished)
    seen_threads: List[Any] = []
    original = panel._on_progress

    def progress(event: Any) -> None:
        seen_threads.append(threading.current_thread() is threading.main_thread())
        original(event)

    panel.repetitions.setValue(2)
    code = (
        "print('working')\n"
        'print(\'@@AT_PROGRESS {"event": "baseline", "thread_count": 2}\')\n'
        'print(\'@@AT_PROGRESS {"event": "measurement", "index": 1, "suggestions": [3], "speedup": 1.5, '
        '"runtime": 2.0, "return_code": 0, "valid": true, "tsan": true}\')\n'
    )
    with mock.patch.object(panel, "_on_progress", progress):
        run_with(fixture, qtbot, code, finished=False)
        assert panel.run_button.is_running() and panel.run_button.isEnabled()
        assert panel.header.chip.level == widgets.CHIP_BUSY
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    console = panel.console.text()
    assert "Starting autotuning..." in console and "  Repetitions: 2" in console
    assert "working" in console and "Autotuning completed." in console
    assert "@@AT_PROGRESS" not in console
    assert seen_threads == [True, True]
    assert panel.progress_model.best_speedup() == 1.5
    assert fixture.events == [AutotuningFinished()]
    assert fixture.status.text() == "Autotuning completed successfully" and fixture.status.color == widgets.STATUS_OK
    assert panel.run_button.isEnabled() and panel.run_button.text() == "Run Autotuning"
    assert not panel.run_button.is_running()
    assert panel.plot_stack.currentWidget() is not panel.plot_empty_label


def test_failure(fixture: Fixture, qtbot: QtBot) -> None:
    fixture.listen(AutotuningFinished)
    run_with(fixture, qtbot, "import sys; sys.exit(3)")
    assert "Error: Autotuner exited with return code 3" in fixture.panel.console.text()
    assert fixture.status.text() == "Autotuning failed" and fixture.status.color == widgets.STATUS_FAIL
    assert fixture.events == []
    assert fixture.panel.run_button.isEnabled()


def test_a_command_that_cannot_start(fixture: Fixture, qtbot: QtBot) -> None:
    with mock.patch.object(autotuning_panel, "autotuner_command", lambda *_a, **_k: ["/nonexistent/autotuner"]):
        fixture.panel.run()
        qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)
    assert "Error:" in fixture.panel.console.text()
    assert fixture.status.text() == "Autotuning failed"


def test_not_applied_measurements_are_announced_and_flagged(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    code = (
        'print(\'@@AT_PROGRESS {"event": "measurement", "index": 1, "suggestions": [4], '
        '"failed_suggestions": [4], "application_failed": true}\')\n'
    )
    panel.show()
    run_with(fixture, qtbot, code)
    assert "Suggestion application failed for 4 - configuration skipped, not measured." in panel.console.text()
    assert panel.warning_label.isVisible() and "could not be patched" in panel.warning_label.text()
    assert fixture.status.text() == "⚠ Autotuning completed - 1 configuration(s) could not be patched"
    panel.run_button.click()  # a new run starts with a fresh plot and no banner
    assert not panel.warning_label.isVisible()
    qtbot.waitUntil(lambda: not panel.running, timeout=20000)


def test_the_last_run_is_shown_on_open(qtbot: QtBot, tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    progress = Path(arguments.dot_dp, "auto_tuner", "progress.jsonl")
    progress.parent.mkdir(parents=True)
    progress.write_text(
        json.dumps(
            {"event": "measurement", "index": 1, "suggestions": [1], "speedup": 2.0, "valid": True, "tsan": True}
        )
        + "\n"
    )
    panel = AutotuningPanel(arguments, ProjectState(), StatusLine(), FakeTabs())
    qtbot.addWidget(panel)
    assert panel.progress_model.best_speedup() == 2.0
    assert any(label.text() != "—" for label in panel.tile_values)


def test_stop(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    fixture.listen(AutotuningFinished)
    fixture.listen(ResultsChanged)
    ready = threading.Event()
    original = panel._on_job_event

    def watching(event: Any) -> None:
        if getattr(event, "line", None) == "ready":
            ready.set()
        original(event)

    # finishes gracefully on SIGINT, as the autotuner does
    code = "import time\nprint('ready', flush=True)\ntry:\n    time.sleep(60)\nexcept KeyboardInterrupt:\n    pass\n"
    with mock.patch.object(panel, "_on_job_event", watching):
        run_with(fixture, qtbot, code, finished=False)
        qtbot.waitUntil(ready.is_set, timeout=20000)
        panel.run_button.click()
        assert fixture.status.text() == "Stopping autotuning..." and fixture.status.color == widgets.STATUS_STOP
        assert not panel.run_button.isEnabled() and panel.run_button.text() == "Stopping…"
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    console = panel.console.text()
    assert "Autotuning stopped." in console and "Error" not in console
    assert fixture.status.text() == "Autotuning stopped" and fixture.status.color == widgets.STATUS_IDLE
    assert fixture.events == [ResultsChanged(), AutotuningFinished()]
    assert panel.run_button.isEnabled()


def test_the_autotuner_is_stopped_with_its_process_group(fixture: Fixture) -> None:
    started: List[Any] = []

    def recording_runner(spec: Any, _events: Any) -> Any:
        started.append(spec)
        return mock.MagicMock()

    with mock.patch.object(autotuning_panel, "JobRunner", recording_runner):
        fixture.panel.run()
    assert [(spec.cancel_policy, spec.new_session) for spec in started] == [(CancelPolicy.SIGINT_GROUP, True)]
    fixture.panel.running = False


def test_a_run_keeps_the_run_button_disabled_when_the_project_changes(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    ready = threading.Event()
    original = panel._on_job_event

    def watching(event: Any) -> None:
        if getattr(event, "line", None) == "ready":
            ready.set()
        original(event)

    code = "import time\nprint('ready', flush=True)\ntry:\n    time.sleep(60)\nexcept KeyboardInterrupt:\n    pass\n"
    with mock.patch.object(panel, "_on_job_event", watching):
        run_with(fixture, qtbot, code, finished=False)
        qtbot.waitUntil(ready.is_set, timeout=20000)
        panel.project_state.publish(PatternsChanged())
        assert panel.run_button.is_running() and not panel.run_button.can_run()
        panel.cancel_jobs()
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)


def test_cancel_jobs_without_a_job_does_nothing(fixture: Fixture) -> None:
    fixture.panel.cancel_jobs()
    assert not fixture.panel.running


def test_a_run_opens_the_output_pane_and_waits_for_the_first_measurement(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    with qtbot.waitSignal(panel.output_requested, timeout=5000):
        run_with(fixture, qtbot, "import sys; sys.exit(3)", finished=False)
    assert panel.plot_empty_label.text() == "Waiting for the first measurement…"
    qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    assert panel.plot_empty_label.text() == autotuning_panel.NO_PLOT_TEXT


def test_a_long_combination_is_summarized_in_the_chip(fixture: Fixture) -> None:
    panel = fixture.panel
    results = fixture.dot_dp / "auto_tuner" / "results.json"
    results.parent.mkdir()
    results.write_text(json.dumps({"tiny": {"applied_suggestions": list(range(8))}}))
    panel.project_state.publish(AutotuningFinished())
    assert panel.header.chip.text() == "Best combination: 8 suggestions"
    assert panel.header.chip.detail() == "0, 1, 2, 3, 4, 5, 6, 7"


def test_the_kept_build_trees_can_be_switched_off(fixture: Fixture) -> None:
    panel = fixture.panel
    assert panel._snapshot_request().kept_build_trees
    panel.kept_build_trees_check.setChecked(False)
    assert not panel._snapshot_request().kept_build_trees


def test_the_number_of_parallel_builds_can_be_set(fixture: Fixture) -> None:
    panel = fixture.panel
    panel.algorithm_combo.setCurrentIndex(0)
    assert panel._snapshot_request().local_workers == 1
    panel.execution_section.local_workers.setMaximum(8)
    panel.execution_section.local_workers.setValue(3)
    assert panel._snapshot_request().local_workers == 3
    # one candidate after the other: there is nothing to build at the same time
    panel.algorithm_combo.setCurrentText("Ceiling-guided batch search (budgeted)")
    assert not panel.execution_section.local_workers.isEnabled()
    assert panel._snapshot_request().local_workers == 1


def test_a_run_on_the_cluster_leaves_out_what_does_not_work_there(fixture: Fixture) -> None:
    panel = fixture.panel
    panel.show()
    panel.algorithm_combo.setCurrentText("Ceiling-guided batch search (budgeted)")
    panel.budget_minutes.setValue(5)
    panel.execution_section.show_status(SlurmStatus(True, "partitions: main"))
    panel.execution_section.slurm_radio.click()
    assert not panel.budget_minutes.isVisible()
    request = panel._snapshot_request()
    assert request.slurm is not None and request.time_budget_s == 0
    panel.execution_section.local_radio.click()
    request = panel._snapshot_request()
    assert request.slurm is None and request.time_budget_s == 300


def on_cluster(fixture: Fixture, threads: str = "8") -> AutotuningPanel:
    save_cluster(Cluster("lab", "user@login", "/work"))
    panel = fixture.panel
    panel.execution_section.reload_clusters()
    panel.execution_section.cluster_radio.click()
    panel.threads.setCurrentText(threads)
    panel.show()
    return panel


def test_a_run_on_a_cluster_starts_after_the_login_and_the_consent(
    fixture: Fixture,
    qtbot: QtBot,
    dialog_answers: DialogRecorder,
    no_clusters: List[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = on_cluster(fixture)
    monkeypatch.setattr(cluster_access, "first_transfer", lambda name, project: "12 files -> " + name)
    dialog_answers.answer("ask_yes_no", False, True)
    run_with(fixture, qtbot, "print('started')", finished=False)
    assert not panel.run_button.isEnabled()
    qtbot.waitUntil(lambda: not panel._preparing)
    assert no_clusters == ["lab"] and dialog_answers.messages("ask_yes_no") == ["12 files -> lab"]
    # nothing was transferred
    assert not panel.running and panel.run_button.isEnabled() and panel.console.text() == ""

    with mock.patch.object(autotuning_panel, "autotuner_command", lambda *_a, **_k: program("print('started')")):
        panel.run()
        qtbot.waitUntil(lambda: "Autotuning completed" in panel.console.text())
    assert "Run on: lab" in panel.console.text() and panel.cluster_in_use == ""


def test_what_a_cluster_needs_is_asked_before_the_start(
    fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture.panel.execution_section.cluster_radio.click()
    fixture.panel.run()
    panel = on_cluster(fixture, threads="auto")
    panel.run()
    assert dialog_answers.titles("show_error") == ["No Cluster Selected", "Number of Threads"]

    def refuse(_name: str) -> None:
        raise ValueError("There was no login.")

    monkeypatch.setattr(cluster_access, "log_in", refuse)
    panel.threads.setCurrentText("4")
    panel.run()
    qtbot.waitUntil(lambda: not panel._preparing)
    assert dialog_answers.messages("show_error")[-1] == "There was no login." and not panel.running


def test_a_lost_connection_is_shown_until_there_is_a_new_login(
    fixture: Fixture, qtbot: QtBot, no_clusters: List[str], tmp_path: Path
) -> None:
    panel = on_cluster(fixture)
    resumed = tmp_path / "resumed"
    # before the first stage, and until somebody logs in
    code = (
        "import os, sys, time\n"
        "from discopop_library.EmpiricalAutotuning.output.progress import report_connection\n"
        "report_connection('lab', False)\n"
        f"while not os.path.exists({str(resumed)!r}): time.sleep(0.01)\n"
        "report_connection('lab', True)\n"
        "sys.stdin.close(); time.sleep(60)\n"
    )
    code = f"import sys; sys.path[:0] = {sys.path!r}\n" + code
    with mock.patch.object(autotuning_panel, "autotuner_command", lambda *_a, **_k: program(code)):
        panel.run()
        qtbot.waitUntil(lambda: panel.running)
    qtbot.waitUntil(lambda: panel.connection_banner.isVisible(), timeout=20000)
    assert "lab" in panel.connection_banner.title() and panel.header.chip.text() == "Connection lost"
    assert panel.cluster_in_use == "lab"
    no_clusters.clear()
    panel.login_button.click()
    qtbot.waitUntil(lambda: no_clusters == ["lab"] and panel.login_button.isEnabled())
    resumed.touch()
    qtbot.waitUntil(lambda: not panel.connection_banner.isVisible())
    assert "@@AT" not in panel.console.text()
    panel.stop()
    qtbot.waitUntil(lambda: not panel.running, timeout=20000)


def test_the_result_names_the_cluster_it_was_measured_on(fixture: Fixture) -> None:
    directory = fixture.dot_dp / "auto_tuner"
    directory.mkdir(parents=True)
    result = {"tiny": {"applied_suggestions": [3], "machine": "lab"}}
    (directory / "results.json").write_text(json.dumps(result))
    fixture.panel._refresh_suggestions_display()
    assert fixture.panel.header.chip.text() == "Best combination: 3 (measured on lab)"


def test_the_ceiling_search_is_offered_with_its_options(fixture: Fixture) -> None:
    panel = fixture.panel
    panel.settings_buttons[SEARCH].click()
    panel.show()
    assert ("7", "Ceiling-guided batch search (budgeted)") in autotuning_panel.ALGORITHM_OPTIONS
    assert autotuning_panel.DEFAULT_ALGORITHM == "Hotspot-guided region descent"
    assert not panel.budget_minutes.isVisible() and not panel.correctness_combo.isVisible()
    panel.algorithm_combo.setCurrentText("Ceiling-guided batch search (budgeted)")
    assert panel.budget_minutes.isVisible() and panel.correctness_combo.isVisible()
    # the hint about missing hotspot data applies as it does to the region descent
    assert "run Hotspot Detection first" in panel.algorithm_hint.text()
    with mock.patch.object(autotuning_panel, "hotspots_available_for_explorer", lambda _dot_dp: True):
        panel._update_algorithm_hint()
    assert "Amdahl ceiling" in panel.algorithm_hint.text()
    panel.algorithm_combo.setCurrentText("Greedy combination")
    assert not panel.budget_minutes.isVisible()


def test_the_ceiling_search_options_are_read_into_the_request(fixture: Fixture) -> None:
    panel = fixture.panel
    config_dir = Path(panel.arguments.project_config_dir)
    for name in ("tiny", "large"):
        (config_dir / name).mkdir(parents=True, exist_ok=True)
    panel.project_state.current_config = "large"
    panel.project_state.publish(ConfigChanged("large"))
    assert [panel.correctness_combo.itemText(i) for i in range(panel.correctness_combo.count())] == [
        autotuning_panel.SAME_CONFIGURATION,
        "large",
        "tiny",
    ]
    panel.budget_minutes.setValue(30)
    panel.correctness_combo.setCurrentText("tiny")
    # other algorithms leave the options alone
    request = panel._snapshot_request()
    assert request.time_budget_s == 0.0 and request.correctness_config == ""
    panel.algorithm_combo.setCurrentText("Ceiling-guided batch search (budgeted)")
    request = panel._snapshot_request()
    assert (request.algorithm, request.time_budget_s, request.correctness_config) == ("7", 1800.0, "tiny")
    # "same as tuning" and the tuning configuration itself send no option
    panel.correctness_combo.setCurrentIndex(0)
    assert panel._snapshot_request().correctness_config == ""
    panel.correctness_combo.setCurrentText("large")
    assert panel._snapshot_request().correctness_config == ""


def test_ceiling_progress_events_drive_the_tiles_and_the_warning(fixture: Fixture) -> None:
    panel = fixture.panel
    for event in (
        {
            "event": "ceiling_plan",
            "target_config": "large",
            "correctness_config": "tiny",
            "threads": 4,
            "budget_s": 600.0,
        },
        {"event": "compile_check", "suggestions": [1], "ok": False, "seconds": 1.0, "excluded": [1]},
        {"event": "correctness_check", "suggestions": [2], "valid": True, "seconds": 0.5, "excluded": []},
        {
            "event": "ceiling_batch",
            "index": 1,
            "batch": [2, 3],
            "base": [],
            "decision": "accepted_with_warning",
            "warning": "batch 2,3 explains little",
            "suspects": [3],
        },
    ):
        panel._on_progress(event)
    captions = [label.text() for label in panel.tile_captions]
    assert "Budget used" in captions and "Compile checks (failed)" in captions
    values = dict(zip(captions, [label.text() for label in panel.tile_values]))
    assert values["Compile checks (failed)"] == "1 (1)" and values["Warnings"] == "1"
    assert panel.plot_stack.currentIndex() == 1
    assert "batch 2,3 explains little" in panel.warning_label.text()


def test_the_stages_of_a_run_are_shown_live_and_after_it(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    assert [panel.views.tabText(i) for i in range(panel.views.count())] == [
        "Selected Suggestions",
        "1 Prediction",
        "2 Autotuning",
    ]
    code = (
        'print(\'@@AT_PROGRESS {"event": "stage_started", "stage": 1, "name": "Reference", "t": 0.0, '
        '"jobs": [{"kind": "measure", "suggestions": []}]}\')\n'
        'print(\'@@AT_PROGRESS {"event": "job_state", "stage": 1, "job": 0, "state": "running", "t": 0.1}\')\n'
    )
    with mock.patch.object(panel, "_redraw_plot") as redraw:
        run_with(fixture, qtbot, code)
        assert redraw.call_count == 1  # for the start of the run; the events of the stages leave the plot alone
    assert [stage.name for stage in panel.stage_view.model.stages] == ["Reference"]
    assert panel.stage_view.model.stages[0].jobs[0].state == "running"
    assert panel.views.currentWidget() is panel.search_view and not panel.search_choice.isHidden()
    panel.stages_radio.click()
    assert panel.search_pages.currentWidget() is panel.stage_view

    # a run that left its events behind, but was killed
    progress = fixture.dot_dp / "auto_tuner" / "progress.jsonl"
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text("\n".join(line[21:-2] for line in code.splitlines()))
    panel._load_progress_from_file()
    assert panel.stage_view.model.stages[0].cancelled

    # a new run starts with an empty graph
    run_with(fixture, qtbot, "print('no events')", finished=False)
    assert panel.stage_view.model.stages == []
    qtbot.waitUntil(lambda: not panel.running, timeout=20000)


# ── unfinished searches ───────────────────────────────────────────────────────


def leave_a_search(dot_dp: Path, **arguments: str) -> Path:
    """The record of a search with one result that was left."""
    path = dot_dp / "auto_tuner" / "run.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    job = {"suggestions": [], "kind": "measure"}
    execution = {"runtime": 1.0, "return_code": 0, "result_valid": True, "thread_sanitizer": True}
    result = {"job": job, "execution": execution, "root_path": "/nowhere"}
    own = {"configuration": "tiny", "executor": "local", "cluster": "", **arguments}
    entries = [
        {"entry": "run", "version": 1, "arguments": own, "inputs": {}},
        {"entry": "stage", "stage": 1, "name": "Reference", "jobs": [job], "t": 0.0},
        {"entry": "result", "stage": 1, "job": 0, "result": result, "t": 1.0},
    ]
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    return path


END_ENTRY = json.dumps({"entry": "end", "reason": "finished"})


def test_an_unfinished_search_can_be_resumed(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(autotuning_panel, "autotuning_missing", lambda _dot_dp: None)
    path = leave_a_search(Path(make_arguments(tmp_path).dot_dp))
    panel = make_fixture(qtbot, tmp_path).panel
    assert not panel.unfinished_banner.isHidden()
    assert "Configuration tiny, on this computer: 1 result recorded" in panel.unfinished_banner.text()

    code = f"print(open({str(path)!r}, 'a').write({END_ENTRY!r} + chr(10)))"
    with mock.patch.object(autotuning_panel, "resume_command", lambda *_args: program(code)):
        panel.resume_button.click()
        assert panel.running and panel.unfinished_banner.isHidden()
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    assert "Resuming the search." in panel.console.text()
    assert panel.unfinished_banner.isHidden()


@pytest.mark.parametrize("answer, starts", [("Resume", "resumed"), ("Discard and Start New", "new"), (None, "")])
def test_a_new_run_asks_about_an_unfinished_search(
    fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder, answer: Any, starts: str
) -> None:
    panel = fixture.panel
    path = leave_a_search(fixture.dot_dp)
    dialog_answers.answer("ask_action", answer)

    def discard(_dot_dp: str) -> None:
        path.unlink()

    with (
        mock.patch.object(autotuning_panel, "resume_command", lambda *_args: program("print('resumed')")),
        mock.patch.object(autotuning_panel, "autotuner_command", lambda *_args: program("print('new')")),
        mock.patch.object(autotuning_panel, "discard", discard),
    ):
        panel.run()
        if starts:
            qtbot.waitUntil(lambda: starts + "\n" in panel.console.text(), timeout=20000)
            qtbot.waitUntil(lambda: not panel.running, timeout=20000)
        else:
            assert not panel.running
    assert path.exists() == (answer != "Discard and Start New")


def test_discarding_is_confirmed_and_its_failure_shown(
    fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder
) -> None:
    panel = fixture.panel
    leave_a_search(fixture.dot_dp)
    panel._update_unfinished()
    dialog_answers.answer("ask_yes_no", False, True)
    with mock.patch.object(autotuning_panel, "discard", lambda _dot_dp: "not possible"):
        panel.discard_button.click()
        assert not dialog_answers.messages("show_error")
        panel.discard_button.click()
        qtbot.waitUntil(lambda: dialog_answers.messages("show_error") == ["not possible"], timeout=20000)
    assert not panel.unfinished_banner.isHidden() and panel.run_button.isEnabled()


@pytest.mark.parametrize("answer, signal_name", [("Resume Later", "SIGTERM"), ("End the Search", "SIGINT")])
def test_closing_asks_what_becomes_of_the_search(
    fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder, answer: str, signal_name: str
) -> None:
    panel = fixture.panel
    assert panel.confirm_close()  # nothing is running
    code = (
        "import signal, time\n"
        "for name in ('SIGTERM', 'SIGINT'):\n"
        "    signal.signal(getattr(signal, name), lambda n, _f: exit(print(signal.Signals(n).name, flush=True)))\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    run_with(fixture, qtbot, code, finished=False)
    qtbot.waitUntil(lambda: "ready" in panel.console.text(), timeout=20000)
    dialog_answers.answer("ask_action", None, answer)
    assert not panel.confirm_close()
    assert panel.running
    assert panel.confirm_close()
    panel.cancel_jobs()
    qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    assert signal_name in panel.console.text()


# --- the predicted selection and its measurement ---


def rated(suggestion: int, selected: bool = True, saved_share: float = 0.4, *excluded_by: str) -> Dict[str, Any]:
    return {
        "suggestion": suggestion,
        "loop": f"a.cpp:{suggestion} do_all",
        "selected": selected,
        "saved_share": saved_share,
        "excluded_by": list(excluded_by),
    }


def add_hotspots(fixture: Fixture, *configurations: str, entries: bool = True) -> None:
    region = {"csid": 1, "typ": "LOOP", "fid": 1, "lineNum": 3, "name": "", "hotness": "YES", "avr": 1.0}
    region.update({"runtimes": [1.0], "runs": [0]}, **({"entries": [1]} if entries else {}))
    directory = fixture.dot_dp / "hotspot_detection"
    directory.mkdir(exist_ok=True)
    (directory / "Hotspots.json").write_text(json.dumps({"code_regions": [region]}))
    runs = [{"run": index, "config": configuration} for index, configuration in enumerate(configurations)]
    Path(sidecar_path(str(fixture.dot_dp))).write_text(json.dumps({"runs": runs}))


def find(
    fixture: Fixture,
    qtbot: QtBot,
    loops: List[Dict[str, Any]],
    runtimes: Dict[str, float],
    status: str = '"return_code": 0, "valid": true, "tsan": true',
    **details: Any,
) -> List[AutotunerRequest]:
    """Runs the steps with an optimizer that rates ``loops`` and a tuner that measures 10 s for the sequential program
    and ``runtimes`` (by configuration) for the selection. Returns the requests of the tuner."""
    requests: List[AutotunerRequest] = []
    selection = json.dumps({"loops": loops, "not_considered": [], **details})

    def tuner(request: AutotunerRequest, _dot_dp: str) -> List[str]:
        requests.append(request)
        event = '@@AT_PROGRESS {"event": "measurement", '
        selected = event + f'"suggestions": [{", ".join(request.evaluate_ids)}], '
        selected += f'"runtime": {runtimes[request.configuration]}, {status}}}'
        sequential = event + '"suggestions": [], "runtime": 10.0, "return_code": 0, "valid": true, "tsan": true}'
        return program(f"print({sequential!r})\nprint({selected!r})")

    optimizer = program(
        "import os\nos.makedirs('optimizer', exist_ok=True)\n"
        f"open('optimizer/selection.json', 'w').write({selection!r})"
    )
    with (
        mock.patch.object(autotuning_panel, "autotuner_command", tuner),
        mock.patch.object(autotuning_panel, "optimizer_command", lambda: optimizer),
    ):
        fixture.panel.find_button.click()
        qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)
        assert requests == []  # a prediction measures nothing
        if fixture.panel.optimizer_section.measure_button.isEnabled():
            fixture.panel.optimizer_section.measure_button.click()
            qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)
    return requests


def test_the_help_explains_both_steps(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    next(button for button in panel.header.findChildren(QPushButton) if button.text() == "Help").click()
    [dialog] = [child for child in panel.children() if isinstance(child, HelpDialog)]
    qtbot.addWidget(dialog)
    text = dialog.text.toPlainText()
    for index in range(1, panel.views.count()):
        assert panel.views.tabText(index) in text


def test_every_step_has_a_row_and_a_tab(fixture: Fixture) -> None:
    panel = fixture.panel
    panel.resize(1200, 800)
    panel.show()
    section = panel.optimizer_section
    assert section.find_button.isVisible() and section.run_button.isVisible() and section.measure_label.isHidden()
    assert section.find_button.objectName() == widgets.VARIANT_PRIMARY != section.run_button.objectName()
    assert not section.apply_button.isEnabled() and not section.measure_button.isEnabled()
    assert not section.apply_search_button.isEnabled()
    QApplication.processEvents()
    for label in (section.predict_label, section.search_label):
        assert label.height() >= label.heightForWidth(label.width())  # not cut off
    # nothing to choose from before the first search
    panel.views.setCurrentWidget(panel.search_view)
    assert "searches for the fastest combination" in panel.plot_empty_label.text()
    assert panel.plot_empty_label.isVisible() and not panel.search_choice.isVisible() and not panel.tiles.isVisible()

    assert section.run_label.text().startswith("Measured on this computer")
    assert not panel.splitter.settings_visible()
    panel.settings_buttons[SEARCH].click()
    assert panel.algorithm_combo.isVisible() and panel.threads.isVisible() and not section.run_label.isVisible()
    # the settings take half of a small window
    panel.resize(930, 700)
    actions = (section.find_button, section.measure_button, section.apply_button, section.run_button)
    for _step in (SEARCH, PREDICTION):
        QApplication.processEvents()
        for button in (*actions, *panel.settings_buttons.values()):
            assert button.width() >= button.sizeHint().width()
        for label in (section.predict_label, section.measure_label, section.search_label):
            assert label.height() >= label.heightForWidth(label.width())  # not cut off
        panel.settings_buttons[PREDICTION].click()
    # in one row again once there is room, the settings right after the prediction
    panel.settings_buttons[PREDICTION].click()
    panel.resize(1400, 700)
    QApplication.processEvents()
    row = (section.find_button, panel.settings_buttons[PREDICTION], section.measure_button, section.apply_button)
    assert [button.x() for button in row] == sorted(button.x() for button in row)
    assert all(section.prediction_actions.indexOf(button) >= 0 for button in row)


def test_a_good_selection_is_predicted_measured_and_applied(fixture: Fixture, qtbot: QtBot) -> None:
    panel = fixture.panel
    applied: List[List[str]] = []
    panel._apply_selection = lambda suggestions: applied.append(list(suggestions))
    fixture.listen(AutotuningFinished)
    add_patches(fixture, "3", "4", "5")
    add_hotspots(fixture, "tiny")
    panel.algorithm_combo.setCurrentText("Ceiling-guided batch search (budgeted)")
    panel.budget_minutes.setValue(5)
    panel.repetitions.setValue(4)
    loops = [rated(3), rated(4, False, 0.2, "a.cpp:3 do_all"), rated(5, False, -0.1)]

    [request] = find(fixture, qtbot, loops, {"tiny": 5.0})

    # exactly the selection, and none of the settings of a search
    assert (request.mode, request.evaluate_ids, request.exact_combination) == ("evaluate", ("3",), True)
    assert (request.algorithm, request.time_budget_s, request.repetitions) == ("0", 0.0, 4)
    section = panel.optimizer_section
    assert section.predict_label.text() == "1 of 3 rated loops selected, saving 40% compared to sequential execution"
    assert section.measure_label.text() == "tiny: sequential 10 s → 5 s (2.00x)"
    assert section.apply_button.objectName() == widgets.VARIANT_PRIMARY != section.measure_button.objectName()
    assert panel.views.currentWidget() is section.chart
    assert all(label.isHidden() for label in section.best_labels.values())  # nothing to compare with
    assert panel.header.chip.text() == "Selection measured: 2.00x" and section.banner.isHidden()
    assert not panel.find_button.is_running() and panel.run_button.isEnabled()
    assert fixture.events == [AutotuningFinished()]
    section.apply_button.click()
    assert applied == [["3"]]


def shown_results(suggestions: SelectedSuggestions) -> List[List[str]]:
    """ID and the columns about the results, in the order of the table."""
    proxy = suggestions.table.proxy
    columns = [0, *range(len(COLUMNS), proxy.columnCount())]
    return [[str(proxy.index(row, column).data()) for column in columns] for row in range(proxy.rowCount())]


def test_the_results_of_prediction_and_search_are_shown_together(fixture: Fixture, qtbot: QtBot) -> None:
    panel, section = fixture.panel, fixture.panel.optimizer_section
    suggestions = section.suggestions
    applied: List[List[str]] = []
    panel._apply_selection = lambda ids: applied.append(list(ids))
    add_patches(fixture, "3", "4", "6")
    add_hotspots(fixture, "tiny")
    (fixture.dot_dp / "auto_tuner").mkdir()
    results = fixture.dot_dp / "auto_tuner" / "results.json"

    def store(speedup: float, **more: str) -> str:
        entry = {"applied_suggestions": [3, 6], "speedup": speedup, **more}
        results.write_text(json.dumps({"tiny": entry}))
        panel.project_state.publish(AutotuningFinished())
        return panel.header.chip.text()

    # 5 has no patch
    find(fixture, qtbot, [rated(3), rated(4, False, 0.2, "a.cpp:3 do_all"), rated(5, saved_share=0.1)], {"tiny": 5.0})
    assert not section.apply_search_button.isEnabled() and shown_results(suggestions)[1] == ["5", "✓", "–", "10.0%"]

    # the faster measured combination is the best one, unless the machines differ
    def get_recommended() -> List[bool]:
        steps = ((PREDICTION, section.apply_button), (SEARCH, section.apply_search_button))
        for step, button in steps:
            assert section.best_labels[step].isHidden() == (button.objectName() != widgets.VARIANT_PRIMARY)
        return [button.objectName() == widgets.VARIANT_PRIMARY for _step, button in steps]

    assert store(1.5) == "Best combination: 3" and get_recommended() == [True, False]
    for speedup in (1.99, 3.0):
        assert store(speedup) == "Best combination: 3, 6" and get_recommended() == [False, True]
    assert store(1.5, machine="lab") == "Best combination: 3, 6 (measured on lab)"
    store(1.5)

    assert section.search_label.text() == "2 suggestions selected, tiny: 1.50x"
    selected = [["3", "✓", "✓", "40.0%"], ["5", "✓", "–", "10.0%"], ["6", "not rated", "✓", "–"]]
    assert shown_results(suggestions) == selected
    alignments = [
        suggestions.table.proxy.index(0, len(COLUMNS) + column).data(Qt.ItemDataRole.TextAlignmentRole)
        for column in range(3)
    ]
    assert alignments == [int(Qt.AlignmentFlag.AlignCenter)] * 2 + [None]
    suggestions.all_radio.setChecked(True)
    assert shown_results(suggestions)[1] == ["4", "excluded by a.cpp:3 do_all", "–", "20.0%"]
    suggestions.table.select_id("3")
    assert suggestions.details.title.text() == "Suggestion 3" and suggestions.details.patch_view.toPlainText() == "x"
    suggestions.table.select_id("5")
    assert suggestions.details.patch_view.toPlainText() == ""
    section.apply_search_button.click()
    assert applied == [["3", "6"]]

    # the ids can belong to other loops after another pattern detection
    patterns = fixture.dot_dp / "explorer" / "patterns.json"
    patterns.parent.mkdir(exist_ok=True)
    patterns.write_text("{}")
    later = results.stat().st_mtime + 10
    os.utime(patterns, (later, later))
    panel.project_state.publish(AutotuningFinished())
    assert "Out of date" in section.search_label.text() and not section.apply_search_button.isEnabled()
    assert not section.apply_button.isEnabled() and suggestions.search_ids == []


@pytest.mark.parametrize(
    "runtime, status, message, can_be_applied",
    [
        (9.9, '"return_code": 0, "valid": true, "tsan": true', "not faster than the sequential program", True),
        (5.0, '"return_code": 0, "valid": false, "tsan": true', "tiny: wrong output", False),
        (0.0, '"return_code": 1, "valid": false, "tsan": true', "tiny: does not compile or run", False),
        (5.0, '"application_failed": true, "return_code": 0', "tiny: the patches could not be applied", False),
    ],
)
def test_the_autotuning_is_offered_but_not_started_without_a_good_selection(
    fixture: Fixture, qtbot: QtBot, runtime: float, status: str, message: str, can_be_applied: bool
) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")

    assert len(find(fixture, qtbot, [rated(3)], {"tiny": runtime}, status)) == 1

    section = fixture.panel.optimizer_section
    assert not section.banner.isHidden() and message in section.banner.text()
    assert "search for a better combination" in section.banner.text()
    assert section.run_button.objectName() == widgets.VARIANT_PRIMARY
    assert section.apply_button.isEnabled() == can_be_applied
    assert fixture.panel.header.chip.text() == "No good selection found"
    assert not fixture.panel.running


def test_nothing_is_measured_if_no_loop_is_selected(fixture: Fixture, qtbot: QtBot) -> None:
    add_hotspots(fixture, "tiny")
    assert find(fixture, qtbot, [rated(3, False, -0.2)], {}) == []
    section = fixture.panel.optimizer_section
    assert not section.suggestions.table.filter_bar.isHidden() and not shown_results(section.suggestions)
    section.suggestions.all_radio.setChecked(True)
    assert len(shown_results(section.suggestions)) == 1
    assert "none of the rated loops to pay off" in section.banner.text() and not section.apply_button.isEnabled()


@pytest.mark.parametrize("measured", [False, True])
def test_the_optimizer_needs_hotspots_with_entries(fixture: Fixture, qtbot: QtBot, measured: bool) -> None:
    if measured:
        add_hotspots(fixture, "tiny", entries=False)
    fixture.panel.find_selection()
    assert not fixture.panel.running
    text = fixture.panel.optimizer_section.banner.text()
    assert "Hotspots stage" in text and ("older version" in text) == measured


def test_the_prediction_is_evaluated_for_the_chosen_configurations(
    fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder
) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "small", "tiny")
    for name in ("broken", "other", "small", "tiny"):
        (fixture.dot_dp / "project" / "configs" / name).mkdir(parents=True, exist_ok=True)
    panel, section = fixture.panel, fixture.panel.optimizer_section
    panel.threads.setCurrentText("4")  # auto depends on the computer
    scaling = {"0": [0.0, 0.1, 0.1, 0.1], "1": [0.0, 3.0, 4.0, 5.0]}
    loop = {**rated(3), "saved_times": {"0": 0.1, "1": 5.0}, "scaling": scaling}
    requests = find(fixture, qtbot, [loop], {"tiny": 5.0}, program_times={"0": 1.0, "1": 10.0}, threads=4)
    assert [request.configuration for request in requests] == ["tiny"] and section.evaluation_radio.isChecked()
    assert section.evaluate_button.objectName() != widgets.VARIANT_PRIMARY

    with mock.patch("os.cpu_count", return_value=8):
        section.evaluate_button.click()
    [dialog] = panel.findChildren(ConfigurationDialog)
    threads = {count: (check.isChecked(), check.isEnabled()) for count, check in dialog.thread_checks.items()}
    assert threads == {1: (False, True), 2: (True, True), 4: (True, False), 8: (True, True)}
    dialog.thread_checks[1].setChecked(True)
    dialog.thread_checks[2].setChecked(False)
    dialog.more_threads.setText("6, x")
    assert not dialog.start_button.isEnabled()
    dialog.more_threads.setText("6, 8, 4")
    assert dialog.start_button.isEnabled()
    panel.threads.setCurrentText("2")  # the evaluation uses the threads of the prediction
    assert {name: check.isChecked() for name, check in dialog.checks.items()} == {
        "broken": False,
        "other": False,
        "small": True,
        "tiny": True,
    }
    for name in ("small", "tiny"):
        dialog.checks[name].setChecked(False)
    assert not dialog.start_button.isEnabled()
    for name in ("broken", "other", "small"):
        dialog.checks[name].setChecked(True)

    def tuner(request: AutotunerRequest, _dot_dp: str) -> List[str]:
        if request.configuration == "broken":
            return program("raise SystemExit(1)")
        assert (request.threads, request.scaling_threads) == ("4", (1, 6, 8))
        scaling = '@@AT_PROGRESS {"event": "scaling", "threads": %d, "runtime": %s, "return_code": %d, "valid": true, '
        scaling += '"tsan": true, "application_failed": false}'
        event = '@@AT_PROGRESS {"event": "measurement", "suggestions": [%s], "runtime": %s, "return_code": 0, '
        event += '"valid": true, "tsan": true}'
        events = [
            event % ("", 10.0),
            event % ("3", 5.0),
            scaling % (1, 20.0, 0),
            scaling % (6, 4.0, 0),
            scaling % (8, 0.0, 1),
        ]
        return program("\n".join(f"print({text!r})" for text in events))

    with mock.patch.object(autotuning_panel, "autotuner_command", tuner):
        dialog.start_button.click()
        assert section.evaluate_button.is_running() and not section.measure_button.isEnabled()
        section.refresh("tiny")  # after each configuration
        assert section.evaluate_button.objectName() == widgets.VARIANT_DANGER
        row = section.measuring_row
        assert not row.isHidden() and row.bar.maximum() == 3 * 6 and "(1 of 3 configurations)" in row.label.text()
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)

    assert row.isHidden() and row.bar.value() == 2 * 6 and "(3 of 3 configurations)" in row.label.text()
    # the others are measured in spite of the first failure
    assert "Not measured: broken" in section.banner.text() and section.evaluate_button.isEnabled()
    assert {m.configuration: round(m.speedup, 2) for m in section.measurements} == {
        "tiny": 2.0,
        "other": 2.0,
        "small": 2.0,
    }
    # the other numbers of threads do not decide whether the selection can be applied
    section.refresh("tiny")
    assert section.verdict == "good" and section.apply_button.isEnabled()
    assert "and 2 other configurations" in section.measure_label.text()
    view = section.evaluation_view
    assert "(2 measurements of 2 configurations)" in view.summary_label.text()
    assert "no hotspot data" in view.note_label.text() and "small, 8 threads: does not" in view.note_label.text()
    assert "only predicted for" not in view.note_label.text() and "for up to 4 threads" in view.note_label.text()
    assert len(view.figure.axes) == 1 and all(name in view.legend_label.text() for name in ("tiny", "other *", "small"))

    section.savings_radio.setChecked(True)
    assert section.results.currentWidget() is section.loops_chart


def test_the_measurements_of_all_configurations_are_kept(fixture: Fixture, qtbot: QtBot) -> None:
    """Until the next prediction. A configuration which can not be measured any more loses its measurement."""
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    section = fixture.panel.optimizer_section

    def measure(configuration: str, script: str) -> List[str]:
        fixture.panel.project_state.current_config = configuration
        with mock.patch.object(autotuning_panel, "autotuner_command", lambda *_: program(script)):
            section.measure_button.click()
            qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)
        return [measurement.configuration for measurement in section.measurements]

    find(fixture, qtbot, [rated(3)], {"tiny": 5.0})
    events = [
        '@@AT_PROGRESS {"event": "measurement", "suggestions": [%s], "runtime": %s, "return_code": 0, "valid": true, '
        '"tsan": true}' % values
        for values in (("", 10.0), ("3", 4.0))
    ]
    assert measure("small", "\n".join(f"print({event!r})" for event in events)) == ["small", "tiny"]
    assert measure("small", "raise SystemExit(1)") == ["tiny"]
    assert find(fixture, qtbot, [rated(3, False, -0.2)], {}) == [] and not section.measurements


def test_the_progress_is_shown_while_the_optimizer_runs(fixture: Fixture, qtbot: QtBot) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    panel, go_on = fixture.panel, fixture.dot_dp / "go_on"
    section = panel.optimizer_section
    page = section.waiting_page
    selection = json.dumps({"loops": [rated(3)], "not_considered": []})
    optimizer = program(
        "import os, time\n"
        'print(\'@@OPT_PROGRESS {"event": "phase", "phase": "saving"}\', flush=True)\n'
        f"while not os.path.exists({str(go_on)!r}): time.sleep(0.02)\n"
        "os.makedirs('optimizer', exist_ok=True)\n"
        f"open('optimizer/selection.json', 'w').write({selection!r})"
    )
    with mock.patch.object(autotuning_panel, "optimizer_command", lambda: optimizer):
        panel.find_selection()
        assert "<b>▸ Load the data…</b>" in page.phases.text() and page.bar.value() < 100
        qtbot.waitUntil(lambda: "<b>▸ Save the results…</b>" in page.phases.text(), timeout=20000)
        value = page.bar.value()
        assert 500 < value < 1000 and "second prediction" in page.remaining_label.text()
        qtbot.waitUntil(lambda: page.bar.value() > value, timeout=20000)
        section.refresh("tiny")  # e.g. another configuration is selected meanwhile
        assert section.chart.currentWidget() is page
        assert "✓ Select the loops" in page.phases.text()
        go_on.touch()
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    assert section.chart.currentIndex() == 1 and "@@OPT" not in panel.console.toPlainText()


def test_the_cost_functions_belong_to_the_prediction(fixture: Fixture, qtbot: QtBot) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    section = fixture.panel.optimizer_section
    find(fixture, qtbot, [rated(3)], {"tiny": 5.0})
    # of an optimizer which does not store them
    assert not section.cost_button.isEnabled() and "again" in section.cost_button.toolTip()

    cost_tree = fixture.dot_dp / "optimizer" / "cost_tree.json"
    cost_tree.write_text(json.dumps(make_data()))
    section.refresh("tiny")
    section.cost_button.click()
    window = section.findChild(CostTreeWindow)
    assert window is not None and window.isVisible()
    section.cost_button.click()
    assert section.findChildren(CostTreeWindow) == [window]

    find(fixture, qtbot, [rated(3)], {"tiny": 5.0})
    qtbot.waitUntil(lambda: section.findChild(CostTreeWindow) is None)
    assert not cost_tree.exists()


@pytest.mark.parametrize("answer", ["accept", "decline", "close", "stop", "failure"])
def test_the_first_prediction_measures_this_computer(
    fixture: Fixture, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """It waits until the user accepted or declined the formulas."""
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    panel, section, dot_dp = fixture.panel, fixture.panel.optimizer_section, str(fixture.dot_dp)
    go_on = threading.Event()

    def measure(threads: int, log: Callable[[str], object]) -> computer_measurement.ComputerMeasurement:
        go_on.wait(10)
        log("a measured value")
        if answer == "failure":
            raise RuntimeError("no compiler")
        return make_measurement(threads)

    monkeypatch.setattr(computer_measurement, "is_needed", lambda _dot_dp, _threads: True)
    monkeypatch.setattr(computer_measurement, "measure", measure)
    selection = json.dumps({"loops": [rated(3)], "not_considered": []})
    optimizer = program(
        "import os\nos.makedirs('optimizer', exist_ok=True)\n"
        f"open('optimizer/selection.json', 'w').write({selection!r})"
    )
    monkeypatch.setattr(autotuning_panel, "optimizer_command", lambda: optimizer)
    panel.find_button.click()
    assert panel.running and "Measure this computer" in section.waiting_page.phases.text()
    if answer == "stop":
        panel.find_button.click()
    go_on.set()
    if answer in ("accept", "decline", "close"):
        qtbot.waitUntil(lambda: bool(panel.findChildren(MeasurementReview)))
        [review] = panel.findChildren(MeasurementReview)
        assert panel.running and system_store.load_system(dot_dp) is None
        {"accept": review.accept_button.click, "decline": review.decline_button.click}.get(answer, review.close)()
    qtbot.waitUntil(lambda: not panel.running, timeout=20000)

    assert (section.selection is not None) == (answer not in ("close", "stop"))
    system = system_store.load_system(dot_dp)
    if answer in ("accept", "decline"):
        assert system is not None and bool(system["parallel_loop_models"]["models"]) == (answer == "accept")
    else:
        assert system is None
    assert "a measured value" in panel.console.toPlainText()
    assert ("no compiler" in panel.console.toPlainText()) == (answer == "failure")


def test_a_failing_step_ends_the_run(fixture: Fixture, qtbot: QtBot) -> None:
    opened: List[bool] = []
    fixture.panel.output_requested.connect(lambda: opened.append(True))
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    with mock.patch.object(autotuning_panel, "optimizer_command", lambda: program("import sys; sys.exit(2)")):
        fixture.panel.find_selection()
        qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)
    assert "The optimizer failed" in fixture.panel.optimizer_section.banner.text()
    assert fixture.panel.header.chip.text() == "Prediction failed"
    assert opened == [True]  # the reason is in the output
    with mock.patch.object(autotuning_panel, "optimizer_command", lambda: ["/nonexistent/optimizer"]):
        fixture.panel.find_selection()
        qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)
    assert "The optimizer failed" in fixture.panel.optimizer_section.banner.text()


def test_the_steps_can_be_stopped(fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder) -> None:
    add_hotspots(fixture, "tiny")
    panel = fixture.panel
    with mock.patch.object(autotuning_panel, "optimizer_command", lambda: program("import time; time.sleep(60)")):
        panel.find_selection()
        assert panel.find_button.is_running() and not panel.run_button.is_running()
        # nothing to be resumed, so closing the window does not ask
        assert panel.confirm_close()
        panel.stop()
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    assert fixture.status.text() == "Stopped" and not panel.find_button.is_running()
    assert panel.optimizer_section.banner.isHidden()


def test_an_unmeasured_or_outdated_selection(
    fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    find(fixture, qtbot, [rated(3), rated(9)], {"tiny": 5.0})
    panel, section = fixture.panel, fixture.panel.optimizer_section
    assert section.predict_label.text().endswith("without a patch: a.cpp:9 do_all")
    # as after a stop between the two steps
    (fixture.dot_dp / "optimizer" / "selection_measurements.json").unlink()
    panel.project_state.publish(PatternsChanged())
    assert panel.header.chip.text() == "Selection predicted, not measured"
    assert section.measure_button.objectName() == widgets.VARIANT_PRIMARY
    applied: List[Any] = []
    panel._apply_selection = applied.append
    dialog_answers.answer("ask_yes_no", False)
    section.apply_button.click()
    assert applied == [] and dialog_answers.titles("ask_yes_no") == ["Apply Selection"]

    hotspots = fixture.dot_dp / "hotspot_detection" / "Hotspots.json"
    later = hotspots.stat().st_mtime + 100
    os.utime(hotspots, (later, later))
    panel.project_state.publish(HotspotsChanged())
    assert "Out of date" in section.predict_label.text() and not section.apply_button.isEnabled()


def test_the_settings_of_the_measurement_open_next_to_the_prediction(
    fixture: Fixture, qtbot: QtBot, dialog_answers: DialogRecorder
) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    panel, section = fixture.panel, fixture.panel.optimizer_section
    find(fixture, qtbot, [rated(3)], {"tiny": 5.0})
    panel.show()
    panel.threads.setCurrentText("4")
    assert (
        section.run_label.text()
        == "Measured on this computer, 4 threads, 3 runs per program; the output is not checked"
    )
    panel.settings_buttons[PREDICTION].click()
    assert panel.threads.isVisible() and panel.execution_section.isVisible()
    panel.repetitions.setValue(5)
    assert section.run_label.text().endswith("4 threads, 5 runs per program; the output is not checked")
    panel.settings_buttons[PREDICTION].click()
    assert not panel.threads.isVisible()

    # a missing setting is shown right there
    panel.execution_section.cluster_radio.click()
    assert "a cluster (none selected)" in section.run_label.text()
    panel.measure_selection()
    assert dialog_answers.titles("show_error") == ["No Cluster Selected"]
    assert panel.execution_section.isVisible() and not panel.running


def test_the_result_of_an_earlier_search_is_kept(fixture: Fixture, qtbot: QtBot) -> None:
    add_patches(fixture, "3", "7")
    add_hotspots(fixture, "tiny")
    results = fixture.dot_dp / "auto_tuner" / "results.json"
    results.parent.mkdir(exist_ok=True)
    results.write_text(json.dumps({"tiny": {"applied_suggestions": ["7"], "speedup": 1.5}}))
    progress = results.parent / "progress.jsonl"
    searched = '{"event": "measurement", "suggestions": [7], "runtime": 6.0, "return_code": 0, "valid": true}\n'
    progress.write_text(searched)
    fixture.panel._load_progress_from_file()
    original = AutotuningPanel._launch_tuner

    def launch(panel: AutotuningPanel, *arguments: Any) -> None:
        results.write_text(json.dumps({"tiny": {"applied_suggestions": ["3"], "speedup": 2.0}}))
        progress.write_text("")
        original(panel, *arguments)

    with mock.patch.object(AutotuningPanel, "_launch_tuner", launch):
        find(fixture, qtbot, [rated(3)], {"tiny": 5.0})

    assert json.loads(results.read_text())["tiny"]["applied_suggestions"] == ["7"]
    # its charts as well
    assert progress.read_text() == searched
    assert [measurement.suggestions for measurement in fixture.panel.progress_model.measurements] == [[7]]


def test_the_optimizer_predicts_for_the_threads_of_the_measurement(fixture: Fixture, qtbot: QtBot) -> None:
    add_hotspots(fixture, "tiny")
    optimizer = program("import os; print('threads', os.environ['OMP_NUM_THREADS'])")
    with (
        mock.patch.object(autotuning_panel, "optimizer_command", lambda: optimizer),
        mock.patch("os.cpu_count", return_value=12),
    ):
        for threads in ("auto", "4"):
            fixture.panel.threads.setCurrentText(threads)
            fixture.panel.find_selection()
            qtbot.waitUntil(lambda: not fixture.panel.running, timeout=20000)
            assert "threads " + {"auto": "6", "4": "4"}[threads] in fixture.panel.console.text()


def test_a_measurement_that_could_not_run_keeps_the_selection(fixture: Fixture, qtbot: QtBot) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    find(fixture, qtbot, [rated(3)], {"tiny": 5.0})
    panel, section = fixture.panel, fixture.panel.optimizer_section
    with mock.patch.object(autotuning_panel, "autotuner_command", lambda *_arguments: program("print('refused')")):
        section.measure_button.click()
        qtbot.waitUntil(lambda: not panel.running, timeout=20000)
    assert panel.header.chip.text() == "Measurement failed" and "patches were refused" in section.banner.text()
    assert section.measure_button.isEnabled() and section.selection is not None and section.measurements == []
    # more measurements would fail as well
    assert section.run_button.objectName() != widgets.VARIANT_PRIMARY


def test_each_step_has_settings_of_its_own(fixture: Fixture) -> None:
    panel = fixture.panel
    prediction, search = panel.settings_buttons[PREDICTION], panel.settings_buttons[SEARCH]
    panel.show()
    assert prediction.text() == search.text() == "▸ Show Settings"
    prediction.click()
    assert panel.settings_title.text() == "Prediction Settings" and prediction.text() == "◂ Hide Settings"
    assert panel.system_button.isVisible() and panel.threads.isVisible()
    # nothing of the search, also in the shared card
    assert not panel.algorithm_combo.isVisible() and not panel.execution_section.local_workers.isVisible()

    search.click()  # the column shows the other settings
    assert panel.settings_title.text() == "Autotuning Settings"
    assert (prediction.text(), search.text()) == ("▸ Show Settings", "◂ Hide Settings")
    assert not panel.system_button.isVisible() and panel.threads.isVisible()
    assert panel.algorithm_combo.isVisible() and panel.execution_section.local_workers.isVisible()
    search.click()
    assert not panel.splitter.settings_visible() and search.text() == "▸ Show Settings"

    # a missing setting is shown in the settings of the step that needs it
    panel.execution_section.cluster_radio.click()
    panel._run_new(lambda _request: None, PREDICTION)
    assert panel.settings_step == PREDICTION and panel.splitter.settings_visible()


def test_the_system_is_set_up_for_the_selected_threads(fixture: Fixture) -> None:
    panel = fixture.panel
    panel.threads.setCurrentText("4")
    panel.system_button.click()  # also before the first prediction
    [window] = panel.findChildren(SystemSetupDialog)
    assert window.setup.threads == 4
    panel.threads.setCurrentText("8")
    panel.system_button.click()
    assert panel.findChildren(SystemSetupDialog) == [window] and window.setup.threads == 8


def test_saving_the_system_makes_the_selection_outdated(fixture: Fixture, qtbot: QtBot) -> None:
    add_patches(fixture, "3")
    add_hotspots(fixture, "tiny")
    panel, section = fixture.panel, fixture.panel.optimizer_section
    panel.threads.setCurrentText("4")
    find(fixture, qtbot, [rated(3)], {"tiny": 5.0})
    dot_dp = str(fixture.dot_dp)
    used = system_store.USED_CONFIGURATION
    system_store.write_used_configuration(os.path.join(dot_dp, used), system_store.resolve(dot_dp, 4))
    selection = fixture.dot_dp / "optimizer" / "selection.json"
    selection.write_text(json.dumps({**json.loads(selection.read_text()), "system_configuration": used}))
    panel.project_state.publish(PatternsChanged())
    assert "Out of date" not in section.predict_label.text()

    panel.system_button.click()
    [window] = panel.findChildren(SystemSetupDialog)
    window.slowdown_edit.clear()
    QTest.keyClicks(window.slowdown_edit, "30")
    window.save_button.click()
    assert "Out of date" in section.predict_label.text() and not section.apply_button.isEnabled()
