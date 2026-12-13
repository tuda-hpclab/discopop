# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.


"""The Setup stage; the test compilation runs ``compile.sh`` for real but records no result."""

import json
import os
import stat
from pathlib import Path
from typing import Any, Callable, Dict, List
from unittest import mock

import pytest
from PySide6.QtGui import QShowEvent
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.qt_gui.panels import setup_panel
from discopop_library.ProjectManager.qt_gui.panels.setup_panel import SetupPanel
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished
from discopop_library.ProjectManager.services.project_state import (
    AutotuningChanged,
    ConfigurationsChanged,
    HotspotsChanged,
    PatternsChanged,
    ProjectState,
    ResultsChanged,
)

SETTINGS = {"CC": "clang", "CXX": "clang++", "CFLAGS": "-O2", "CXXFLAGS": "-O2"}


class FakeTabs:
    def __init__(self) -> None:
        self.titles: Dict[str, str] = {}

    def show_tab(self, name: str) -> None:
        pass

    def current_tab(self) -> str:
        return "Setup"

    def set_tab_enabled(self, name: str, enabled: bool, tooltip: str = "") -> None:
        pass

    def set_tab_title(self, name: str, title: str) -> None:
        self.titles[name] = title


@pytest.fixture
def editor(qtbot: QtBot, tmp_path: Path) -> SetupPanel:
    arguments = make_arguments(tmp_path)
    status = StatusLine()
    qtbot.addWidget(status)
    created = SetupPanel(arguments, ProjectState(), status, FakeTabs())
    qtbot.addWidget(created)
    return created


def comp_dir(editor: SetupPanel) -> Path:
    return Path(editor.arguments.project_config_dir)


def write_files(editor: SetupPanel, script: str = "#!/bin/bash\necho compiled\n") -> None:
    (comp_dir(editor) / "compile.sh").write_text(script)
    os.chmod(comp_dir(editor) / "compile.sh", 0o755)
    (comp_dir(editor) / "seq_settings.json").write_text(json.dumps(SETTINGS))
    editor.load_files()


def type_into(editor: SetupPanel, name: str, text: str) -> None:
    ed = editor.editors[name]
    ed.selectAll()
    ed.insertPlainText(text)


def tab_titles(editor: SetupPanel) -> List[str]:
    return [editor.notebook.tabText(i) for i in range(editor.notebook.count())]


def recorded_changes(editor: SetupPanel) -> List[object]:
    events: List[object] = []
    editor.project_state.subscribe(ConfigurationsChanged, events.append)
    return events


def test_the_files_are_shown_with_placeholders_and_disabled_derived_tabs(editor: SetupPanel) -> None:
    write_files(editor)
    assert tab_titles(editor) == [
        "compile.sh",
        "compile_validate.sh",
        "compile_incremental.sh",
        "seq_settings.json",
        "dp_settings.json",
        "hd_settings.json",
        "par_settings.json",
    ]
    # settings are shown as formatted JSON
    assert editor.editors["seq_settings.json"].text() == json.dumps(SETTINGS, indent=2)
    assert editor.editors["compile_validate.sh"].isReadOnly()
    assert editor.editors["compile_validate.sh"].text().startswith("# This project has no shared compile_validate.sh")
    assert editor.shared_validation_compile_button.text() == "Add"
    for index in (4, 5, 6):
        assert not editor.notebook.isTabEnabled(index)
        assert "Use 'Derive Settings'" in editor.notebook.tabToolTip(index)
    assert editor.notebook.tabToolTip(0) == "Compilation instructions"


def test_a_missing_file_is_reported_in_its_editor(editor: SetupPanel) -> None:
    assert editor.editors["compile.sh"].text() == f"File not found: {comp_dir(editor) / 'compile.sh'}"


def test_only_compile_sh_is_shown_until_more_files_is_opened(editor: SetupPanel) -> None:
    editor.show()
    assert not editor.more_files.is_expanded() and not editor.notebook.tabBar().isVisible()
    assert editor.notebook.currentIndex() == editor.tab_index["compile.sh"]
    editor.more_files.set_expanded(True)
    assert editor.notebook.tabBar().isVisible() and editor.notebook.count() == len(editor.editors)
    editor.notebook.setCurrentIndex(editor.tab_index["seq_settings.json"])
    editor.more_files.set_expanded(False)
    assert editor.notebook.currentIndex() == editor.tab_index["compile.sh"]


