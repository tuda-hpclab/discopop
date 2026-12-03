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
from discopop_library.ProjectManager.qt_gui.panels import apply_panel
from discopop_library.ProjectManager.qt_gui.panels.apply_panel import ApplyPanel
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.tabs import TAB_APPLY, TAB_BUILD, TAB_PATTERN_DETECTION, TAB_PROFILING
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services.apply_suggestions import applied_suggestions
from discopop_library.ProjectManager.services.project_state import ProjectState, SourcesChanged
from discopop_library.ProjectManager.services.test_apply_suggestions import SECOND, SOURCE, make_patch_project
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


def make_panel(qtbot: QtBot, tmp_path: Path, *, with_outside: bool = False, patches: bool = True) -> ApplyPanel:
    if patches:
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


def test_apply_and_undo_change_the_sources_and_publish_the_change(qtbot: QtBot, tmp_path: Path) -> None:
    panel = make_panel(qtbot, tmp_path)
    events = events_of(panel)
    panel.selector.set_selected_ids(["1"])
    panel.apply_button.click()
    assert "int x = 1;" in source_of(panel) and applied_suggestions(panel.arguments.dot_dp) == ["1"]
    assert len(events) == 1
    assert panel.header.chip.text() == "1 applied: 1" and panel.undo_action.isEnabled()
    assert panel.test_status.text() == "Applied suggestion(s) 1."  # type: ignore[attr-defined]

    panel.undo_action.trigger()
    assert source_of(panel) == SOURCE and applied_suggestions(panel.arguments.dot_dp) == []
    assert len(events) == 2
    assert panel.header.chip.text() == apply_panel.NOTHING_APPLIED and not panel.undo_action.isEnabled()


def test_a_failed_application_is_reported(qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder) -> None:
    panel = make_panel(qtbot, tmp_path)
    events = events_of(panel)
    (Path(panel.arguments.project_root) / "main.c").write_text("int main() { return 42; }\n")
    panel.selector.set_selected_ids(["1"])
    panel.apply_button.click()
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
    assert not panel.git_banner.isVisible()  # not a repository
    _git(root, "init", "-q")
    _git(root, "add", "main.c")
    _git(root, "commit", "-q", "-m", "init")
    panel.refresh()
    assert not panel.git_banner.isVisible()
    (root / "main.c").write_text(SOURCE + "\n")
    panel.refresh()
    assert panel.git_banner.isVisible() and "uncommitted" in panel.git_banner.text()


def test_the_stages_made_from_the_old_sources_turn_stale(qtbot: QtBot, tmp_path: Path) -> None:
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
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_APPLY) == StageState.DONE, timeout=3000)
    assert window.nav.stage_state(TAB_BUILD) == StageState.STALE
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_PROFILING) == StageState.STALE, timeout=3000)
    assert window.nav.stage_state(TAB_PATTERN_DETECTION) == StageState.STALE
    assert window.nav.detail(TAB_BUILD) == "sources changed"
    window.apply_panel.undo_action.trigger()
    qtbot.waitUntil(lambda: window.nav.stage_state(TAB_APPLY) == StageState.NOT_RUN, timeout=3000)


def test_the_stage_is_in_the_results_group(qtbot: QtBot, tmp_path: Path) -> None:
    from discopop_library.ProjectManager.qt_gui.tabs import NAV_SECTIONS

    sections = dict(NAV_SECTIONS)
    assert (TAB_APPLY, "Apply Suggestions") in sections["Results"]
    window = MainWindow(make_arguments(tmp_path))
    qtbot.addWidget(window)
    assert window.tab(TAB_APPLY) is window.apply_panel
