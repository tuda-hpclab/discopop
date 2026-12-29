# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from discopop_library.EmpiricalAutotuning import slurm
from discopop_library.EmpiricalAutotuning.slurm_header import SlurmHeader, header_problems, load_header
from discopop_library.ProjectManager.qt_gui import dialogs, slurm_header_dialog
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.execution_section import ExecutionSection
from discopop_library.ProjectManager.qt_gui.slurm_header_dialog import SlurmHeaderDialog


def _dialog(qtbot: QtBot, project_dir: Path, shared_builds: bool = True) -> SlurmHeaderDialog:
    dialog = SlurmHeaderDialog(str(project_dir), shared_builds)
    # not asked about unsaved changes at the end of the test
    qtbot.addWidget(dialog, before_close_func=lambda _dialog: setattr(dialog, "_baseline", dialog.header()))
    dialog.show()
    return dialog


def test_the_preview_shows_what_applies_to_each_kind_of_job(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = _dialog(qtbot, tmp_path)
    dialog.editor.setPlainText("#SBATCH -A p001 -p standard\nmodule load gcc")
    run, build = dialog.preview.toPlainText(), dialog.build_preview.toPlainText()
    assert "#SBATCH --exclusive" in run and "--exclusive" not in build
    assert all("--account=p001" in text and "module load gcc" in text for text in (run, build))
    assert not dialog.build_editor.isVisible()

    dialog.build_check.click()
    dialog.build_editor.setPlainText("#SBATCH -p shared")
    assert dialog.build_editor.isVisible() and "--partition=standard" in dialog.preview.toPlainText()
    build = dialog.build_preview.toPlainText()
    assert "--partition=shared" in build and "--partition=standard" not in build


def test_without_shared_builds_there_are_no_build_jobs(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = _dialog(qtbot, tmp_path, shared_builds=False)
    assert not dialog.build_check.isEnabled() and dialog.build_preview.toPlainText() == ""


def test_a_header_that_cannot_be_used_is_not_saved(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = _dialog(qtbot, tmp_path)
    dialog.editor.setPlainText("#SBATCH --array=0-9")
    assert "--array cannot be used" in dialog.problems.text() and dialog.problems.isVisible()
    assert not dialog.save_button.isEnabled() and not dialog.check_button.isEnabled()


def test_a_header_is_saved_for_the_project_or_as_the_default(
    qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder
) -> None:
    section = ExecutionSection(str(tmp_path))
    qtbot.addWidget(section)
    assert section.header_label.text() == "none"
    section.edit_header()
    dialog = section.header_dialog
    assert dialog is not None and not dialog.use_default_button.isVisible()
    dialog.editor.setPlainText("#SBATCH -A mine")
    dialog.save_default_button.click()
    assert load_header(str(tmp_path)) == (SlurmHeader("#SBATCH -A mine\n"), "default")
    assert section.header_label.text() == "mine (default)"

    dialog.editor.setPlainText("#SBATCH -A project")
    dialog.save_button.click()
    assert section.header_label.text() == "project (project)" and dialog.use_default_button.isVisible()

    dialog_answers.answer("ask_yes_no", True)
    dialog.use_default_button.click()
    assert dialog.editor.text() == "#SBATCH -A mine\n" and section.header_label.text() == "mine (default)"
    dialog.reject()


def test_unsaved_changes_are_asked_about(qtbot: QtBot, tmp_path: Path, dialog_answers: DialogRecorder) -> None:
    dialog = _dialog(qtbot, tmp_path)
    dialog.editor.setPlainText("#SBATCH -A p001")
    dialog_answers.answer("ask_save_discard", None)
    dialog.reject()
    assert dialog.isVisible()
    dialog_answers.answer("ask_save_discard", dialogs.SAVE)
    dialog.reject()
    assert not dialog.isVisible() and load_header(str(tmp_path))[1] == "project"


def test_common_lines_can_be_inserted(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = _dialog(qtbot, tmp_path)
    actions = {action.text(): action for action in dialog.insert_menu.actions()}
    actions["Account / project"].trigger()
    assert dialog.editor.textCursor().selectedText() == "project"
    dialog.editor.insertPlainText("p001")
    actions["Load a module"].trigger()
    assert dialog.editor.text() == "#SBATCH --account=p001\nmodule load name"


def test_slurm_is_asked_about_both_kinds_of_jobs(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slurm, "check_job_file", lambda text: ("--exclusive" in text, "Slurm says"))
    dialog = _dialog(qtbot, tmp_path)
    dialog.check_button.click()
    qtbot.waitUntil(dialog.check_button.isEnabled)
    assert dialog.check_label.text() == "Measurement jobs: accepted. Slurm says\nBuild jobs: refused. Slurm says"
    # it says nothing about a changed header
    dialog.editor.setPlainText("#SBATCH -A other")
    assert not dialog.check_label.isVisible()


def test_every_snippet_can_be_used() -> None:
    lines = [line + value for _name, line, value in slurm_header_dialog.SNIPPETS]
    assert not header_problems(SlurmHeader("\n".join(lines)))
