# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import shutil
import subprocess
from pathlib import Path
from typing import List

import pytest
from PySide6.QtWidgets import QPushButton
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.main_window import MainWindow
from discopop_library.ProjectManager.qt_gui import dialogs
from discopop_library.ProjectManager.qt_gui.panels import apply_panel
from discopop_library.ProjectManager.qt_gui.panels.apply_panel import ApplyPanel
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.tabs import TAB_APPLY, TAB_BUILD, TAB_PATTERN_DETECTION, TAB_PROFILING
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services import apply_suggestions as service
from discopop_library.ProjectManager.services.patches import applied_suggestions
from discopop_library.ProjectManager.services.project_state import ProjectState, SourcesChanged
from discopop_library.ProjectManager.services.test_apply_suggestions import (
    killed_transaction,
    SECOND,
    SOURCE,
    make_patch_project,
    make_two_hunk_project,
)
from discopop_library.ProjectManager.services.workflow_status import StageState


class FakeTabs:
    def __init__(self) -> None:
        self.shown: List[str] = []

    def show_tab(self, name: str) -> None:
        self.shown.append(name)

    def current_tab(self) -> str:
        return ""

    def set_tab_enabled(self, name: str, enabled: bool, tooltip: str = "") -> None:
        pass

    def set_tab_title(self, name: str, title: str) -> None:
        pass


def make_panel(
    qtbot: QtBot, tmp_path: Path, *, with_outside: bool = False, patches: bool = True, two_hunks: bool = False
) -> ApplyPanel:
    if two_hunks:
        arguments = make_two_hunk_project(tmp_path)
    elif patches:
        arguments = make_patch_project(tmp_path, with_outside=with_outside)
    else:
        (tmp_path / "project").mkdir()
        arguments = make_arguments(tmp_path / "project")
    status = StatusLine()
    qtbot.addWidget(status)
    panel = ApplyPanel(arguments, ProjectState(), status, FakeTabs())
    qtbot.addWidget(panel)
    panel.test_status = status  # type: ignore[attr-defined]
    return panel


def idle(qtbot: QtBot, panel: ApplyPanel) -> None:
    """Wait until the background work of the panel (and what it chains) is done."""
    qtbot.wait(20)
    qtbot.waitUntil(lambda: not panel._work_running and not panel._preview_timer.isActive(), timeout=10000)


def source_of(panel: ApplyPanel) -> str:
    return (Path(panel.arguments.project_root) / "main.c").read_text()


def events_of(panel: ApplyPanel) -> List[object]:
    events: List[object] = []
    panel.project_state.subscribe(SourcesChanged, events.append)
    return events


def test_the_stage_is_locked_without_suggestions(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path, patches=False)
    panel.show()
    assert panel.no_suggestions_banner.isVisible()
    assert not panel.apply_button.isEnabled() and not panel.undo_action.isEnabled()
    assert panel.header.chip.text() == apply_panel.NOTHING_APPLIED
    goto = panel.no_suggestions_banner.findChild(QPushButton)
    assert goto is not None
    goto.click()  # Go to Pattern Detection
    assert panel._tabs.shown == [TAB_PATTERN_DETECTION]  # type: ignore[attr-defined]


def test_nothing_is_selected_at_first(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path)
    panel.show()
    assert not panel.no_suggestions_banner.isVisible()
    assert panel.selector.get_selected_ids() == []
    panel.update_preview()
    assert panel.preview_note.text() == apply_panel.SELECT_HINT
    assert panel.apply_button.isEnabled() and not panel.undo_action.isEnabled()


def test_the_preview_shows_the_combined_diff(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path)
    panel.selector.set_selected_ids(["1", "2"])
    panel.update_preview()
    idle(qtbot, panel)
    text = panel.preview_view.toPlainText()
    assert "+  int x = 1;" in text and "+  int y = 2;" in text
    assert source_of(panel) == SOURCE
    assert panel.summary_label.text() == "2 selected"


def test_the_autotuners_best_combination_is_selected(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path)
    assert not panel.best_button.isEnabled() and panel.best_button.toolTip() == apply_panel.NO_BEST_TOOLTIP
    results = Path(panel.arguments.dot_dp, "auto_tuner", "results.json")
    results.parent.mkdir()
    results.write_text(json.dumps({"tiny": {"applied_suggestions": ["2"]}}))
    panel.project_state.current_config = "tiny"
    panel.refresh()
    assert panel.best_button.isEnabled()
    panel.best_button.click()
    assert panel.selector.get_selected_ids() == ["2"]


