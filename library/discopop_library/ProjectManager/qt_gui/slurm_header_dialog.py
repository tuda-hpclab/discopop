# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Edits the header of the job files the autotuner submits to Slurm (``EmpiricalAutotuning/slurm_header.py``).

The measurement jobs and the build jobs are shown below each other, each with an editor and, beside it, the complete job
file. The header is stored for the project or as the user's default.
"""

import os
from typing import List, Optional, Tuple

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QCheckBox, QDialog, QGridLayout, QLabel, QMenu, QWidget

from discopop_library.EmpiricalAutotuning import slurm
from discopop_library.EmpiricalAutotuning.slurm_header import (
    FROM_DEFAULT,
    FROM_PROJECT,
    SlurmHeader,
    default_header_directory,
    delete_header,
    header_problems,
    job_file,
    load_header,
    project_header_directory,
    required_options,
    save_header,
)
from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished

SOURCES = {
    FROM_PROJECT: "This project has a header of its own.",
    FROM_DEFAULT: "Your default header is shown, as this project has none of its own.",
    "": "There is no header yet: the Slurm jobs use the settings of the cluster and of DiscoPoP.",
}
MEASUREMENT_HINT = "The runs that are timed. DiscoPoP adds --exclusive, so that nothing else runs on their node."
BUILD_HINT = "They only compile: same header as the measurement jobs, but without what claims a whole node."
NO_BUILD_JOBS_HINT = 'There are none: "Build on shared nodes" is off, so the measurement jobs compile as well.'
# a line, and the part of it to fill in
SNIPPETS: List[Tuple[str, str, str]] = [
    ("Account / project", "#SBATCH --account=", "project"),
    ("Partition", "#SBATCH --partition=", "partition"),
    ("Time limit", "#SBATCH --time=", "01:00:00"),
    ("CPUs (for parallel builds)", "#SBATCH --cpus-per-task=", "4"),
    ("Standard output", "#SBATCH --output=", "logs/%x_%A_%a.out"),
    ("Standard error", "#SBATCH --error=", "logs/%x_%A_%a.err"),
    ("Type of node", "#SBATCH --constraint=", "feature"),
    ("E-mail address", "#SBATCH --mail-user=", "address"),
    ("E-mail on failure", "#SBATCH --mail-type=", "FAIL"),
    ("Load a module", "module load ", "name"),
]
PROGRAM = "<DiscoPoP builds and runs the candidates>"


class SlurmHeaderDialog(QDialog):
    saved = Signal()

    def __init__(self, project_dir: str, shared_builds: bool, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._project_dir = project_dir
        self._shared_builds = shared_builds
        self.setWindowTitle("Header of the Slurm job files")
        self.resize(1150, 760)
        self.source_label: QLabel = widgets.caption_label("")

        self.editor = widgets.ScriptEditor()
        self.editor.setPlaceholderText("#SBATCH --account=project\n#SBATCH --time=01:00:00\n\nmodule load gcc")
        self.build_editor = widgets.ScriptEditor()
        self.build_editor.setPlaceholderText("#SBATCH --partition=shared\n#SBATCH --cpus-per-task=4")
        self.build_check = QCheckBox("Different settings for build jobs")
        self.build_check.setEnabled(shared_builds)
        self.build_hint = widgets.caption_label(
            "Added to the header above; the same option here replaces the one above."
        )
        self.preview = widgets.CodeView()
        self.build_preview = widgets.CodeView()
        self.notes: QLabel = widgets.caption_label("")
        self.build_notes: QLabel = widgets.caption_label("")
        self._target = self.editor
        for editor in (self.editor, self.build_editor):
            editor.installEventFilter(self)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        build_hint = BUILD_HINT if shared_builds else NO_BUILD_JOBS_HINT
        rows = [
            (
                widgets.vbox(widgets.heading_label("Measurement jobs"), widgets.caption_label(MEASUREMENT_HINT)),
                self.editor,
                self.preview,
                self.notes,
            ),
            (
                widgets.vbox(
                    widgets.heading_label("Build jobs"),
                    widgets.caption_label(build_hint),
                    self.build_check,
                    self.build_hint,
                ),
                self.build_editor,
                self.build_preview,
                self.build_notes,
            ),
        ]
        for number, (title, editor, preview, notes) in enumerate(rows):
            grid.addLayout(title, 3 * number, 0)
            grid.addWidget(QLabel("Preview of the job file"), 3 * number, 1, Qt.AlignmentFlag.AlignBottom)
            grid.addWidget(editor, 3 * number + 1, 0)
            grid.addWidget(preview, 3 * number + 1, 1)
            grid.addWidget(notes, 3 * number + 2, 1)
            grid.setRowStretch(3 * number + 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self.problems: QLabel = widgets.error_label("")
        self.check_label: QLabel = widgets.caption_label("")
        self.insert_button = widgets.create_button("Insert")
        self.insert_menu = QMenu(self.insert_button)
        for name, line, value in SNIPPETS:
            action = self.insert_menu.addAction(name)
            action.triggered.connect(lambda _checked=False, line=line, value=value: self.insert(line, value))
        self.insert_button.setMenu(self.insert_menu)
        self.check_button = widgets.create_button(
            "Check with Slurm",
            self.check,
            tooltip="Asks Slurm whether it would accept these jobs (sbatch --test-only). Nothing is submitted.",
        )
        self.use_default_button = widgets.create_button(
            "Use my default",
            self.use_default,
            tooltip="Delete the header of this project, so that your default applies.",
        )
        self.save_default_button = widgets.create_button(
            "Save as my default",
            self.save_as_default,
            tooltip="For all projects without a header of their own.",
        )
        self.save_button = widgets.primary_button("Save for this project", self.save_for_project)
        self.close_button = widgets.create_button("Close", self.reject)
        for button in (self.insert_button, self.check_button, self.use_default_button, self.save_default_button):
            button.setAutoDefault(False)
        layout = widgets.vbox(
            self.source_label,
            grid,
            self.problems,
            self.check_label,
            widgets.hbox(
                self.insert_button,
                self.check_button,
                None,
                self.use_default_button,
                self.save_default_button,
                self.save_button,
                self.close_button,
            ),
            margins=12,
            spacing=8,
        )
        layout.setStretch(1, 1)
        self.setLayout(layout)

        self._baseline = SlurmHeader()
        self._load()
        self.editor.textChanged.connect(self._changed)
        self.build_editor.textChanged.connect(self._changed)
        self.build_check.toggled.connect(lambda _checked: self._changed())
        self.editor.setFocus()

    # ── state ────────────────────────────────────────────────────────────────

    def header(self) -> SlurmHeader:
        return SlurmHeader(self.editor.text(), self.build_editor.text() if self.build_check.isChecked() else None)

    def _load(self) -> None:
        try:
            header, source = load_header(self._project_dir)
            self._show_source(source)
        except (OSError, ValueError) as error:
            header = SlurmHeader()
            self.source_label.setText("The stored header cannot be read: " + str(error))
        self.editor.set_text(header.measurement)
        self.build_editor.set_text(header.build or "")
        self.build_check.setChecked(header.build is not None)
        self._baseline = self.header()
        self._changed()

    def _show_source(self, source: str) -> None:
        self.source_label.setText(SOURCES[source])
        self.use_default_button.setVisible(source == FROM_PROJECT)

    def _changed(self) -> None:
        header = self.header()
        different = self._shared_builds and header.build is not None
        self.build_editor.setVisible(different)
        self.build_hint.setVisible(different)
        problems = header_problems(header)
        self.problems.setText("\n".join(problems))
        self.problems.setVisible(bool(problems))
        self.check_label.hide()
        for button in (self.save_button, self.save_default_button, self.check_button):
            button.setEnabled(not problems)
        for exclusive, preview, notes in (
            (True, self.preview, self.notes),
            (False, self.build_preview, self.build_notes),
        ):
            if not exclusive and not self._shared_builds:
                preview.set_code("")
                notes.hide()
                continue
            file = self._job_file(header, exclusive)
            preview.set_code(file[0])
            notes.setText("\n".join(file[1]))
            notes.setVisible(bool(file[1]))

    def _job_file(self, header: SlurmHeader, exclusive: bool, command: str = PROGRAM) -> Tuple[str, List[str]]:
        # as for a stage with 4 Slurm jobs
        root = os.path.dirname(os.path.dirname(os.path.abspath(self._project_dir)))
        log = os.path.join(self._project_dir, "builds", "slurm", "log_%a.txt")
        file = job_file(header, exclusive, [], required_options(exclusive, 4, 4), root, log, command)
        return file.text, file.notes + file.warnings

    # ── actions ──────────────────────────────────────────────────────────────

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        """Remember the editor that was used last: the menu inserts into it."""
        if event.type() == QEvent.Type.FocusIn and isinstance(watched, widgets.ScriptEditor):
            self._target = watched
        return super().eventFilter(watched, event)

    def insert(self, line: str, value: str) -> None:
        """A new line below the cursor, whose ``value`` is selected to be typed over."""
        editor = self._target if self._target.isVisibleTo(self) else self.editor
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        cursor.insertText(("\n" if cursor.block().text() else "") + line + value)
        cursor.movePosition(QTextCursor.MoveOperation.Left, QTextCursor.MoveMode.KeepAnchor, len(value))
        editor.setTextCursor(cursor)
        editor.setFocus()

    def check(self) -> None:
        kinds = [("Measurement jobs", True), *([("Build jobs", False)] if self._shared_builds else [])]
        files = [(title, self._job_file(self.header(), exclusive, "true")[0]) for title, exclusive in kinds]
        self.check_button.setEnabled(False)
        self.check_label.setText("Asking Slurm...")
        self.check_label.show()
        checked = self.header()

        def show(event: WorkEvent) -> None:
            # an answer to a header that was changed meanwhile says nothing about the present one
            if not isinstance(event, WorkFinished) or self.header() != checked:
                return
            self.check_button.setEnabled(True)
            self.check_label.setText(event.result if event.error is None else event.error)

        start_work(self, lambda _context: "\n".join(_answer(title, text) for title, text in files), show)

    def save_for_project(self) -> None:
        self.save(project_header_directory(self._project_dir))

    def save_as_default(self) -> None:
        self.save(default_header_directory())

    def save(self, directory: str) -> bool:
        try:
            save_header(directory, self.header())
        except OSError as error:
            dialogs.show_error(self, "Saving failed", f"The header could not be saved: {error}")
            return False
        self._baseline = self.header()
        self.saved.emit()
        in_use = directory == project_header_directory(self._project_dir)
        if not in_use and load_header(self._project_dir)[1] == FROM_PROJECT:
            self.source_label.setText("Saved as your default. This project keeps using its own header.")
        else:
            self._show_source(FROM_PROJECT if in_use else FROM_DEFAULT)
        return True

    def use_default(self) -> None:
        if not dialogs.ask_yes_no(
            self, "Use the default header?", "The header of this project is deleted, and your default header applies."
        ):
            return
        try:
            delete_header(project_header_directory(self._project_dir))
        except OSError as error:
            dialogs.show_error(self, "Deleting failed", f"The header could not be deleted: {error}")
            return
        self._load()
        self.saved.emit()

    def reject(self) -> None:
        """Esc, Close and closing the window end here."""
        if self.header() != self._baseline:
            answer = dialogs.ask_save_discard(self, "Unsaved changes", "The header has unsaved changes.")
            if answer is None or answer == dialogs.SAVE and not self._save_on_close():
                return
        super().reject()

    def _save_on_close(self) -> bool:
        problems = header_problems(self.header())
        if problems:
            dialogs.show_error(self, "The header cannot be saved", "\n".join(problems))
            return False
        return self.save(project_header_directory(self._project_dir))


def _answer(title: str, text: str) -> str:
    accepted, answer = slurm.check_job_file(text)
    return title + (": accepted. " if accepted else ": refused. ") + answer
