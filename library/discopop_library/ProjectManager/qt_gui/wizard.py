# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The configuration assistant: a non-blocking wizard that creates the first configuration of a project.

Ported from ``gui/ConfigurationWizard.py`` and ``gui/wizard_steps.py``; what the steps compute and write lives in
``services/wizard.py`` and ``services/configurations.py``. Open it with ``wizard.open()`` and listen to
``finished``; ``result_name`` is the name of the configuration it wrote (None if it was cancelled).
"""

import json
import os
from typing import Callable, Dict, Optional, Sequence, Tuple

from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.help_dialogs import help_button, show_help
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.qt_gui.excluded_directories import ExcludedDirectoriesTree
from discopop_library.ProjectManager.qt_gui.included_directories import IncludedDirectoriesList
from discopop_library.ProjectManager.services.configurations import (
    ConfigurationError,
    WizardData,
    existing_shared_incremental_script,
    remove_shared_incremental_script,
    write_seq_settings,
    write_shared_compile_script,
    write_shared_incremental_script,
    is_meaningful_script,
    shared_incremental_script_path,
    write_wizard_configuration,
)
from discopop_library.ProjectManager.services.incremental_script import incremental_draft
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished
from discopop_library.ProjectManager.services.wizard import (
    COMPILE_PLACEHOLDER,
    EXECUTE_PLACEHOLDER,
    TEST_OK,
    compilation_work,
    compute_derived_settings,
    describe_test_compilation,
    existing_compile_script,
    initial_seq_settings,
    save_derived_settings,
)

TITLE_BUILD = "Build"
TITLE_TEST = "Test Compilation"
TITLE_RUN = "Run"
TITLE_DONE = "Done"

NO_WRITE_ACCESS_TEXT = (
    "⚠ No write access to the parent folder: runs are limited to in-place mode, as no temporary project copies "
    "can be created."
)

DIRECTORIES_TEXT = (
    "Check directories that are not project code (e.g. third-party code) and add outside ones that are; saved at once."
)

COMPILE_HINT = (
    "Compile script (compile.sh), run from the project root; use $CC / $CXX and $CFLAGS / $CXXFLAGS (must exit 0)."
)

INCREMENTAL_TEXT = (
    "compile_incremental.sh only rebuilds what changed (no clean, no configure); worthwhile for long builds."
)
INCREMENTAL_CHECKBOX = "Use an incremental build script"
INCREMENTAL_PROPOSED = "Proposed from compile.sh — check it"
INCREMENTAL_NO_BUILD_LINE = "No build line found in compile.sh — write the rebuild command"
INCREMENTAL_FROM_FILE = "The shared compile_incremental.sh of this project"

SEQ_HINT = "Compilers and flags of the build (seq_settings.json)."
TEST_HINT = "Build the project once with the script and settings of the previous step."
DERIVED_HINT = "The settings for profiling (dp), hotspot detection (hd) and parallel builds (par) are derived from it."

EXECUTE_HINT = "Execute script (execute.sh): a minimal run of the program built by compile.sh; it must exit with 0."

VALIDATE_HINT = "validate.sh checks the output of a run (e.g. a diff against a reference); leave empty to skip."

VALIDATE_COMPILE_HINT = (
    "Compile script (compile.sh), run from the project root; use $CC / $CXX and $CFLAGS / $CXXFLAGS (must exit 0)."
)

DONE_POINTER = (
    "Further configurations, project directories and the other scripts are edited in Project Setup and "
    "Configuration Setup."
)


def script_text(editor: widgets.ScriptEditor) -> str:
    """The content of a script editor as a file content: it ends with a newline (as the Tk editor's did)."""
    text = editor.text()
    return text if text.endswith("\n") else text + "\n"


class PlaceholderScriptEditor(widgets.ScriptEditor):
    """A script editor that starts with a shebang and a grey example line, which disappears at the first key or click.

    Until then the example line is real content, as in the Tk wizard.
    """

    def __init__(self, placeholder: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._placeholder = placeholder
        self.has_placeholder = True
        self.setPlainText("#!/bin/bash\n")
        grey = QTextCharFormat()
        grey.setForeground(QColor(widgets.PLACEHOLDER_FG))
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(placeholder, grey)
        self.document().setModified(False)

    def remove_placeholder(self) -> None:
        if not self.has_placeholder:
            return
        self.has_placeholder = False
        lines = self.toPlainText().split("\n")
        if len(lines) > 1 and lines[1] == self._placeholder:
            self.setPlainText("#!/bin/bash\n")
            self.moveCursor(QTextCursor.MoveOperation.End)
            self.document().setModified(False)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt's name)
        self.remove_placeholder()
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt's name)
        self.remove_placeholder()
        super().mousePressEvent(event)


class _Step(QWizardPage):
    """One page; ``on_next`` runs when the user leaves it forwards and may keep the wizard on it by returning False.

    ``on_enter`` runs whenever the page is shown (also when coming back to it).
    """

    def __init__(
        self,
        name: str,
        on_next: Optional[Callable[[], bool]] = None,
        on_enter: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__()
        self.name = name
        self.setTitle(name)
        self._on_next = on_next
        self._on_enter = on_enter
        self._complete = True

    def validatePage(self) -> bool:  # noqa: N802 (Qt's name)
        return self._on_next() if self._on_next is not None else True

    def initializePage(self) -> None:  # noqa: N802 (Qt's name)
        if self._on_enter is not None:
            self._on_enter()

    def isComplete(self) -> bool:  # noqa: N802 (Qt's name)
        return self._complete

    def set_complete(self, complete: bool) -> None:
        self._complete = complete
        self.completeChanged.emit()


def _label(text: str, wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(wrap)
    return label


def _column(*items: QWidget) -> QWidget:
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    for item in items:
        layout.addWidget(item)
    return widget


class ConfigurationWizard(QWizard):
    """Four pages: build (compile.sh, compilers), test compilation, run (execute.sh, name), done.

    Rarely needed parts (incremental build script, project directories, validation, the derived settings) are
    collapsed on the page they belong to. Refer to the pages by ``build_page`` & co., not by index.
    """

    def __init__(self, arguments: ProjectManagerArguments, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.arguments = arguments
        self.result_name: Optional[str] = None
        self.step_data = WizardData()
        self.setWindowTitle("Configuration Assistant")
        self.resize(1000, 850)
        self.setMinimumSize(800, 650)
        self.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, False)
        self.setButtonText(QWizard.WizardButton.NextButton, "Next >")
        self.setButtonText(QWizard.WizardButton.BackButton, "< Back")
        self.setButtonText(QWizard.WizardButton.FinishButton, "Finish")

        self.help_buttons: Dict[str, QPushButton] = {}
        self.build_page = self._build_page()
        self.test_page = self._test_compilation_page()
        self.run_page = self._run_page()
        self.done_page = self._done_page()
        self.steps = [self.build_page, self.test_page, self.run_page, self.done_page]
        for step in self.steps:
            self.addPage(step)
        self.currentIdChanged.connect(self._update_title)
        self._update_title(self.startId())

    def _hint_row(self, text: str, filename: str) -> QWidget:
        """A short text with the Help button of ``filename`` (a key of ``HELP_TEXTS``, the texts of Project Setup)."""
        button = help_button(self, filename)
        self.help_buttons[filename] = button
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row = QWidget()
        row.setLayout(widgets.hbox(_label(text), button))
        row.layout().setContentsMargins(0, 0, 0, 0)  # type: ignore[union-attr]
        return row

    def page_id(self, page: _Step) -> int:
        """The id of a page; the ids follow the order of ``steps``."""
        return self.steps.index(page)

    def _update_title(self, page_id: int) -> None:
        if 0 <= page_id < len(self.steps):
            self.setWindowTitle(
                f"Configuration Assistant - Step {page_id + 1} of {len(self.steps)}: {self.steps[page_id].name}"
            )

    def _step(
        self,
        name: str,
        *items: QWidget,
        grow: Sequence[QWidget] = (),
        on_next: Optional[Callable[[], bool]] = None,
        on_enter: Optional[Callable[[], None]] = None,
    ) -> _Step:
        step = _Step(name, on_next, on_enter)
        layout = QVBoxLayout()
        for item in items:
            layout.addWidget(item, 1 if item in grow else 0)
        if not grow:
            layout.addStretch(1)
        step.setLayout(layout)
        return step

    # --- the build page ---

    def _build_page(self) -> _Step:
        existing = existing_compile_script(self.arguments.project_config_dir)
        self.compile_sh_text: widgets.ScriptEditor
        if existing is not None:
            self.compile_sh_text = widgets.ScriptEditor()
            self.compile_sh_text.set_text(existing)
        else:
            self.compile_sh_text = PlaceholderScriptEditor(COMPILE_PLACEHOLDER)
        self.compile_sh_text.textChanged.connect(self._refresh_incremental_proposal)

        # a warning only if the project cannot be copied for the runs
        self.write_access_label = _label(NO_WRITE_ACCESS_TEXT)
        widgets.set_label_color(self.write_access_label, widgets.STATUS_STOP)
        self.write_access_label.setVisible(not os.access(os.path.dirname(self.arguments.project_root), os.W_OK))

        settings = initial_seq_settings(self.arguments.project_config_dir)
        self.cc_entry = QLineEdit(settings["CC"])
        self.cxx_entry = QLineEdit(settings["CXX"])
        self.cflags_entry = QLineEdit(settings["CFLAGS"])
        self.cxxflags_entry = QLineEdit(settings["CXXFLAGS"])
        form = QWidget()
        form_layout = QFormLayout(form)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.addRow("C compiler (CC):", self.cc_entry)
        form_layout.addRow("C++ compiler (CXX):", self.cxx_entry)
        form_layout.addRow("C flags (CFLAGS):", self.cflags_entry)
        form_layout.addRow("C++ flags (CXXFLAGS):", self.cxxflags_entry)

        self.incremental_section = self._incremental_section()
        self.directories_section = self._directories_section()
        return self._step(
            TITLE_BUILD,
            self.write_access_label,
            self._hint_row(COMPILE_HINT, "compile.sh"),
            self.compile_sh_text,
            self._hint_row(SEQ_HINT, "seq_settings.json"),
            form,
            self.incremental_section,
            self.directories_section,
            grow=[self.compile_sh_text],
            on_next=self._leave_build,
        )

    def _incremental_section(self) -> widgets.CollapsibleSection:
        existing = existing_shared_incremental_script(self.arguments.project_config_dir)
        # the text last proposed from compile.sh; None while the editor holds something else (the file of a
        # earlier run)
        self._incremental_proposal: Optional[str] = None
        # a "No" to removing an existing shared script holds for the rest of the wizard
        self._keep_incremental = False
        self.incremental_check = QCheckBox(INCREMENTAL_CHECKBOX)
        self.incremental_status = QLabel("")
        self.incremental_sh_text = widgets.ScriptEditor()
        self.incremental_sh_text.setMinimumHeight(110)
        self.incremental_sh_text.setEnabled(False)
        if existing is not None:
            self.incremental_sh_text.set_text(existing)
            self.incremental_status.setText(INCREMENTAL_FROM_FILE)
            self.incremental_check.setChecked(True)
            self.incremental_sh_text.setEnabled(True)
        self.incremental_check.toggled.connect(self._incremental_toggled)
        # the check box and the Help button in one row (a button alone would span the width)
        check_row = QWidget()
        check_row.setLayout(widgets.hbox(self.incremental_check, None, self._incremental_help()))
        content = _column(_label(INCREMENTAL_TEXT), check_row, self.incremental_status, self.incremental_sh_text)
        return widgets.CollapsibleSection("Incremental build script (optional)", content, expanded=existing is not None)

    def _directories_section(self) -> widgets.CollapsibleSection:
        self.excluded_directories = ExcludedDirectoriesTree(self.arguments.project_root, self.arguments.project_dir)
        self.included_directories = IncludedDirectoriesList(self.arguments.project_root, self.arguments.project_dir)
        excluded = widgets.FormSection("Excluded directories")
        excluded.add_widget(self.excluded_directories.with_buttons())
        included = widgets.FormSection("Included directories outside the project")
        included.add_widget(self.included_directories)
        return widgets.CollapsibleSection(
            "Project directories (optional)", _column(_label(DIRECTORIES_TEXT), excluded, included)
        )

    def _incremental_help(self) -> QPushButton:
        button = help_button(self, "compile_incremental.sh")
        self.help_buttons["compile_incremental.sh"] = button
        return button

    def _incremental_toggled(self, checked: bool) -> None:
        self._keep_incremental = False
        self.incremental_sh_text.setEnabled(checked)
        if checked:
            current = self.incremental_sh_text.text()
            if not current.strip() or current == self._incremental_proposal:
                self._propose_incremental()

    def _propose_incremental(self) -> None:
        draft, found = incremental_draft(script_text(self.compile_sh_text))
        self._incremental_proposal = draft
        self.incremental_sh_text.set_text(draft)
        self.incremental_status.setText(INCREMENTAL_PROPOSED if found else INCREMENTAL_NO_BUILD_LINE)

    def _refresh_incremental_proposal(self) -> None:
        """A proposal the user did not edit follows the compile.sh as it is changed."""
        if not self.incremental_check.isChecked() or self._incremental_proposal is None:
            return
        if self.incremental_sh_text.text() == self._incremental_proposal:
            self._propose_incremental()

    def _leave_build(self) -> bool:
        content = script_text(self.compile_sh_text)
        if "$CC" not in content and "$CXX" not in content:
            if not dialogs.ask_yes_no(
                self,
                "Missing Compiler Variables",
                "The compile script does not contain $CC or $CXX variables.\n\n"
                "This may cause the sequential compilation settings to be ignored.\n\n"
                "Do you want to continue anyway?",
            ):
                return False
        config_dir = self.arguments.project_config_dir
        if self.incremental_check.isChecked():
            try:
                write_shared_incremental_script(config_dir, self.incremental_sh_text.text())
            except ConfigurationError as e:
                self.incremental_section.set_expanded(True)
                dialogs.show_error(self, e.title, e.message)
                return False
        elif existing_shared_incremental_script(config_dir) is not None and not self._keep_incremental:
            if dialogs.ask_yes_no(
                self,
                "Remove compile_incremental.sh",
                "A shared compile_incremental.sh exists, but the incremental build script is not used.\n\n"
                "Remove it? Every build then runs compile.sh in full.",
            ):
                remove_shared_incremental_script(config_dir)
            else:
                self._keep_incremental = True
        self.step_data.compile_sh = content
        self.step_data.cc = self.cc_entry.text()
        self.step_data.cxx = self.cxx_entry.text()
        self.step_data.cflags = self.cflags_entry.text()
        self.step_data.cxxflags = self.cxxflags_entry.text()
        write_shared_compile_script(config_dir, self.step_data)
        write_seq_settings(config_dir, self.step_data)
        return True

    # --- the test compilation page ---

    def _test_compilation_page(self) -> _Step:
        # what the last test compilation / derivation was based on (compile.sh and the four settings)
        self._tested_fingerprint: Optional[Tuple[str, str, str, str, str]] = None
        self._derived_fingerprint: Optional[Tuple[str, str, str, str, str]] = None
        self.run_test_button = widgets.primary_button("Run Test Compilation", self.run_test_compilation)
        self.test_status_label = QLabel("")
        self.test_output = widgets.OutputConsole()

        # the settings derived from the compilers: written when the page is left, reviewable here
        self.dp_settings_text = widgets.ScriptEditor()
        self.hd_settings_text = widgets.ScriptEditor()
        self.par_settings_text = widgets.ScriptEditor()
        self.notebook = QTabWidget()
        self.notebook.addTab(self.dp_settings_text, "dp_settings.json")
        self.notebook.addTab(self.hd_settings_text, "hd_settings.json")
        self.notebook.addTab(self.par_settings_text, "par_settings.json")
        self.notebook.setMinimumHeight(160)
        # one Help button for the file of the selected tab
        self.derived_help_button = widgets.create_button("Help", self._show_derived_help)
        self.derived_help_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.notebook.setCornerWidget(self.derived_help_button)
        self.derived_section = widgets.CollapsibleSection(
            "Advanced: derived settings", _column(_label(DERIVED_HINT), self.notebook)
        )
        button_row = QWidget()
        button_row.setLayout(widgets.hbox(self.run_test_button, self.test_status_label, None, spacing=10))
        return self._step(
            TITLE_TEST,
            _label(TEST_HINT),
            button_row,
            self.test_output,
            self.derived_section,
            grow=[self.test_output],
            on_next=self._leave_test_compilation,
            on_enter=self._enter_test_page,
        )

    def _show_derived_help(self) -> None:
        show_help(self, self.notebook.tabText(self.notebook.currentIndex()))

    def _build_fingerprint(self) -> Tuple[str, str, str, str, str]:
        data = self.step_data
        return (data.compile_sh, data.cc, data.cxx, data.cflags, data.cxxflags)

    def _enter_test_page(self) -> None:
        """A result of an earlier test belongs to other input: clear it; derive the settings only for new input, so
        edits in the advanced editors survive going back and forth."""
        fingerprint = self._build_fingerprint()
        if self._tested_fingerprint is not None and self._tested_fingerprint != fingerprint:
            self.test_status_label.setText("")
            self.test_output.clear()
            self._tested_fingerprint = None
        if self._derived_fingerprint != fingerprint:
            self._derived_fingerprint = fingerprint
            self._show_derived_settings()

    def _show_derived_settings(self) -> None:
        derived = compute_derived_settings(self.step_data)
        for editor, key in (
            (self.dp_settings_text, "dp_settings"),
            (self.hd_settings_text, "hd_settings"),
            (self.par_settings_text, "par_settings"),
        ):
            editor.set_text(json.dumps(derived[key], indent=2))

    def run_test_compilation(self) -> None:
        self.test_output.clear()
        self._tested_fingerprint = self._build_fingerprint()
        self.test_status_label.setText("Running...")
        widgets.set_label_color(self.test_status_label, widgets.STATUS_BUSY)
        self.run_test_button.setEnabled(False)
        self.test_page.set_complete(False)

        def handle(event: WorkEvent) -> None:
            if not isinstance(event, WorkFinished):
                return
            outcome = describe_test_compilation(event)
            self.test_status_label.setText(outcome.status)
            widgets.set_label_color(
                self.test_status_label, widgets.STATUS_OK if outcome.kind == TEST_OK else widgets.STATUS_FAIL
            )
            for line in outcome.output:
                self.test_output.append_text(line)
            self.run_test_button.setEnabled(True)
            self.test_page.set_complete(True)

        start_work(self, compilation_work(self.arguments), handle)

    def _leave_test_compilation(self) -> bool:
        """Saves the derived settings (as shown, so edits count)."""
        try:
            save_derived_settings(
                self.arguments.project_config_dir,
                self.dp_settings_text.text(),
                self.hd_settings_text.text(),
                self.par_settings_text.text(),
            )
        except json.JSONDecodeError as e:
            self.derived_section.set_expanded(True)
            dialogs.show_error(self, "Invalid JSON", f"One of the derived settings contains invalid JSON: {e}")
            return False
        return True

    # --- the run page ---

    def _run_page(self) -> _Step:
        self.config_name_entry = QLineEdit("default")
        self.execute_sh_text = PlaceholderScriptEditor(EXECUTE_PLACEHOLDER)
        name_row = QWidget()
        name_row.setLayout(widgets.hbox(_label("Configuration name:", wrap=False), self.config_name_entry))
        self.validate_sh_text = widgets.ScriptEditor()
        self.validate_sh_text.setMinimumHeight(90)
        self.validate_compile_sh_text = widgets.ScriptEditor()
        self.validate_compile_sh_text.setMinimumHeight(90)
        self.validation_section = widgets.CollapsibleSection(
            "Validation (optional)",
            _column(
                self._hint_row(VALIDATE_HINT, "validate.sh"),
                self.validate_sh_text,
                self._hint_row(VALIDATE_COMPILE_HINT, "compile_validate.sh"),
                self.validate_compile_sh_text,
            ),
        )
        return self._step(
            TITLE_RUN,
            name_row,
            self._hint_row(EXECUTE_HINT, "execute.sh"),
            self.execute_sh_text,
            self.validation_section,
            grow=[self.execute_sh_text],
            on_next=self._leave_run,
        )

    def _leave_run(self) -> bool:
        config_name = self.config_name_entry.text().strip()
        if not config_name:
            dialogs.show_error(self, "Invalid Configuration Name", "Configuration name cannot be empty.")
            return False
        self.step_data.config_name = config_name
        self.step_data.execute_sh = script_text(self.execute_sh_text)
        self.step_data.validate_sh = script_text(self.validate_sh_text)
        self.step_data.validate_compile_sh = script_text(self.validate_compile_sh_text)
        return True

    # --- the done page ---

    def _done_page(self) -> _Step:
        self.summary_label = _label("")
        return self._step(
            TITLE_DONE,
            self.summary_label,
            _label(DONE_POINTER),
            on_enter=self._show_summary,
        )

    def _show_summary(self) -> None:
        data = self.step_data
        lines = [
            f'Configuration "{data.config_name}" is ready: compile.sh, seq / dp / hd / par settings and execute.sh'
            + (", validate.sh" if is_meaningful_script(data.validate_sh) else "")
            + "."
        ]
        if os.path.exists(shared_incremental_script_path(self.arguments.project_config_dir)):
            lines.append("compile_incremental.sh is used for incremental builds.")
        self.summary_label.setText("\n".join(lines) + "\nClick Finish to write it.")

    # --- finishing ---

    def accept(self) -> None:
        try:
            self.result_name = write_wizard_configuration(self.arguments, self.step_data)
        except Exception as e:
            dialogs.show_error(self, "Error", f"Failed to create configuration: {e}")
            return
        super().accept()

    def reject(self) -> None:
        if not self.isVisible():
            super().reject()
        elif dialogs.ask_yes_no(self, "Cancel", "Are you sure you want to cancel the wizard?"):
            super().reject()

    def cancel_jobs(self) -> None:
        """Nothing to stop: the test compilation ends on its own and its events die with the wizard."""