def test_selecting_or_changing_another_file_opens_more_files(editor: SetupPanel) -> None:
    editor.notebook.setCurrentIndex(editor.tab_index["dp_settings.json"])
    assert editor.more_files.is_expanded()
    editor.more_files.set_expanded(False)
    editor.editors["hd_settings.json"].document().setModified(True)
    assert editor.more_files.is_expanded()


def test_the_directories_and_the_openmp_flags_are_collapsed_with_a_summary(editor: SetupPanel) -> None:
    for section in (editor.project_code, editor.openmp_section):
        assert not section.is_expanded()
    assert "everything in the project" in editor.project_code.toggle.text()
    assert "excluded" not in editor.project_code.toggle.text()
    assert editor.openmp_section.toggle.text().endswith("kept")
    editor.excluded_directories.set_excluded("build/_deps", True)
    editor.included_directories._store([str(Path(editor.arguments.project_root).parent)])
    assert editor.project_code.toggle.text().endswith("everything in the project, 1 excluded, 1 included")
    editor.openmp.checkbox.setChecked(True)
    assert "removed" in editor.openmp_section.toggle.text()


def test_more_files_stays_open_while_a_hidden_file_has_unsaved_changes(editor: SetupPanel) -> None:
    write_files(editor)
    editor.show()
    editor.more_files.set_expanded(True)
    type_into(editor, "seq_settings.json", '{"CC": "clang"}')
    assert "unsaved: seq_settings.json" in editor.more_files._summary
    assert editor.header.chip.text() == "Unsaved changes: seq_settings.json"
    editor.more_files.set_expanded(False)
    assert editor.more_files.is_expanded() and editor.notebook.tabBar().isVisible()
    editor.save()
    editor.more_files.set_expanded(False)
    assert not editor.more_files.is_expanded()


def test_project_code_opens_while_the_instrumented_data_is_stale(editor: SetupPanel) -> None:
    with mock.patch.object(setup_panel, "stale_directories_message", return_value="stale"):
        editor.showEvent(QShowEvent())
        assert editor.project_code.is_expanded()
        assert "instrumented data is stale" in editor.project_code._summary


def test_an_openmp_override_notice_opens_its_section(editor: SetupPanel) -> None:
    assert not editor.openmp_section.is_expanded()
    editor.arguments.strip_openmp = True
    editor.openmp.reload()
    assert editor.openmp_section.is_expanded() and editor.openmp_section._summary.startswith("!")


def test_the_lower_area_grows_when_a_section_opens(editor: SetupPanel) -> None:
    editor.resize(1200, 900)
    editor.show()
    before = editor.splitter.sizes()[1]
    editor.project_code.set_expanded(True)
    assert editor.splitter.sizes()[1] > before


def test_the_buttons_follow_the_tab_in_front(editor: SetupPanel) -> None:
    editor.show()
    assert editor.test_compilation_button.isVisible() and not editor.derive_button.isVisible()
    # no compile.sh and seq_settings.json yet
    assert not editor.test_compilation_button.isEnabled()
    write_files(editor)
    assert editor.test_compilation_button.isEnabled()
    editor.notebook.setCurrentIndex(3)
    assert editor.derive_button.isVisible() and not editor.test_compilation_button.isVisible()
    editor.notebook.setCurrentIndex(1)
    assert not editor.derive_button.isVisible() and not editor.test_compilation_button.isVisible()


def test_unsaved_changes_mark_the_tab_and_block_deriving(editor: SetupPanel) -> None:
    write_files(editor)
    assert editor.derive_button.isEnabled() and editor.derive_button.toolTip() == ""
    type_into(editor, "compile.sh", "$CC x.c")
    assert tab_titles(editor)[0] == "compile.sh *" and editor.has_unsaved_changes()
    assert isinstance(editor.tabs, FakeTabs) and editor.tabs.titles["Setup"] == "Setup *"
    assert editor.header.chip.text() == "Unsaved changes: compile.sh"
    assert not editor.derive_button.isEnabled()
    assert editor.derive_button.toolTip() == "Save all changes before deriving settings"


