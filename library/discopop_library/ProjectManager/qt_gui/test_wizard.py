# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
from pathlib import Path
from typing import Callable, Iterator, List

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.configurations.compile_script import resolve_incremental_compile_script_path
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.qt_gui.wizard import ConfigurationWizard, PlaceholderScriptEditor, _Step
from discopop_library.ProjectManager.services.configurations import has_real_configuration
from discopop_library.ProjectManager.services.excluded_directories import load_excluded_directories
from discopop_library.ProjectManager.services.included_directories import load_included_directories


@pytest.fixture
def make_wizard() -> Iterator[Callable[[ProjectManagerArguments], ConfigurationWizard]]:
    """Shows wizards; they are not registered with qtbot, which would close a shown wizard before the test ends (that
    asks whether to cancel). The autouse fixture of conftest.py deletes them afterwards."""
    created: List[ConfigurationWizard] = []

    def make(arguments: ProjectManagerArguments) -> ConfigurationWizard:
        wizard = ConfigurationWizard(arguments)
        wizard.show()
        created.append(wizard)
        return wizard

    yield make
    for wizard in created:
        wizard.done(0)


@pytest.fixture
def wizard(
    make_wizard: Callable[[ProjectManagerArguments], ConfigurationWizard], tmp_path: Path
) -> ConfigurationWizard:
    return make_wizard(make_arguments(tmp_path / "project"))


def go_to(wizard: ConfigurationWizard, page: _Step) -> None:
    target = wizard.page_id(page)
    for _ in range(target):
        if wizard.currentId() >= target:
            break
        wizard.next()
    assert wizard.currentId() == target


def enter_compile_sh(wizard: ConfigurationWizard, text: str) -> None:
    wizard.compile_sh_text.setPlainText(text)


def to_test_page(wizard: ConfigurationWizard, text: str = "#!/bin/bash\n$CXX a.cpp\n") -> None:
    enter_compile_sh(wizard, text)
    wizard.next()
    assert wizard.currentPage() is wizard.test_page


def test_there_are_four_pages_titled_by_their_position(wizard: ConfigurationWizard) -> None:
    assert [step.name for step in wizard.steps] == ["Build", "Test Compilation", "Run", "Done"]
    assert wizard.pageIds() == [0, 1, 2, 3]
    assert wizard.currentPage() is wizard.build_page
    assert wizard.windowTitle() == "Configuration Assistant - Step 1 of 4: Build"
    assert wizard.button(wizard.WizardButton.BackButton).text() == "< Back"
    assert wizard.button(wizard.WizardButton.NextButton).text() == "Next >"
    to_test_page(wizard)
    assert wizard.windowTitle() == "Configuration Assistant - Step 2 of 4: Test Compilation"
    wizard.back()
    assert wizard.currentPage() is wizard.build_page
    go_to(wizard, wizard.done_page)
    assert wizard.button(wizard.WizardButton.FinishButton).text() == "Finish"


def test_the_optional_parts_are_collapsed(wizard: ConfigurationWizard) -> None:
    assert not wizard.incremental_section.toggle.isChecked()
    assert not wizard.directories_section.toggle.isChecked()
    assert not wizard.validation_section.toggle.isChecked()
    assert not wizard.derived_section.toggle.isChecked()


def test_the_compile_script_starts_with_a_placeholder_that_goes_at_the_first_key(
    qtbot: QtBot, wizard: ConfigurationWizard
) -> None:
    editor = wizard.compile_sh_text
    assert isinstance(editor, PlaceholderScriptEditor)
    assert editor.text() == "#!/bin/bash\n$CXX your_code.cpp -o a.out"
    qtbot.keyClick(editor, Qt.Key.Key_X)
    assert not editor.has_placeholder
    assert editor.text() == "#!/bin/bash\nx"