def test_apply_and_undo_change_the_sources_and_publish_the_change(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    panel = make_panel(qtbot, tmp_path)
    events = events_of(panel)
    panel.selector.set_selected_ids(["1"])
    panel.apply_button.click()
    idle(qtbot, panel)
    assert "int x = 1;" in source_of(panel) and applied_suggestions(panel.arguments.dot_dp) == ["1"]
    assert len(events) == 1
    assert panel.header.chip.text() == "1 applied: 1" and panel.undo_action.isEnabled()
    assert panel.test_status.text() == "Applied suggestion(s) 1."  # type: ignore[attr-defined]

    dialog_answers.answer("ask_yes_no", True)
    panel.undo_action.trigger()
    idle(qtbot, panel)
    assert "1" in dialog_answers.messages("ask_yes_no")[0] and dialog_answers.titles("ask_yes_no") == [
        "Undo applied suggestions"
    ]
    assert source_of(panel) == SOURCE and applied_suggestions(panel.arguments.dot_dp) == []
    assert len(events) == 2
    assert panel.header.chip.text() == apply_panel.NOTHING_APPLIED and not panel.undo_action.isEnabled()


def test_a_failed_application_is_reported(qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder) -> None:
    panel = make_panel(qtbot, tmp_path)
    events = events_of(panel)
    (Path(panel.arguments.project_root) / "main.c").write_text("int main() { return 42; }\n")
    panel.selector.set_selected_ids(["1"])
    panel.apply_button.click()
    idle(qtbot, panel)
    assert dialog_answers.titles("show_error") == ["Apply Suggestions"]
    assert "rejected" in dialog_answers.messages("show_error")[0]
    assert events == [] and applied_suggestions(panel.arguments.dot_dp) == []


def test_without_a_selection_nothing_happens(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path)
    events = events_of(panel)
    panel.apply_button.click()
    assert panel.test_status.text() == "Nothing selected that can still be applied."  # type: ignore[attr-defined]
    assert events == [] and source_of(panel) == SOURCE


@pytest.mark.parametrize("answer", [False, True])
def test_patches_outside_the_project_need_a_confirmation(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder, answer: bool
) -> None:
    panel = make_panel(qtbot, tmp_path, with_outside=True)
    other = tmp_path / "outside" / "other.c"
    dialog_answers.answer("ask_yes_no", answer)
    panel.selector.set_selected_ids(["1", "3"])
    panel.apply_button.click()
    idle(qtbot, panel)
    assert dialog_answers.titles("ask_yes_no") == ["Files outside the project"]
    assert str(other) in dialog_answers.messages("ask_yes_no")[0]
    if answer:
        assert applied_suggestions(panel.arguments.dot_dp) == ["1", "3"] and "int z = 3;" in other.read_text()
    else:
        assert applied_suggestions(panel.arguments.dot_dp) == [] and other.read_text() == SECOND
        assert source_of(panel) == SOURCE


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-C", str(root), *args],
        check=True,
        capture_output=True,
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_uncommitted_changes_of_a_git_project_are_warned_about(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path)
    root = Path(panel.arguments.project_root)
    panel.show()
    qtbot.wait(300)
    assert not panel.git_banner.isVisible()  # not a repository
    _git(root, "init", "-q")
    _git(root, "add", "main.c")
    _git(root, "commit", "-q", "-m", "init")
    panel._check_git()
    qtbot.wait(300)
    assert not panel.git_banner.isVisible()
    (root / "main.c").write_text(SOURCE + "\n")
    panel._check_git()
    qtbot.waitUntil(panel.git_banner.isVisible, timeout=5000)
    assert "uncommitted" in panel.git_banner.text()


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_apply_asks_before_patching_files_with_uncommitted_changes(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    panel = make_panel(qtbot, tmp_path)
    root = Path(panel.arguments.project_root)
    _git(root, "init", "-q")
    _git(root, "add", "main.c")
    _git(root, "commit", "-q", "-m", "init")
    (root / "main.c").write_text(SOURCE + "\n")
    dialog_answers.answer("ask_yes_no", False)
    panel.selector.set_selected_ids(["1"])
    panel.apply_button.click()
    idle(qtbot, panel)
    assert dialog_answers.titles("ask_yes_no") == ["Uncommitted changes"]
    assert source_of(panel) == SOURCE + "\n" and applied_suggestions(panel.arguments.dot_dp) == []


def test_the_stages_made_from_the_old_sources_turn_stale(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    from discopop_library.ProjectManager.configurations.builds import BuildRecord, write_build

    arguments = make_patch_project(tmp_path)
    dot_dp = Path(arguments.dot_dp)
    for name in ("Data.xml", "dynamic_dependencies.txt", "loop_counter_output.txt", "reduction.txt"):
        (dot_dp / "profiler").mkdir(exist_ok=True)
        (dot_dp / "profiler" / name).write_text("x")
    (dot_dp / "explorer").mkdir()
    (dot_dp / "explorer" / "patterns.json").write_text("{}")
    (Path(arguments.project_config_dir) / "tiny").mkdir()
    write_build(
        arguments.project_dir, BuildRecord("tiny_seq", "tiny", "seq", [], "f", str(tmp_path / "t"), 1.0, 1.0, "c.sh")
    )
    window = MainWindow(arguments)
    qtbot.addWidget(window)
    window.project_state.current_config = "tiny"
    window.refresh_stage_statuses()
    # profiling and detection are made now; the build is old, so only it is stale after the change below
    assert window.nav.stage_state(TAB_APPLY) == StageState.NOT_RUN
    assert window.nav.stage_state(TAB_PROFILING) == StageState.DONE
    window.show_tab(TAB_APPLY)
    window.apply_panel.selector.set_selected_ids(["1"])
    window.apply_panel.apply_button.click()
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_APPLY) == StageState.DONE, timeout=10000)
    assert window.nav.stage_state(TAB_BUILD) == StageState.STALE
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_PROFILING) == StageState.STALE, timeout=3000)
    assert window.nav.stage_state(TAB_PATTERN_DETECTION) == StageState.STALE
    assert window.nav.detail(TAB_BUILD) == "sources changed"
    # undone: the sources are those the stages were made from again
    idle(qtbot, window.apply_panel)
    dialog_answers.answer("ask_yes_no", True)
    window.apply_panel.undo_action.trigger()
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_APPLY) == StageState.NOT_RUN, timeout=10000)
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_BUILD) == StageState.DONE, timeout=5000)
    assert window.nav.stage_state(TAB_PROFILING) == StageState.DONE
    assert window.nav.stage_state(TAB_PATTERN_DETECTION) == StageState.DONE