def test_saving_writes_scripts_executable_and_settings_formatted(editor: SetupPanel) -> None:
    write_files(editor)
    changed = recorded_changes(editor)
    type_into(editor, "compile.sh", "$CC x.c\n\n")
    type_into(editor, "seq_settings.json", '{"CC":"gcc"}')
    editor.save_button.click()
    assert (comp_dir(editor) / "compile.sh").read_text() == "$CC x.c"
    assert os.stat(comp_dir(editor) / "compile.sh").st_mode & stat.S_IXUSR
    assert (comp_dir(editor) / "seq_settings.json").read_text() == json.dumps({"CC": "gcc"}, indent=2)
    assert tab_titles(editor)[0] == "compile.sh" and not editor.has_unsaved_changes()
    assert editor.status.text() == "Saved compile.sh, seq_settings.json" and editor.status.color == widgets.STATUS_OK
    assert changed == [ConfigurationsChanged()]
    editor.save()
    assert editor.status.text() == "No changes to save" and len(changed) == 1


def test_the_shared_validation_build_script_is_added_and_removed(
    editor: SetupPanel, dialog_answers: DialogRecorder
) -> None:
    write_files(editor, "#!/bin/bash\n$CXX main.cpp\n")
    type_into(editor, "seq_settings.json", '{"CC": "gcc"}')
    changed = recorded_changes(editor)
    editor.shared_validation_compile_button.click()
    script = comp_dir(editor) / "compile_validate.sh"
    assert "$CXX main.cpp" in script.read_text() and editor.shared_validation_compile_button.text() == "Remove"
    assert not editor.editors["compile_validate.sh"].isReadOnly()
    assert editor.status.text() == "Added shared compile_validate.sh"
    # the unsaved edit of another tab survives
    assert editor.editors["seq_settings.json"].document().isModified()

    dialog_answers.answer("ask_yes_no", False, True)
    editor.shared_validation_compile_button.click()
    assert script.exists()
    editor.shared_validation_compile_button.click()
    assert not script.exists() and editor.shared_validation_compile_button.text() == "Add"
    assert editor.editors["compile_validate.sh"].isReadOnly()
    assert editor.status.text() == "Removed shared compile_validate.sh"
    assert changed == [ConfigurationsChanged(), ConfigurationsChanged()]


def test_the_shared_incremental_script_is_a_draft_until_it_is_saved(editor: SetupPanel) -> None:
    write_files(editor, "#!/bin/bash\ncmake -S . -B build\ncmake --build build -j\n")
    script = comp_dir(editor) / "compile_incremental.sh"
    ed = editor.editors["compile_incremental.sh"]
    # without the file: a read-only placeholder that is never saved
    assert ed.isReadOnly() and ed.text().startswith("# This project has no shared compile_incremental.sh")
    assert editor.shared_incremental_compile_button.text() == "Add"
    assert not editor.has_unsaved_changes()
    editor.save()
    assert not script.exists()

    changed = recorded_changes(editor)
    editor.shared_incremental_compile_button.click()
    # a proposal derived from compile.sh, unsaved
    assert not script.exists() and ed.document().isModified() and not ed.isReadOnly()
    assert "cmake --build build" in ed.text() and "cmake -S . -B build" not in ed.text()
    assert editor.shared_incremental_compile_button.text() == "Discard Draft"
    assert editor.notebook.currentIndex() == editor.tab_index["compile_incremental.sh"]
    assert editor.status.text() == "Check the proposed compile_incremental.sh and save it"
    assert editor.has_unsaved_changes() and changed == []
    # a reload keeps the draft
    editor.reload_unmodified()
    assert "cmake --build build" in ed.text() and ed.document().isModified()

    editor.save()
    assert script.exists() and os.stat(script).st_mode & stat.S_IXUSR
    assert "cmake --build build" in script.read_text()
    assert editor.shared_incremental_compile_button.text() == "Remove"
    assert changed == [ConfigurationsChanged()]


def test_the_proposal_uses_the_unsaved_compile_script_and_reports_a_missing_build_line(editor: SetupPanel) -> None:
    write_files(editor, "#!/bin/bash\necho nothing to see\n")
    editor.shared_incremental_compile_button.click()
    assert editor.status.text().startswith("No build line found in compile.sh")
    editor.shared_incremental_compile_button.click()  # discard
    type_into(editor, "compile.sh", "#!/bin/bash\nmake -j\n")
    editor.shared_incremental_compile_button.click()
    assert "make -j" in editor.editors["compile_incremental.sh"].text()
    assert editor.status.text() == "Check the proposed compile_incremental.sh and save it"