def test_leaving_the_compile_script_without_compiler_variables_asks(
    wizard: ConfigurationWizard, dialog_answers: DialogRecorder
) -> None:
    wizard.compile_sh_text.setPlainText("#!/bin/bash\ngcc a.c\n")
    dialog_answers.answer("ask_yes_no", False, True)
    wizard.next()
    assert wizard.currentPage() is wizard.build_page
    assert dialog_answers.titles("ask_yes_no") == ["Missing Compiler Variables"]
    wizard.next()
    assert wizard.currentPage() is wizard.test_page
    compile_sh = Path(wizard.arguments.project_config_dir, "compile.sh")
    assert compile_sh.read_text() == "#!/bin/bash\ngcc a.c\n" and os.access(compile_sh, os.X_OK)


def test_an_edited_compile_script_of_an_earlier_run_is_offered_again(
    make_wizard: Callable[[ProjectManagerArguments], ConfigurationWizard], tmp_path: Path
) -> None:
    arguments = make_arguments(tmp_path / "project")
    Path(arguments.project_config_dir, "compile.sh").write_text("#!/bin/bash\n$CC mine.c\n")
    Path(arguments.project_config_dir, "seq_settings.json").write_text(json.dumps({"CC": "gcc", "CXXFLAGS": "-O2"}))
    created = make_wizard(arguments)
    assert not isinstance(created.compile_sh_text, PlaceholderScriptEditor)
    assert created.compile_sh_text.text() == "#!/bin/bash\n$CC mine.c\n"
    assert [e.text() for e in (created.cc_entry, created.cxx_entry, created.cflags_entry, created.cxxflags_entry)] == [
        "gcc",
        "clang++",
        "",
        "-O2",
    ]