def test_apply_and_undo_wait_while_another_stage_runs(qtbot: QtBot, tmp_path: Path) -> None:
    arguments = make_patch_project(tmp_path)
    window = MainWindow(arguments)
    qtbot.addWidget(window)
    panel = window.apply_panel
    panel.selector.set_selected_ids(["1"])
    idle(qtbot, panel)
    assert panel.apply_button.isEnabled()
    for other in (
        window.build_panel,
        window.profiling_panel,
        window.hotspot_panel,
        window.execute_panel,
        window.autotuning_panel,
        window.pattern_detection_panel,
    ):
        other.set_busy(True)
        assert panel.is_blocked() and not panel.apply_button.isEnabled() and not panel.undo_action.isEnabled()
        assert (
            type(other).__name__ in panel.apply_button.toolTip() or other.output_title in panel.apply_button.toolTip()
        )
        panel.apply()  # nothing happens
        assert source_of(panel) == SOURCE and not panel._work_running
        other.set_busy(False)
        assert not panel.is_blocked() and panel.apply_button.isEnabled()


def test_the_other_stages_wait_while_the_sources_are_written(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_patch_project(tmp_path))
    qtbot.addWidget(window)
    window.apply_panel.set_busy(True)
    assert window.build_panel._blocked and window.execute_panel._blocked and window.profiling_panel._blocked
    window.apply_panel.set_busy(False)
    assert not window.build_panel._blocked and not window.execute_panel._blocked


def test_apply_is_off_for_a_selection_whose_patch_is_rejected(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path, two_hunks=True)
    source = Path(panel.arguments.project_root) / "main.c"
    before = source.read_text()
    panel.selector.set_selected_ids(["1"])
    panel.update_preview()
    idle(qtbot, panel)
    assert "Cannot be applied" in panel.preview_note.text()
    assert not panel.apply_button.isEnabled() and "Cannot be applied" in panel.apply_button.toolTip()
    assert source.read_text() == before and sorted(p.name for p in source.parent.iterdir() if p.is_file()) == ["main.c"]


def test_the_stage_is_in_the_results_group(qtbot: QtBot, tmp_path: Path) -> None:
    from discopop_library.ProjectManager.qt_gui.tabs import NAV_SECTIONS

    sections = dict(NAV_SECTIONS)
    assert (TAB_APPLY, "Apply Suggestions") in sections["Results"]
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    assert window.tab(TAB_APPLY) is window.apply_panel


# ---- the window between the git check and the apply ----