def test_discarding_the_draft_restores_the_placeholder(editor: SetupPanel) -> None:
    write_files(editor, "#!/bin/bash\nmake -j\n")
    ed = editor.editors["compile_incremental.sh"]
    placeholder = ed.text()
    editor.shared_incremental_compile_button.click()
    editor.shared_incremental_compile_button.click()
    assert ed.text() == placeholder and ed.isReadOnly() and not ed.document().isModified()
    assert editor.shared_incremental_compile_button.text() == "Add"
    assert not (comp_dir(editor) / "compile_incremental.sh").exists()
    assert not editor.has_unsaved_changes()


def test_the_shared_incremental_script_is_removed_after_confirmation(
    editor: SetupPanel, dialog_answers: DialogRecorder
) -> None:
    write_files(editor, "#!/bin/bash\nmake -j\n")
    script = comp_dir(editor) / "compile_incremental.sh"
    editor.shared_incremental_compile_button.click()
    editor.save()
    changed = recorded_changes(editor)
    dialog_answers.answer("ask_yes_no", False, True)
    editor.shared_incremental_compile_button.click()
    assert script.exists() and changed == []
    editor.shared_incremental_compile_button.click()
    assert not script.exists() and editor.shared_incremental_compile_button.text() == "Add"
    assert editor.editors["compile_incremental.sh"].isReadOnly()
    assert editor.status.text() == "Removed shared compile_incremental.sh"
    assert changed == [ConfigurationsChanged()]


def test_a_configuration_with_the_shared_compile_script_resolves_to_the_saved_incremental_script(
    editor: SetupPanel,
) -> None:
    from discopop_library.ProjectManager.configurations.compile_script import resolve_incremental_compile_script_path

    write_files(editor, "#!/bin/bash\nmake -j\n")
    config_dir = str(comp_dir(editor))
    (comp_dir(editor) / "tiny").mkdir()
    assert resolve_incremental_compile_script_path(config_dir, "tiny") is None
    editor.shared_incremental_compile_button.click()
    assert resolve_incremental_compile_script_path(config_dir, "tiny") is None  # a draft is no script
    editor.save()
    assert resolve_incremental_compile_script_path(config_dir, "tiny") == str(
        comp_dir(editor) / "compile_incremental.sh"
    )


def test_derive_creates_the_derived_settings_and_enables_their_tabs(editor: SetupPanel) -> None:
    write_files(editor)
    changed = recorded_changes(editor)
    editor.derive_button.click()
    for name in ("dp_settings.json", "hd_settings.json", "par_settings.json"):
        assert (comp_dir(editor) / name).exists()
        assert editor.notebook.isTabEnabled(editor.tab_index[name])
        assert json.loads(editor.editors[name].text())
    assert json.loads(editor.editors["dp_settings.json"].text())["CC"] == "discopop_cc"
    assert editor.status.text() == "Derived settings created successfully"
    assert changed == [ConfigurationsChanged()]


def test_a_failing_derive_is_reported(editor: SetupPanel) -> None:
    editor.derive_settings()
    assert editor.status.text().startswith("Error deriving settings:") and editor.status.color == widgets.STATUS_FAIL


def test_the_test_compilation_records_no_result(qtbot: QtBot, editor: SetupPanel) -> None:
    write_files(editor)
    editor.test_compilation_button.click()
    assert editor.test_compilation_button.text() == "⟳ Testing..." and not editor.test_compilation_button.isEnabled()
    assert editor.status.text() == "Running compilation test..." and editor.status.color == widgets.STATUS_BUSY
    qtbot.waitUntil(lambda: editor.test_compilation_button.text() == "Test Compilation", timeout=10000)
    assert "Compilation successful" in editor.status.text() and editor.status.color == widgets.STATUS_OK
    assert editor.test_compilation_button.isEnabled()
    assert "Success" in editor.console.text() and "compiled" in editor.console.text()
    assert editor.header.chip.text().startswith("Compiles (")
    results_path = Path(editor.arguments.project_dir, "execution_results.json")
    if results_path.exists():
        assert json.loads(results_path.read_text()) == {}