def test_the_write_access_warning_shows_only_without_write_access(
    make_wizard: Callable[[ProjectManagerArguments], ConfigurationWizard],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert make_wizard(make_arguments(tmp_path / "a" / "project")).write_access_label.isHidden()
    monkeypatch.setattr(os, "access", lambda *_args: False)
    created = make_wizard(make_arguments(tmp_path / "b" / "project"))
    assert not created.write_access_label.isHidden()


def test_the_compilation_settings_are_written_and_the_derived_settings_saved_on_leaving_the_test(
    wizard: ConfigurationWizard,
) -> None:
    wizard.cc_entry.setText("gcc")
    wizard.cxx_entry.setText("g++")
    wizard.cflags_entry.setText("-O1")
    to_test_page(wizard, "#!/bin/bash\n$CXX a.cpp\n")
    config_dir = Path(wizard.arguments.project_config_dir)
    settings = json.loads((config_dir / "seq_settings.json").read_text())
    assert settings == {"CC": "gcc", "CXX": "g++", "CFLAGS": "-O1", "CXXFLAGS": ""}
    assert json.loads(wizard.dp_settings_text.text())["CXX"] == "discopop_cxx"
    assert json.loads(wizard.par_settings_text.text())["CXX"] == "g++"
    assert [wizard.notebook.tabText(i) for i in range(3)] == [
        "dp_settings.json",
        "hd_settings.json",
        "par_settings.json",
    ]
    assert not (config_dir / "dp_settings.json").exists()
    wizard.next()
    assert wizard.currentPage() is wizard.run_page
    for name in ("dp_settings.json", "hd_settings.json", "par_settings.json"):
        assert (config_dir / name).exists()
    assert json.loads((config_dir / "par_settings.json").read_text())["CXX"] == "g++"


def test_invalid_derived_settings_keep_the_wizard_on_the_page(
    wizard: ConfigurationWizard, dialog_answers: DialogRecorder
) -> None:
    to_test_page(wizard)
    wizard.hd_settings_text.setPlainText("{not json")
    wizard.next()
    assert wizard.currentPage() is wizard.test_page
    assert dialog_answers.titles("show_error") == ["Invalid JSON"]
    assert wizard.derived_section.toggle.isChecked()
    assert not Path(wizard.arguments.project_config_dir, "dp_settings.json").exists()
    wizard.hd_settings_text.setPlainText("{}")
    wizard.next()
    assert wizard.currentPage() is wizard.run_page
    assert json.loads(Path(wizard.arguments.project_config_dir, "hd_settings.json").read_text()) == {}


def test_test_compilation_runs_the_compile_script_and_shows_the_outcome(
    qtbot: QtBot, wizard: ConfigurationWizard
) -> None:
    to_test_page(wizard, "#!/bin/bash\necho compiling $CXX\n")
    next_button = wizard.button(wizard.WizardButton.NextButton)
    wizard.run_test_button.click()
    assert wizard.test_status_label.text() == "Running..."
    assert not wizard.run_test_button.isEnabled() and not next_button.isEnabled()
    qtbot.waitUntil(lambda: wizard.test_status_label.text() != "Running...", timeout=20000)
    assert wizard.test_status_label.text() == "✓ Success"
    assert "Compilation succeeded" in wizard.test_output.text() and "compiling" in wizard.test_output.text()
    assert wizard.run_test_button.isEnabled() and next_button.isEnabled()
    # a test compilation is no run of a configuration
    assert not Path(wizard.arguments.project_dir, "execution_results.json").exists() or not json.loads(
        Path(wizard.arguments.project_dir, "execution_results.json").read_text()
    )


def test_a_failing_test_compilation_shows_the_exit_code(qtbot: QtBot, wizard: ConfigurationWizard) -> None:
    to_test_page(wizard, "#!/bin/bash\n# $CXX\necho broken >&2\nexit 3\n")
    wizard.run_test_button.click()
    qtbot.waitUntil(lambda: wizard.test_status_label.text() != "Running...", timeout=20000)
    assert wizard.test_status_label.text() == "✗ Failed (exit code: 3)"
    assert "stderr:\nbroken" in wizard.test_output.text()


def test_the_configuration_needs_a_name(wizard: ConfigurationWizard, dialog_answers: DialogRecorder) -> None:
    go_to(wizard, wizard.run_page)
    wizard.config_name_entry.setText("  ")
    wizard.next()
    assert wizard.currentPage() is wizard.run_page
    assert dialog_answers.titles("show_error") == ["Invalid Configuration Name"]


def test_finishing_writes_the_configuration(qtbot: QtBot, wizard: ConfigurationWizard) -> None:
    enter_compile_sh(wizard, "#!/bin/bash\n$CXX a.cpp\n")
    go_to(wizard, wizard.run_page)
    wizard.config_name_entry.setText(" mine ")
    qtbot.keyClick(wizard.execute_sh_text, Qt.Key.Key_A)
    wizard.execute_sh_text.setPlainText("#!/bin/bash\n./a.out 5\n")
    wizard.validate_sh_text.setPlainText("#!/bin/bash\ndiff a b\n")
    wizard.next()
    assert wizard.currentPage() is wizard.done_page
    assert "mine" in wizard.summary_label.text() and "validate.sh" in wizard.summary_label.text()
    with qtbot.waitSignal(wizard.finished):
        wizard.button(wizard.WizardButton.FinishButton).click()
    assert wizard.result_name == "mine"
    config_dir = Path(wizard.arguments.project_config_dir)
    config = config_dir / "mine"
    assert (config / "execute.sh").read_text() == "#!/bin/bash\n./a.out 5\n"
    assert (config / "validate.sh").read_text() == "#!/bin/bash\ndiff a b\n"
    assert has_real_configuration(wizard.arguments.project_config_dir)
    # a complete configuration: the shared files and the derived settings are there without a review page
    for name in ("compile.sh", "seq_settings.json", "dp_settings.json", "hd_settings.json", "par_settings.json"):
        assert (config_dir / name).exists(), name


def test_finishing_without_a_changed_execute_script_keeps_the_placeholder_line(
    qtbot: QtBot, wizard: ConfigurationWizard
) -> None:
    go_to(wizard, wizard.done_page)
    with qtbot.waitSignal(wizard.finished):
        wizard.accept()
    assert wizard.result_name == "default"
    execute_sh = Path(wizard.arguments.project_config_dir, "default", "execute.sh").read_text()
    assert execute_sh == "#!/bin/bash\n./a.out <args>\n"
    # no validate.sh without a meaningful script
    assert not Path(wizard.arguments.project_config_dir, "default", "validate.sh").exists()


def test_a_failure_while_writing_is_reported_and_keeps_the_wizard_open(
    wizard: ConfigurationWizard, dialog_answers: DialogRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from discopop_library.ProjectManager.qt_gui import wizard as wizard_module

    def broken(*_args: object) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(wizard_module, "write_wizard_configuration", broken)
    go_to(wizard, wizard.done_page)
    wizard.accept()
    assert wizard.result_name is None and wizard.isVisible()
    assert dialog_answers.messages("show_error") == ["Failed to create configuration: disk full"]


def test_cancel_asks_for_confirmation(
    qtbot: QtBot, wizard: ConfigurationWizard, dialog_answers: DialogRecorder
) -> None:
    dialog_answers.answer("ask_yes_no", False, True)
    wizard.reject()
    assert wizard.isVisible() and wizard.result_name is None
    with qtbot.waitSignal(wizard.finished):
        wizard.reject()
    assert wizard.result_name is None and not wizard.isVisible()


def test_the_project_directories_save_at_once(
    wizard: ConfigurationWizard, dialog_answers: DialogRecorder, tmp_path: Path
) -> None:
    Path(wizard.arguments.project_root, "third_party").mkdir()
    wizard.excluded_directories.reload()
    item = wizard.excluded_directories.topLevelItem(0)
    assert item is not None and item.text(0) == "third_party"
    item.setCheckState(0, Qt.CheckState.Checked)
    assert load_excluded_directories(wizard.arguments.project_dir) == ["third_party"]
    shared = tmp_path / "shared"
    shared.mkdir()
    dialog_answers.answer("ask_directory", str(shared))
    wizard.included_directories.add_button.click()
    assert load_included_directories(wizard.arguments.project_dir) == [str(shared)]


CMAKE_COMPILE = "#!/bin/bash\n# $CXX\ncmake -S . -B build && cmake --build build -j\n"


def shared_incremental(wizard: ConfigurationWizard) -> Path:
    return Path(wizard.arguments.project_config_dir, "compile_incremental.sh")


def test_the_incremental_script_is_off_by_default_and_not_written(wizard: ConfigurationWizard) -> None:
    assert not wizard.incremental_check.isChecked() and not wizard.incremental_sh_text.isEnabled()
    to_test_page(wizard, CMAKE_COMPILE)
    assert not shared_incremental(wizard).exists()


def test_checking_proposes_the_rebuild_from_the_compile_script(wizard: ConfigurationWizard) -> None:
    enter_compile_sh(wizard, CMAKE_COMPILE)
    wizard.incremental_check.setChecked(True)
    assert wizard.incremental_sh_text.isEnabled()
    text = wizard.incremental_sh_text.text()
    assert "cmake --build build -j" in text and "-S" not in text
    assert wizard.incremental_status.text() == "Proposed from compile.sh — check it"


def test_without_a_build_line_the_template_is_shown(wizard: ConfigurationWizard) -> None:
    enter_compile_sh(wizard, "#!/bin/bash\n# $CXX\necho nothing\n")
    wizard.incremental_check.setChecked(True)
    assert wizard.incremental_status.text() == "No build line found in compile.sh — write the rebuild command"
    assert wizard.incremental_sh_text.text().strip()


def test_an_edited_incremental_script_is_kept_when_the_compile_script_changes(wizard: ConfigurationWizard) -> None:
    enter_compile_sh(wizard, CMAKE_COMPILE)
    wizard.incremental_check.setChecked(True)
    wizard.incremental_sh_text.setPlainText("#!/bin/bash\nmake -C build\n")
    enter_compile_sh(wizard, "#!/bin/bash\n# $CXX\nmake -j\n")
    assert wizard.incremental_sh_text.text() == "#!/bin/bash\nmake -C build\n"


def test_an_unedited_proposal_follows_the_compile_script(wizard: ConfigurationWizard) -> None:
    enter_compile_sh(wizard, CMAKE_COMPILE)
    wizard.incremental_check.setChecked(True)
    enter_compile_sh(wizard, "#!/bin/bash\n# $CXX\nmake -C other -j\n")
    assert "make -C other -j" in wizard.incremental_sh_text.text()


def test_next_writes_the_executable_shared_incremental_script(wizard: ConfigurationWizard) -> None:
    enter_compile_sh(wizard, CMAKE_COMPILE)
    wizard.incremental_check.setChecked(True)
    wizard.next()
    assert wizard.currentPage() is wizard.test_page
    path = shared_incremental(wizard)
    assert "cmake --build build -j" in path.read_text() and os.access(path, os.X_OK)
    assert resolve_incremental_compile_script_path(wizard.arguments.project_config_dir, "default") == str(path)


def test_an_empty_incremental_script_is_refused(wizard: ConfigurationWizard, dialog_answers: DialogRecorder) -> None:
    enter_compile_sh(wizard, CMAKE_COMPILE)
    wizard.incremental_check.setChecked(True)
    wizard.incremental_sh_text.setPlainText("  \n")
    wizard.next()
    assert wizard.currentPage() is wizard.build_page
    assert dialog_answers.titles("show_error") == ["Empty Incremental Build Script"]
    assert wizard.incremental_section.toggle.isChecked()
    assert not shared_incremental(wizard).exists()


def make_existing(
    make_wizard: Callable[[ProjectManagerArguments], ConfigurationWizard], tmp_path: Path
) -> ConfigurationWizard:
    arguments = make_arguments(tmp_path / "project")
    Path(arguments.project_config_dir, "compile_incremental.sh").write_text("#!/bin/bash\nmake\n")
    return make_wizard(arguments)


def test_an_existing_incremental_script_starts_checked_expanded_and_is_not_overwritten(
    make_wizard: Callable[[ProjectManagerArguments], ConfigurationWizard], tmp_path: Path
) -> None:
    created = make_existing(make_wizard, tmp_path)
    enter_compile_sh(created, CMAKE_COMPILE)
    assert created.incremental_check.isChecked() and created.incremental_sh_text.isEnabled()
    assert created.incremental_section.toggle.isChecked()
    assert created.incremental_sh_text.text() == "#!/bin/bash\nmake\n"


def test_unchecking_an_existing_incremental_script_asks_before_removing_it(
    make_wizard: Callable[[ProjectManagerArguments], ConfigurationWizard],
    tmp_path: Path,
    dialog_answers: DialogRecorder,
) -> None:
    created = make_existing(make_wizard, tmp_path)
    enter_compile_sh(created, CMAKE_COMPILE)
    created.incremental_check.setChecked(False)
    dialog_answers.answer("ask_yes_no", False, True)
    created.next()
    assert created.currentPage() is created.test_page and shared_incremental(created).exists()
    created.back()
    created.incremental_check.setChecked(True)
    created.incremental_check.setChecked(False)  # a new decision: asked again
    created.next()
    assert created.currentPage() is created.test_page and not shared_incremental(created).exists()
    assert dialog_answers.titles("ask_yes_no") == ["Remove compile_incremental.sh"] * 2


def test_going_back_and_changing_a_compiler_updates_the_derived_settings_and_seq_settings(
    wizard: ConfigurationWizard,
) -> None:
    to_test_page(wizard)
    assert json.loads(wizard.par_settings_text.text())["CC"] == "clang"
    wizard.back()
    wizard.cc_entry.setText("gcc")
    wizard.next()
    assert json.loads(wizard.par_settings_text.text())["CC"] == "gcc"
    seq = json.loads(Path(wizard.arguments.project_config_dir, "seq_settings.json").read_text())
    assert seq["CC"] == "gcc"


def test_manual_edits_of_the_derived_settings_survive_back_and_next_without_new_input(
    wizard: ConfigurationWizard,
) -> None:
    to_test_page(wizard)
    wizard.hd_settings_text.setPlainText('{"mine": "1"}')
    wizard.back()
    wizard.next()
    assert wizard.currentPage() is wizard.test_page
    assert wizard.hd_settings_text.text() == '{"mine": "1"}'
    wizard.back()
    wizard.cxxflags_entry.setText("-O3")
    wizard.next()
    assert wizard.hd_settings_text.text() != '{"mine": "1"}'


def test_a_test_result_is_cleared_when_the_input_changed(qtbot: QtBot, wizard: ConfigurationWizard) -> None:
    to_test_page(wizard, "#!/bin/bash\necho compiling $CXX\n")
    wizard.run_test_button.click()
    qtbot.waitUntil(lambda: wizard.test_status_label.text() == "✓ Success", timeout=20000)
    wizard.back()
    wizard.next()
    assert wizard.test_status_label.text() == "✓ Success" and wizard.test_output.text()
    wizard.back()
    wizard.cflags_entry.setText("-O2")
    wizard.next()
    assert wizard.test_status_label.text() == "" and not wizard.test_output.text().strip()
    wizard.back()


def test_a_no_to_removing_the_incremental_script_is_asked_once(
    make_wizard: Callable[[ProjectManagerArguments], ConfigurationWizard],
    tmp_path: Path,
    dialog_answers: DialogRecorder,
) -> None:
    created = make_existing(make_wizard, tmp_path)
    enter_compile_sh(created, CMAKE_COMPILE)
    created.incremental_check.setChecked(False)
    dialog_answers.answer("ask_yes_no", False)
    created.next()
    created.back()
    created.next()
    assert shared_incremental(created).exists()
    assert dialog_answers.titles("ask_yes_no") == ["Remove compile_incremental.sh"]


def test_an_edited_incremental_script_survives_going_back_to_build(wizard: ConfigurationWizard) -> None:
    enter_compile_sh(wizard, CMAKE_COMPILE)
    wizard.incremental_check.setChecked(True)
    wizard.incremental_sh_text.setPlainText("#!/bin/bash\nmake -C mine\n")
    wizard.next()
    wizard.back()
    assert wizard.incremental_sh_text.text() == "#!/bin/bash\nmake -C mine\n"
    wizard.next()
    assert "make -C mine" in shared_incremental(wizard).read_text()


def test_validate_sh_of_the_collapsed_section_is_written(qtbot: QtBot, wizard: ConfigurationWizard) -> None:
    go_to(wizard, wizard.run_page)
    wizard.validate_sh_text.setPlainText("#!/bin/bash\ndiff x y\n")
    wizard.validate_compile_sh_text.setPlainText("#!/bin/bash\nmake validate\n")
    wizard.next()
    with qtbot.waitSignal(wizard.finished):
        wizard.accept()
    config = Path(wizard.arguments.project_config_dir, "default")
    assert (config / "validate.sh").read_text() == "#!/bin/bash\ndiff x y\n"
    assert "make validate" in (config / "compile_validate.sh").read_text()


def open_help_titles(wizard: ConfigurationWizard) -> List[str]:
    from discopop_library.ProjectManager.qt_gui.help_dialogs import HelpDialog

    return [d.windowTitle() for d in wizard.findChildren(HelpDialog)]


@pytest.mark.parametrize(
    "name",
    ["compile.sh", "seq_settings.json", "compile_incremental.sh", "execute.sh", "validate.sh", "compile_validate.sh"],
)
def test_the_help_button_of_a_file_opens_its_text(wizard: ConfigurationWizard, name: str) -> None:
    from discopop_library.ProjectManager.services.help_texts import HELP_TEXTS

    wizard.help_buttons[name].click()
    assert open_help_titles(wizard) == [HELP_TEXTS[name][0]]


def test_the_help_button_of_the_derived_settings_follows_the_tab(wizard: ConfigurationWizard) -> None:
    from discopop_library.ProjectManager.services.help_texts import HELP_TEXTS

    for index, name in enumerate(("dp_settings.json", "hd_settings.json", "par_settings.json")):
        wizard.notebook.setCurrentIndex(index)
        before = len(open_help_titles(wizard))
        wizard.derived_help_button.click()
        titles = open_help_titles(wizard)
        assert len(titles) == before + 1 and HELP_TEXTS[name][0] in titles