def test_a_job_that_starts_while_git_is_asked_stops_the_apply(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = make_panel(qtbot, tmp_path)
    panel.selector.set_selected_ids(["1"])
    idle(qtbot, panel)

    def slow_git(_root: str, _files: object = ()) -> None:
        panel._blocked = True  # another stage starts a job meanwhile
        return None

    monkeypatch.setattr(service, "uncommitted_changes_warning", slow_git)
    panel.apply_button.click()
    idle(qtbot, panel)
    assert source_of(panel) == SOURCE and applied_suggestions(panel.arguments.dot_dp) == []
    assert panel.test_status.text() == apply_panel.NO_LONGER_VALID  # type: ignore[attr-defined]


def test_a_changed_selection_while_git_is_asked_stops_the_apply(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = make_panel(qtbot, tmp_path)
    panel.selector.set_selected_ids(["1"])
    idle(qtbot, panel)

    def slow_git(_root: str, _files: object = ()) -> None:
        panel.selector.table.set_checked_ids({"1", "2"})
        return None

    monkeypatch.setattr(service, "uncommitted_changes_warning", slow_git)
    panel.apply_button.click()
    idle(qtbot, panel)
    assert source_of(panel) == SOURCE and panel.test_status.text() == apply_panel.NO_LONGER_VALID  # type: ignore[attr-defined]


def test_a_job_that_starts_during_the_apply_anyway_question_stops_the_apply(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = make_panel(qtbot, tmp_path)
    panel.selector.set_selected_ids(["1"])
    idle(qtbot, panel)
    monkeypatch.setattr(service, "uncommitted_changes_warning", lambda *_a, **_k: "uncommitted")

    def question(_parent: object, _title: str, _message: str) -> bool:
        panel._blocked = True
        return True

    monkeypatch.setattr(dialogs, "ask_yes_no", question)
    panel.apply_button.click()
    idle(qtbot, panel)
    assert source_of(panel) == SOURCE and applied_suggestions(panel.arguments.dot_dp) == []


def test_every_stage_that_reads_the_sources_waits_while_they_are_written(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(make_patch_project(tmp_path))
    qtbot.addWidget(window)
    others = (
        window.hotspot_panel,
        window.pattern_detection_panel,
        window.blocker_resolution_panel,
        window.patch_repair_panel,
        window.autotuning_panel,
    )
    assert all(panel.isEnabled() for panel in others)
    window.apply_panel.set_busy(True)
    assert not any(panel.isEnabled() for panel in others)
    assert window.build_panel._blocked and window.profiling_panel._blocked and window.execute_panel._blocked
    window.apply_panel.set_busy(False)
    assert all(panel.isEnabled() for panel in others)


# ---- an interrupted apply, changed patches, the journal ----


def test_an_interrupted_apply_is_offered_for_restore(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    panel = make_panel(qtbot, tmp_path)
    source = Path(panel.arguments.project_root) / "main.c"
    killed_transaction(panel.arguments.dot_dp, "apply", ["1"], [str(source)])
    source.write_text("HALF PATCHED\n")
    panel.show()
    panel.refresh()
    assert panel.interrupted_banner.isVisible() and "apply" in panel.interrupted_banner.text()
    panel.selector.set_selected_ids(["2"])
    assert not panel.apply_button.isEnabled() and not panel.undo_action.isEnabled()
    dialog_answers.answer("ask_yes_no", True)
    panel.restore_button.click()
    idle(qtbot, panel)
    assert source.read_text() == SOURCE and not panel.interrupted_banner.isVisible()
    assert panel.apply_button.isEnabled()


def test_an_interrupted_apply_can_be_discarded(qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder) -> None:
    panel = make_panel(qtbot, tmp_path)
    source = Path(panel.arguments.project_root) / "main.c"
    killed_transaction(panel.arguments.dot_dp, "undo", ["1"], [str(source)])
    source.write_text("KEPT\n")
    panel.refresh()
    dialog_answers.answer("ask_yes_no", True)
    panel.discard_button.click()
    idle(qtbot, panel)
    assert source.read_text() == "KEPT\n" and not panel.interrupted_banner.isVisible()


def test_suggestions_whose_patch_changed_are_reported_and_can_be_forgotten(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    panel = make_panel(qtbot, tmp_path)
    panel.selector.set_selected_ids(["1"])
    panel.apply_button.click()
    idle(qtbot, panel)
    shutil.rmtree(Path(panel.arguments.dot_dp) / "patch_generator" / "1")
    panel.show()
    panel.refresh()
    assert panel.patches_banner.isVisible() and "no longer exists" in panel.patches_banner.text()
    assert panel.forget_action.isEnabled()
    dialog_answers.answer("ask_yes_no", True)
    panel.undo_action.trigger()  # cannot be undone: offers to forget
    idle(qtbot, panel)
    assert dialog_answers.titles("ask_yes_no") == ["Forget applied suggestions"]
    assert applied_suggestions(panel.arguments.dot_dp) == [] and "int x = 1;" in source_of(panel)
    assert not panel.patches_banner.isVisible()


def test_a_failing_journal_still_refreshes_the_stages(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = make_panel(qtbot, tmp_path)
    events = events_of(panel)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(service, "record_source_change", broken)
    panel.selector.set_selected_ids(["1"])
    panel.apply_button.click()
    idle(qtbot, panel)
    assert len(events) == 1 and "could not be recorded" in panel.test_status.text()  # type: ignore[attr-defined]
    assert applied_suggestions(panel.arguments.dot_dp) == ["1"]


# ---- recovery without losing edits, closing, errors ----


def test_the_restore_question_names_files_edited_since_the_crash(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    panel = make_panel(qtbot, tmp_path)
    source = Path(panel.arguments.project_root) / "main.c"
    killed_transaction(panel.arguments.dot_dp, "apply", ["1"], [str(source)])
    source.write_text("EDITED\n")
    panel.show()
    panel.refresh()
    assert "half-applied" in panel.interrupted_banner.text()
    dialog_answers.answer("ask_yes_no", True)
    panel.restore_button.click()
    idle(qtbot, panel)
    message = dialog_answers.calls[-1][2]
    assert str(source) in message and "apply_backup.pre_restore" in message
    assert source.read_text() == SOURCE


def test_discard_says_that_the_files_may_stay_half_applied(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    panel = make_panel(qtbot, tmp_path)
    source = Path(panel.arguments.project_root) / "main.c"
    killed_transaction(panel.arguments.dot_dp, "apply", ["1"], [str(source)])
    panel.refresh()
    dialog_answers.answer("ask_yes_no", False)
    panel.discard_button.click()
    assert "half-applied" in dialog_answers.calls[-1][2]


def test_closing_while_the_sources_are_written_asks_to_wait(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    window = MainWindow(make_patch_project(tmp_path))
    qtbot.addWidget(window)
    window.apply_panel._writing = True
    dialog_answers.answer("ask_yes_no", True)  # wait
    window.show()
    assert not window.close()
    assert window.isVisible() and dialog_answers.titles("ask_yes_no") == ["Apply Suggestions"]
    dialog_answers.answer("ask_yes_no", False)  # close anyway
    window.apply_panel._writing = False
    assert window.close()


def test_a_worker_error_shows_the_marker_and_frees_the_panels(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dialog_answers: DialogRecorder
) -> None:
    window = MainWindow(make_patch_project(tmp_path))
    qtbot.addWidget(window)
    panel = window.apply_panel
    panel.selector.set_selected_ids(["1"])
    source = Path(panel.arguments.project_root) / "main.c"

    def crashing(arguments: object, ids: object, **_kwargs: object) -> None:
        killed_transaction(panel.arguments.dot_dp, "apply", ["1"], [str(source)])
        raise RuntimeError("boom")

    monkeypatch.setattr(service, "apply_selection", crashing)
    monkeypatch.setattr(service, "uncommitted_changes_warning", lambda *_a, **_k: None)
    panel.show()
    panel.apply_button.click()
    idle(qtbot, panel)
    assert not panel.interrupted_banner.isHidden()
    assert not panel.is_writing() and window.pattern_detection_panel.isEnabled()
    assert window.hotspot_panel.isEnabled() and not window.build_panel._blocked


def test_after_a_journal_failure_the_open_operation_can_be_restored_in_the_same_process(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dialog_answers: DialogRecorder
) -> None:
    panel = make_panel(qtbot, tmp_path)
    panel.selector.set_selected_ids(["1"])

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:  # (undo() would also remove the dialog recorder)
        patched.setattr(service, "uncommitted_changes_warning", lambda *_a, **_k: None)
        patched.setattr(service, "record_source_change", broken)
        panel.show()
        panel.apply_button.click()
        idle(qtbot, panel)
    panel.refresh()
    assert not panel.interrupted_banner.isHidden() and not panel.apply_button.isEnabled()
    dialog_answers.answer("ask_yes_no", True)
    panel.restore_button.click()
    idle(qtbot, panel)
    assert source_of(panel) == SOURCE and panel.interrupted_banner.isHidden()
    assert applied_suggestions(panel.arguments.dot_dp) == []