def test_a_failing_test_compilation_shows_the_output(qtbot: QtBot, editor: SetupPanel) -> None:
    write_files(editor, "#!/bin/bash\necho broken >&2\nexit 3\n")
    editor.test_compilation_button.click()
    qtbot.waitUntil(lambda: editor.test_compilation_button.text() == "Test Compilation", timeout=10000)
    assert (
        editor.status.text().startswith("✗ Compilation failed (exit code: 3")
        and editor.status.color == widgets.STATUS_FAIL
    )
    assert "Failed with exit code 3" in editor.console.text() and "broken" in editor.console.text()
    assert editor.header.chip.text() == "Compilation failed (exit code 3)"


def test_the_test_compilation_saves_unsaved_scripts_first(qtbot: QtBot, editor: SetupPanel) -> None:
    write_files(editor)
    type_into(editor, "compile.sh", "#!/bin/bash\necho edited\n")
    editor.test_compilation_button.click()
    qtbot.waitUntil(lambda: editor.test_compilation_button.text() == "Test Compilation", timeout=10000)
    assert "edited" in (comp_dir(editor) / "compile.sh").read_text() and not editor.has_unsaved_changes()
    assert "edited" in editor.console.text()


def run_inline(result: Any, error: Any = None) -> Callable[..., None]:
    def start(_parent: Any, work: Callable[[Any], Any], handler: Callable[[WorkEvent], None]) -> None:
        handler(WorkFinished(result=result, error=error))

    return start


def test_a_test_compilation_that_cannot_run_is_reported(editor: SetupPanel) -> None:
    write_files(editor)
    with mock.patch.object(setup_panel, "start_work", run_inline(None)):
        editor.test_compilation()
    assert editor.status.text() == "✗ Compilation test failed: settings not found"
    with mock.patch.object(setup_panel, "start_work", run_inline(None, RuntimeError("boom"))):
        editor.test_compilation()
    assert editor.status.text() == "✗ Compilation test failed: boom"
    assert editor.test_compilation_button.text() == "Test Compilation" and editor.test_compilation_button.isEnabled()
    assert editor.console.text() == "Compilation test failed: boom\n"
    assert editor.header.chip.text() == "Test compilation failed"


def test_a_test_compilation_without_the_files_is_refused(editor: SetupPanel, dialog_answers: DialogRecorder) -> None:
    (comp_dir(editor) / "seq_settings.json").unlink(missing_ok=True)
    with mock.patch.object(setup_panel, "start_work") as start:
        editor.test_compilation()
    start.assert_not_called()
    assert dialog_answers.titles("show_error") == ["Missing File"]
    assert dialog_answers.messages("show_error") == ["compile.sh not found"]


def test_files_without_unsaved_changes_are_reloaded(qtbot: QtBot, editor: SetupPanel) -> None:
    write_files(editor)
    type_into(editor, "compile.sh", "unsaved")
    # the wizard writes the files and publishes the change
    (comp_dir(editor) / "compile.sh").write_text("#!/bin/bash\necho wizard\n")
    (comp_dir(editor) / "seq_settings.json").write_text('{"CC": "x"}')
    editor.project_state.publish(ConfigurationsChanged())
    assert editor.editors["compile.sh"].text() == "unsaved" and editor.has_unsaved_changes()
    assert '"x"' in editor.editors["seq_settings.json"].text()
    # an unchanged file keeps its cursor
    settings = editor.editors["seq_settings.json"]
    cursor = settings.textCursor()
    cursor.setPosition(3)
    settings.setTextCursor(cursor)
    editor.reload_unmodified()
    assert settings.textCursor().position() == 3


def test_showing_the_stage_reads_changed_files(qtbot: QtBot, editor: SetupPanel) -> None:
    write_files(editor)
    (comp_dir(editor) / "compile.sh").write_text("#!/bin/bash\necho outside\n")
    editor.show()
    assert "outside" in editor.editors["compile.sh"].text()


def test_a_test_compilation_opens_the_output_pane(qtbot: QtBot, editor: SetupPanel) -> None:
    write_files(editor)
    with qtbot.waitSignal(editor.output_requested, timeout=1000):
        with mock.patch.object(setup_panel, "start_work"):
            editor.test_compilation()
    assert editor.output_console() is editor.console


def reset_fixture(editor: SetupPanel) -> List[Any]:
    """A .discopop with profiling data, execution results and a report; the events the panel publishes."""
    dot_dp = Path(editor.arguments.dot_dp)
    (dot_dp / "profiler").mkdir(parents=True, exist_ok=True)
    (dot_dp / "profiler" / "dynamic_dependencies.txt").write_text("x")
    (dot_dp / "project" / "execution_results.json").write_text("{}")
    (dot_dp / "project" / "reports").mkdir(exist_ok=True)
    events: List[Any] = []
    for event_type in (ResultsChanged, PatternsChanged, HotspotsChanged, AutotuningChanged):
        editor.project_state.subscribe(event_type, events.append)
    return events


def test_the_resets_are_in_the_overflow_menu_of_the_header(editor: SetupPanel) -> None:
    assert editor.overflow.text() == "⋯" and editor.overflow.parent() is not None
    assert [action.text() for action in editor.overflow.menu().actions()] == [
        "Reset Execution Results…",
        "Reset Project…",
    ]
    assert editor.reset_results_action.isEnabled() and editor.reset_project_action.isEnabled()
    assert not hasattr(editor, "danger_zone")


def test_the_reset_questions_say_what_is_deleted(editor: SetupPanel, dialog_answers: DialogRecorder) -> None:
    dialog_answers.answer("ask_yes_no", False, False)
    editor.reset_results_action.trigger()
    editor.reset_project_action.trigger()
    questions = dialog_answers.messages("ask_yes_no")
    assert any("measured runs of all configurations and the reports" in question for question in questions)
    assert any("except the configurations, compile.sh and the settings" in question for question in questions)


def test_reset_execution_results_asks_first(editor: SetupPanel, dialog_answers: DialogRecorder) -> None:
    events = reset_fixture(editor)
    dot_dp = Path(editor.arguments.dot_dp)
    dialog_answers.answer("ask_yes_no", False, True)
    editor.reset_results_action.trigger()
    assert (dot_dp / "project" / "execution_results.json").exists() and events == []
    editor.reset_results_action.trigger()
    assert not (dot_dp / "project" / "execution_results.json").exists()
    assert not (dot_dp / "project" / "reports").exists()
    assert (dot_dp / "profiler" / "dynamic_dependencies.txt").exists()
    assert events == [ResultsChanged()]
    assert editor.status.text() == "Execution results reset successfully"


def test_reset_project_keeps_the_configurations(editor: SetupPanel, dialog_answers: DialogRecorder) -> None:
    write_files(editor)
    events = reset_fixture(editor)
    dot_dp = Path(editor.arguments.dot_dp)
    dialog_answers.answer("ask_yes_no", True)
    editor.reset_project_action.trigger()
    assert not (dot_dp / "profiler").exists() and not (dot_dp / "project" / "execution_results.json").exists()
    assert (comp_dir(editor) / "compile.sh").exists()
    assert events == [ResultsChanged(), PatternsChanged(), HotspotsChanged(), AutotuningChanged()]
    assert editor.status.text() == "Project reset successfully"


def test_no_reset_while_a_run_is_in_progress(editor: SetupPanel) -> None:
    editor.set_blocked(True)
    assert not editor.reset_results_action.isEnabled() and not editor.reset_project_action.isEnabled()
    assert editor.reset_project_action.toolTip() == "Not while a run is in progress."
    editor.set_blocked(False)
    assert (
        editor.reset_results_action.isEnabled()
        and editor.reset_project_action.toolTip() != "Not while a run is in progress."
    )


def test_excluded_directories_card(editor: SetupPanel, qtbot: QtBot) -> None:
    project_root = Path(editor.arguments.project_root)
    (project_root / "build" / "_deps").mkdir(parents=True)
    editor.excluded_directories.reload()
    events: List[object] = []
    editor.project_state.subscribe(ConfigurationsChanged, events.append)
    editor.excluded_directories.set_excluded("build/_deps", True)
    stored = json.loads((Path(editor.arguments.project_dir) / "excluded_directories.json").read_text())
    assert stored == {"excluded_directories": ["build/_deps"]}
    assert "build/_deps" in editor.status.text()
    assert len(events) == 1  # the builds of every configuration change


def test_excluded_directories_read_again_when_shown(editor: SetupPanel, qtbot: QtBot) -> None:
    project_root = Path(editor.arguments.project_root)
    (project_root / "dp_build").mkdir()
    editor.show()
    qtbot.waitExposed(editor)
    assert editor.excluded_directories.item_of("dp_build") is not None
