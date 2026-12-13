# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The Setup stage: how the project is built. The shared compile.sh, the shared validation build script and the
settings files, with Test Compilation and Derive; what is project code: the included directories outside the project
and the excluded directories inside it.

Ported from the compilation editor window (``gui/mixins/compilation_editor.py`` in the Tk GUI); here it is a stage of
the sidebar, above Configure, and the output of a test compilation goes to the output pane.
"""

import copy
import os
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.configurations.compile_script import (
    INCREMENTAL_COMPILE_SCRIPT_NAME,
    VALIDATION_COMPILE_SCRIPT_NAME,
    get_shared_compile_script_path,
    get_shared_validation_compile_script_path,
)
from discopop_library.ProjectManager.configurations.project_environment import stale_directories_message
from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.excluded_directories import ExcludedDirectoriesTree
from discopop_library.ProjectManager.qt_gui.help_dialogs import help_button
from discopop_library.ProjectManager.qt_gui.included_directories import IncludedDirectoriesList
from discopop_library.ProjectManager.qt_gui import openmp_section
from discopop_library.ProjectManager.qt_gui.openmp_section import OpenMPSection
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.qt_gui.panel import Panel, TabHost
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.tabs import TAB_SETUP
from discopop_library.ProjectManager.services.editor_files import (
    DERIVE_TOOLTIP_SUFFIX,
    DERIVED_FILES,
    OPTIONAL_FILE_PLACEHOLDERS,
    OPTIONAL_FILES,
    SETUP_FILES,
    TAB_TOOLTIPS,
    describe_compilation_test,
    format_json_content,
    run_test_compilation,
)
from discopop_library.ProjectManager.services.incremental_script import incremental_draft
from discopop_library.ProjectManager.services.jobs import WorkContext, WorkEvent, WorkFinished
from discopop_library.ProjectManager.services.project_state import (
    AutotuningChanged,
    ConfigurationsChanged,
    HotspotsChanged,
    PatternsChanged,
    ProjectDirectoriesChanged,
    ProjectState,
    ResultsChanged,
)
from discopop_library.ProjectManager.utilities.reset import reset_project
from discopop_library.ProjectManager.utilities.scriptFiles import write_script_file

DERIVE_DISABLED_TOOLTIP = "Save all changes before deriving settings"
# the initial heights of the scripts and of the project settings below them
_DEFAULT_SCRIPTS_HEIGHT = 560
_DEFAULT_LOWER_HEIGHT = 100
TEST_BUTTON_TEXT = "Test Compilation"


PROJECT_CODE_TITLE = "Project code"
EXCLUDED_DIRECTORIES_TITLE = "Excluded directories"
EXCLUDED_DIRECTORIES_HINT = "Checked directories are no project code (e.g. build/_deps). Saved at once."
EXCLUDED_DIRECTORIES_TOOLTIP = (
    "Checked directories are no project code, e.g. dependencies fetched into the build directory (build/_deps):"
    " they are neither instrumented nor part of the file mapping and the AST. Saved at once; takes effect with the"
    " next build."
)
INCLUDED_DIRECTORIES_TITLE = "Included directories outside the project"
INCLUDED_DIRECTORIES_HINT = "Project code outside the project directory, e.g. shared sources. Saved at once."
INCLUDED_DIRECTORIES_TOOLTIP = (
    "Their code is project code as well, e.g. sources shared between projects: instrumented and part of the file"
    " mapping and the AST. They are not copied for the runs of a configuration, so suggestions for them are only"
    " applied on request. Saved at once; takes effect with the next build."
)
MORE_FILES_TITLE = "More files"
MORE_FILES_SUMMARY = "settings of the modes, incremental and validation build scripts"
# the first file: the only one shown while "More files" is collapsed
MAIN_FILE = "compile.sh"

RESET_RESULTS_TEXT = "Reset Execution Results…"
RESET_PROJECT_TEXT = "Reset Project…"
OVERFLOW_TOOLTIP = "Reset execution results or the project"
RESET_RESULTS_TOOLTIP = "Deletes the measured runs of all configurations and the reports. Everything else stays."
RESET_PROJECT_TOOLTIP = (
    "Deletes everything in .discopop except the configurations, compile.sh and the settings: profiling data,"
    " suggestions, hotspot measurements, autotuning results, measured runs and reports."
)
RESET_RESULTS_QUESTION = (
    "Are you sure you want to reset execution results?\n"
    "This deletes the measured runs of all configurations and the reports. Everything else stays."
)
RESET_PROJECT_QUESTION = (
    "Are you sure you want to reset the entire project?\n"
    "This deletes everything in .discopop except the configurations, compile.sh and the settings: profiling data,"
    " suggestions, hotspot measurements, autotuning results, measured runs and reports."
)


class SetupPanel(Panel):
    """The files of the project's configuration directory shared by all configurations.

    Saving, deriving settings and changing the shared validation build script publish ``ConfigurationsChanged``: they
    change what the configurations can execute. Files without unsaved changes are read again when the stage is shown
    and on ``ConfigurationsChanged`` (the wizard writes them, too). ``tabs`` is the main window: unsaved changes show as
    "Setup *" in the sidebar.
    """

    output_title = "Setup"

    def __init__(
        self,
        arguments: ProjectManagerArguments,
        project_state: ProjectState,
        status: StatusLine,
        tabs: TabHost,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(arguments, project_state, status, parent)
        self.tabs = tabs
        self.editors: Dict[str, widgets.ScriptEditor] = {}
        self.tab_index: Dict[str, int] = {}
        self._testing = False
        self._loading = False
        # the chip of the last test compilation, shown while nothing is unsaved
        self._test_chip: Tuple[str, str, str] = (widgets.CHIP_IDLE, "", "")
        self.console = self.make_console()

        self.notebook = QTabWidget()
        self.shared_validation_compile_button = widgets.create_button("Add", self._toggle_shared_validation_compile)
        self.shared_incremental_compile_button = widgets.create_button("Add", self._toggle_shared_incremental_compile)
        for name in SETUP_FILES:
            editor = widgets.ScriptEditor()
            editor.document().modificationChanged.connect(lambda _modified: self._on_modification_changed())
            self.editors[name] = editor
            page = QWidget()
            page_layout = QVBoxLayout(page)
            page_layout.addLayout(
                widgets.hbox(
                    widgets.heading_label(name),
                    None,
                    self.shared_validation_compile_button if name == VALIDATION_COMPILE_SCRIPT_NAME else None,
                    self.shared_incremental_compile_button if name == INCREMENTAL_COMPILE_SCRIPT_NAME else None,
                    help_button(self, name),
                    margins=5,
                )
            )
            page_layout.addWidget(editor, 1)
            self.tab_index[name] = self.notebook.addTab(page, name)
        self.notebook.currentChanged.connect(self._on_current_tab_changed)
        # only compile.sh is shown at first: the other files are behind "More files" (the tabs of the notebook)
        self.more_files = widgets.CollapsibleSection(MORE_FILES_TITLE, QWidget(), summary=MORE_FILES_SUMMARY)
        self.more_files.content.setFixedHeight(0)
        self.more_files.expanded_changed.connect(self._on_more_files_toggled)
        self.notebook.tabBar().setVisible(False)
        files = QWidget()
        files_layout = QVBoxLayout(files)
        files_layout.setContentsMargins(0, 0, 0, 0)
        files_layout.setSpacing(6)
        files_layout.addWidget(self.more_files)
        files_layout.addWidget(self.notebook, 1)

        self.save_button = widgets.primary_button("Save (Ctrl+S)", self._save_clicked)
        self.test_compilation_button = widgets.create_button(TEST_BUTTON_TEXT, self.test_compilation)
        self.derive_button = widgets.create_button("Derive", self.derive_settings)
        # the resets are rare and destructive: in the menu of the header
        self.overflow = widgets.OverflowButton(OVERFLOW_TOOLTIP)
        self.reset_results_action = self.overflow.add_action(
            RESET_RESULTS_TEXT, self._confirm_reset_results, RESET_RESULTS_TOOLTIP
        )
        self.reset_project_action = self.overflow.add_action(
            RESET_PROJECT_TEXT, self._confirm_reset_project, RESET_PROJECT_TOOLTIP
        )
        self.header = widgets.PanelHeader(
            "Project Setup",
            "Shared by all configurations: how the project is built.",
            [self.derive_button, self.test_compilation_button, self.save_button, self.overflow],
        )
        self.excluded_directories = ExcludedDirectoriesTree(arguments.project_root, arguments.project_dir)
        self.excluded_directories.setMinimumHeight(120)
        self.excluded_directories.changed.connect(self._on_excluded_directories_changed)
        self.excluded_directories.failed.connect(lambda message: self.status.set(message, widgets.STATUS_FAIL))
        excluded_section = widgets.FormSection(EXCLUDED_DIRECTORIES_TITLE)
        excluded_section.add_widget(self.excluded_directories.with_buttons(), EXCLUDED_DIRECTORIES_HINT)
        excluded_section.setToolTip(EXCLUDED_DIRECTORIES_TOOLTIP)
        self.excluded_directories.setToolTip(EXCLUDED_DIRECTORIES_TOOLTIP)
        self.included_directories = IncludedDirectoriesList(arguments.project_root, arguments.project_dir)
        self.included_directories.setMinimumHeight(120)
        self.included_directories.changed.connect(self._on_included_directories_changed)
        self.included_directories.failed.connect(lambda message: self.status.set(message, widgets.STATUS_FAIL))
        included_section = widgets.FormSection(INCLUDED_DIRECTORIES_TITLE)
        included_section.add_widget(self.included_directories, INCLUDED_DIRECTORIES_HINT)
        included_section.setToolTip(INCLUDED_DIRECTORIES_TOOLTIP)
        self.included_directories.list.setToolTip(INCLUDED_DIRECTORIES_TOOLTIP)
        # the title of the card is the one of the collapsible section around it
        self.openmp = OpenMPSection(arguments, project_state, self.status, show_title=False)
        # what is project code: the project directory without the excluded directories, plus the included ones
        project_code_content = QWidget()
        project_code = QHBoxLayout(project_code_content)
        project_code.setContentsMargins(0, 0, 0, 0)
        project_code.addWidget(excluded_section, 3)
        project_code.addWidget(included_section, 2)
        self.project_code = widgets.CollapsibleSection(PROJECT_CODE_TITLE, project_code_content)
        # the OpenMP setting is a card of its own; its title is the one of the collapsible section
        self.openmp_section = widgets.CollapsibleSection(openmp_section.TITLE, self.openmp)
        self.openmp_section.watch_notices(self.openmp.notice)
        self.openmp.checkbox.toggled.connect(lambda _checked: self._update_summaries())
        self.project_code.set_summary_provider(self._project_code_summary)
        self.openmp_section.set_summary_provider(self._openmp_summary)
        # a section that opens gets the room it needs without moving the splitter by hand
        self.project_code.expanded_changed.connect(lambda _expanded: self._fit_lower_area())
        self.openmp_section.expanded_changed.connect(lambda _expanded: self._fit_lower_area())
        self.more_files.set_summary_provider(self._more_files_summary)

        layout = QVBoxLayout(self)
        layout.addWidget(self.header)
        # the scripts above, the project settings below: the splitter handle between them moves the border
        lower = QWidget()
        lower_layout = QVBoxLayout(lower)
        lower_layout.setContentsMargins(0, 0, 0, 0)
        lower_layout.addWidget(self.project_code)
        lower_layout.addWidget(self.openmp_section)
        lower_layout.addStretch(1)
        self._lower = lower
        self.lower_area = QScrollArea()
        self.lower_area.setObjectName(widgets.CLEAR_SCROLL_NAME)
        self.lower_area.setWidgetResizable(True)
        self.lower_area.setFrameShape(QFrame.Shape.NoFrame)
        self.lower_area.setWidget(lower)
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(files)
        self.splitter.addWidget(self.lower_area)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([_DEFAULT_SCRIPTS_HEIGHT, _DEFAULT_LOWER_HEIGHT])
        layout.addWidget(self.splitter, 1)

        self._update_summaries()
        self.load_files()
        project_state.subscribe(ConfigurationsChanged, lambda _event: self.reload_unmodified())

    def reset_view(self) -> None:
        """The border between the scripts and the project settings at its initial place."""
        total = sum(self.splitter.sizes())
        self.splitter.setSizes([max(total - _DEFAULT_LOWER_HEIGHT, 1), _DEFAULT_LOWER_HEIGHT])

    def set_blocked(self, blocked: bool) -> None:
        """No reset while a run writes into the project (the main window calls this)."""
        for action, tooltip in (
            (self.reset_results_action, RESET_RESULTS_TOOLTIP),
            (self.reset_project_action, RESET_PROJECT_TOOLTIP),
        ):
            action.setEnabled(not blocked)
            action.setToolTip("Not while a run is in progress." if blocked else tooltip)
        self.overflow.setToolTip("Not while a run is in progress." if blocked else OVERFLOW_TOOLTIP)

    # ── resets ──────────────────────────────────────────────────────────────

    def _confirm_reset_results(self) -> None:
        if dialogs.ask_yes_no(
            self,
            "Confirm Reset",
            RESET_RESULTS_QUESTION,
        ):
            self.reset(results_only=True)

    def _confirm_reset_project(self) -> None:
        if dialogs.ask_yes_no(
            self,
            "Confirm Reset",
            RESET_PROJECT_QUESTION,
        ):
            self.reset(results_only=False)

    def reset(self, *, results_only: bool) -> None:
        arguments = copy.copy(self.arguments)
        arguments.reset = not results_only
        arguments.reset_execution_results = results_only
        what = "Execution results" if results_only else "Project"
        try:
            reset_project(arguments)
        except Exception as e:
            self.status.set(f"Error resetting {what.lower()}: {e}", widgets.STATUS_FAIL)
            return
        self.status.set(f"{what} reset successfully", widgets.STATUS_OK)
        self.project_state.publish(ResultsChanged())
        if not results_only:
            # the profiling data, the suggestions, the hotspots and the autotuner's results are gone too
            for event in (PatternsChanged(), HotspotsChanged(), AutotuningChanged()):
                self.project_state.publish(event)

    def _stale_directories(self) -> bool:
        """Whether profiling or hotspot data was instrumented with other project directories than the stored ones."""
        arguments = self.arguments
        return any(
            stale_directories_message(arguments.dot_dp, mode, arguments.project_dir) is not None
            for mode in ("dp", "hd")
        )

    def _project_code_summary(self) -> str:
        excluded = len(self.excluded_directories.excluded)
        included = len(self.included_directories.included)
        parts = ["everything in the project"]
        if excluded:
            parts.append(f"{excluded} excluded")
        if included:
            parts.append(f"{included} included")
        if self._stale_directories():
            parts.append("instrumented data is stale")
        return ", ".join(parts)

    def _openmp_summary(self) -> str:
        return "removed from instrumented builds" if self.openmp.checkbox.isChecked() else "kept"

    def _hidden_unsaved_files(self) -> List[str]:
        return [name for name, editor in self.editors.items() if name != MAIN_FILE and editor.document().isModified()]

    def _more_files_summary(self) -> str:
        unsaved = self._hidden_unsaved_files()
        return "unsaved: " + ", ".join(unsaved) if unsaved else MORE_FILES_SUMMARY

    def _update_summaries(self) -> None:
        """What the collapsed sections hold ("everything in the project, 2 excluded, 1 included"; the OpenMP state);
        a section opens while data is stale because of its settings."""
        self.project_code.refresh_summary()
        self.openmp_section.refresh_summary()
        self.more_files.refresh_summary()

    def _fit_lower_area(self) -> None:
        """Give the lower area the height of its content (at most 60% of the stage), so that an opened section is
        usable and a closed one leaves the room to the scripts."""
        sizes = self.splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        self._lower.layout().activate()  # type: ignore[union-attr]
        need = min(self._lower.sizeHint().height() + 8, int(total * 0.6))
        need = max(need, _DEFAULT_LOWER_HEIGHT)
        self.splitter.setSizes([max(total - need, 1), need])

    def _on_excluded_directories_changed(self, excluded: List[str]) -> None:
        self._update_summaries()
        self.status.set(
            "Excluded directories: " + (", ".join(excluded) if excluded else "none"), widgets.STATUS_OK, reset_ms=3000
        )
        # they change what the builds of every configuration instrument
        self.project_state.publish(ConfigurationsChanged())
        self.project_state.publish(ProjectDirectoriesChanged())

    def _on_included_directories_changed(self, included: List[str]) -> None:
        self._update_summaries()
        self.status.set(
            "Included directories: " + (", ".join(included) if included else "none"), widgets.STATUS_OK, reset_ms=3000
        )
        self.project_state.publish(ConfigurationsChanged())
        self.project_state.publish(ProjectDirectoriesChanged())

    def output_console(self) -> widgets.OutputConsole:
        return self.console

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt's name)
        # the files may have been changed outside the GUI meanwhile, and a build may have created directories
        self.reload_unmodified()
        self.excluded_directories.reload()
        self.included_directories.reload()
        self.openmp.reload()
        self._update_summaries()
        if self._stale_directories():
            self.project_code.set_expanded(True)
        super().showEvent(event)

    # ── loading ─────────────────────────────────────────────────────────────

    def _path(self, name: str) -> str:
        return os.path.join(self.arguments.project_config_dir, name)

    def _disk_content(self, name: str) -> Tuple[str, bool]:
        """What the editor of ``name`` shows for the file on disk, and whether it is read-only (absent optional
        file: saving must not create it from the placeholder text)."""
        path = self._path(name)
        if os.path.exists(path):
            try:
                with open(path, "r") as f:
                    content = f.read()
                return (format_json_content(content) if name.endswith(".json") else content), False
            except Exception as e:
                return f"Error loading file: {e}", False
        if name in OPTIONAL_FILES:
            return OPTIONAL_FILE_PLACEHOLDERS[name], True
        return f"File not found: {path}", False

    def load_files(self) -> None:
        """Show the files from disk, dropping unsaved changes; derived settings that do not exist stay disabled."""
        for name in self.editors:
            self._load_file(name)
        self._update_shared_validation_button()
        self._update_tabs()

    def reload_unmodified(self) -> None:
        """Read the files again whose editors hold no unsaved changes; an unchanged file keeps its cursor."""
        for name, editor in self.editors.items():
            if editor.document().isModified():
                continue
            text, read_only = self._disk_content(name)
            if text != editor.text() or read_only != editor.isReadOnly():
                self._load_file(name)
        self._update_shared_validation_button()
        self._update_tabs()

    def _load_file(self, name: str) -> None:
        editor = self.editors[name]
        text, read_only = self._disk_content(name)
        editor.setReadOnly(False)
        self._loading = True
        try:
            editor.set_text(text)
        finally:
            self._loading = False
        editor.setReadOnly(read_only)

    def _update_shared_validation_button(self) -> None:
        exists = os.path.exists(get_shared_validation_compile_script_path(self.arguments.project_config_dir))
        self.shared_validation_compile_button.setText("Remove" if exists else "Add")

    def _update_tabs(self) -> None:
        """Tab titles ("*" for unsaved changes), tooltips and the enabled state of the derived settings."""
        for name, index in self.tab_index.items():
            modified = self.editors[name].document().isModified()
            self.notebook.setTabText(index, f"{name} *" if modified else name)
            tooltip = TAB_TOOLTIPS.get(name, "")
            if name in DERIVED_FILES:
                exists = os.path.exists(self._path(name))
                self.notebook.setTabEnabled(index, exists)
                if not exists:
                    tooltip += DERIVE_TOOLTIP_SUFFIX
            self.notebook.setTabToolTip(index, tooltip)
        unsaved = self.has_unsaved_changes()
        self.tabs.set_tab_title(TAB_SETUP, f"{TAB_SETUP} *" if unsaved else TAB_SETUP)
        self._update_chip()
        self._update_buttons()

    def _update_chip(self) -> None:
        if self.has_unsaved_changes():
            names = [name for name, editor in self.editors.items() if editor.document().isModified()]
            shown = ", ".join(names[:2]) + (f" and {len(names) - 2} more" if len(names) > 2 else "")
            self.header.chip.set_status(widgets.CHIP_WARN, "Unsaved changes: " + shown, "Save with Ctrl+S.")
        else:
            self.header.chip.set_status(*self._test_chip)

    def has_unsaved_changes(self) -> bool:
        return any(editor.document().isModified() for editor in self.editors.values())

    def _on_modification_changed(self) -> None:
        self._update_tabs()
        # unsaved changes in a hidden file are shown, not forgotten
        if not self._loading and self._hidden_unsaved_files():
            self.more_files.set_expanded(True)
        self.more_files.refresh_summary()

    def _on_more_files_toggled(self, expanded: bool) -> None:
        if not expanded and self._hidden_unsaved_files():
            # hidden files with unsaved changes stay in view
            self.more_files.set_expanded(True)
            return
        self.notebook.tabBar().setVisible(expanded)
        if not expanded:
            self.notebook.setCurrentIndex(self.tab_index[MAIN_FILE])

    def _on_current_tab_changed(self, index: int) -> None:
        if index != self.tab_index.get(MAIN_FILE, 0):
            self.more_files.set_expanded(True)
        self._update_buttons()

    def _current_name(self) -> str:
        return SETUP_FILES[self.notebook.currentIndex()]

    def _update_buttons(self) -> None:
        """Test Compilation shows on the compile.sh tab, Derive on the seq_settings.json tab."""
        name = self._current_name()
        self.test_compilation_button.setVisible(name == "compile.sh")
        can_test = os.path.exists(self._path("compile.sh")) and os.path.exists(self._path("seq_settings.json"))
        self.test_compilation_button.setEnabled(can_test and not self._testing)
        self.derive_button.setVisible(name == "seq_settings.json")
        unsaved = self.has_unsaved_changes()
        self.derive_button.setEnabled(not unsaved)
        self.derive_button.setToolTip(DERIVE_DISABLED_TOOLTIP if unsaved else "")
        self._update_shared_incremental_button()

    # ── the shared validation build script ──────────────────────────────────

    def _toggle_shared_validation_compile(self) -> None:
        comp_dir = self.arguments.project_config_dir
        script_path = get_shared_validation_compile_script_path(comp_dir)
        if os.path.exists(script_path):
            if not dialogs.ask_yes_no(
                self,
                "Remove compile_validate.sh",
                "Remove the shared compile_validate.sh?\n\n"
                "validate.sh will then run against the same build as execute.sh, unless a\n"
                "configuration defines its own compile_validate.sh override.",
            ):
                return
            os.remove(script_path)
            message = "Removed shared compile_validate.sh"
        else:
            seed_content = ""
            shared_compile_path = get_shared_compile_script_path(comp_dir)
            if os.path.exists(shared_compile_path):
                with open(shared_compile_path, "r") as f:
                    seed_content = f.read()
            os.makedirs(comp_dir, exist_ok=True)
            write_script_file(script_path, seed_content)
            message = "Added shared compile_validate.sh"
        # only this file is reloaded: the other tabs may hold unsaved changes (this one cannot: without the file it is
        # read-only, and a removed file has nothing left to keep)
        self._load_file(VALIDATION_COMPILE_SCRIPT_NAME)
        self._update_shared_validation_button()
        self._update_tabs()
        self.project_state.publish(ConfigurationsChanged())
        self.status.set(message, widgets.STATUS_OK, reset_ms=2000)

    # ── the shared incremental build script ─────────────────────────────────

    def _shared_incremental_path(self) -> str:
        return self._path(INCREMENTAL_COMPILE_SCRIPT_NAME)

    def _is_incremental_draft(self) -> bool:
        """Whether the editor holds a proposal that is not saved yet (a modified editor of a missing file)."""
        return not os.path.exists(self._shared_incremental_path()) and (
            self.editors[INCREMENTAL_COMPILE_SCRIPT_NAME].document().isModified()
        )

    def _update_shared_incremental_button(self) -> None:
        if os.path.exists(self._shared_incremental_path()):
            text = "Remove"
        else:
            text = "Discard Draft" if self._is_incremental_draft() else "Add"
        self.shared_incremental_compile_button.setText(text)

    def _toggle_shared_incremental_compile(self) -> None:
        """Add the shared incremental build script (a proposal in the editor, written when saved), discard that
        draft, or remove the saved script."""
        path = self._shared_incremental_path()
        editor = self.editors[INCREMENTAL_COMPILE_SCRIPT_NAME]
        if os.path.exists(path):
            if not dialogs.ask_yes_no(
                self,
                "Remove compile_incremental.sh",
                "Remove the shared compile_incremental.sh?\n\n"
                "The compile_incremental.sh overrides of single configurations stay. Every build of a\n"
                "configuration without one then runs compile.sh in full.",
            ):
                return
            os.remove(path)
            # a removed file has nothing left to keep, unsaved edits of it included
            self._load_file(INCREMENTAL_COMPILE_SCRIPT_NAME)
            self._update_tabs()
            self.project_state.publish(ConfigurationsChanged())
            self.status.set("Removed shared compile_incremental.sh", widgets.STATUS_OK, reset_ms=2000)
            return
        if self._is_incremental_draft():
            self._load_file(INCREMENTAL_COMPILE_SCRIPT_NAME)
            self._update_tabs()
            self.status.set("Discarded the proposed compile_incremental.sh", widgets.STATUS_OK, reset_ms=2000)
            return
        # the compile.sh as it is shown (with unsaved changes), else as it is saved
        compile_editor = self.editors["compile.sh"]
        if compile_editor.document().isModified() or os.path.exists(self._path("compile.sh")):
            compile_text = compile_editor.text()
        else:
            compile_text = ""
        draft, found = incremental_draft(compile_text)
        editor.setReadOnly(False)
        editor.set_text(draft)
        editor.document().setModified(True)
        self.notebook.setCurrentIndex(self.tab_index[INCREMENTAL_COMPILE_SCRIPT_NAME])
        self._update_tabs()
        self.status.set(
            (
                "Check the proposed compile_incremental.sh and save it"
                if found
                else "No build line found in compile.sh: write compile_incremental.sh and save it"
            ),
            widgets.STATUS_OK,
        )

    # ── saving ──────────────────────────────────────────────────────────────

    def _save_clicked(self) -> None:
        self.save()

    def save(self) -> bool:
        """Write the changed files (settings as formatted JSON, scripts executable); False on a write error."""
        comp_dir = self.arguments.project_config_dir
        os.makedirs(comp_dir, exist_ok=True)
        saved_files: List[str] = []
        for name, editor in self.editors.items():
            if not editor.document().isModified() or editor.isReadOnly():
                # a placeholder (read-only) is no file content
                continue
            path = os.path.join(comp_dir, name)
            content = editor.text().rstrip()
            if name.endswith(".json"):
                content = format_json_content(content)
            try:
                with open(path, "w") as f:
                    f.write(content)
                if name.endswith(".sh"):
                    os.chmod(path, os.stat(path).st_mode | 0o111)
            except Exception as e:
                self.status.set(f"Error saving file {name}: {e}", widgets.STATUS_FAIL)
                self._update_tabs()
                return False
            editor.document().setModified(False)
            saved_files.append(name)
        self._update_tabs()
        if not saved_files:
            self.status.set("No changes to save")
            return True
        self.status.set(f"Saved {', '.join(saved_files)}", widgets.STATUS_OK, reset_ms=2000)
        self.project_state.publish(ConfigurationsChanged())
        return True

    # ── test compilation ────────────────────────────────────────────────────

    def test_compilation(self) -> None:
        """Compile once with the shown compile.sh and seq_settings.json (saved first); no result is recorded.

        The output goes to the output pane, the outcome to the chip of the header.
        """
        if (
            self.editors["compile.sh"].document().isModified()
            or self.editors["seq_settings.json"].document().isModified()
        ):
            if not self.save():
                return
        for name in ("compile.sh", "seq_settings.json"):
            if not os.path.exists(self._path(name)):
                dialogs.show_error(self, "Missing File", f"{name} not found")
                return

        self._testing = True
        self.test_compilation_button.setEnabled(False)
        self.test_compilation_button.setText("⟳ Testing...")
        self.status.set("Running compilation test...", widgets.STATUS_BUSY)
        self._test_chip = (widgets.CHIP_BUSY, "Compiling…", "")
        self._update_chip()
        self.console.set_text("Running compilation test...\n")
        self.output_requested.emit()
        arguments = self.arguments

        def compile_once(_ctx: WorkContext) -> Optional[Tuple[int, float, str, str]]:
            return run_test_compilation(arguments)

        def handle(event: WorkEvent) -> None:
            if not isinstance(event, WorkFinished):
                return
            result = event.result if event.error is None else None
            if event.error is not None or result is None:
                reason = str(event.error) if event.error is not None else "settings not found"
                self.status.set(f"✗ Compilation test failed: {reason}", widgets.STATUS_FAIL)
                self.console.set_text(f"Compilation test failed: {reason}\n")
                self._test_chip = (widgets.CHIP_ERROR, "Test compilation failed", reason)
            else:
                return_code, elapsed, stdout, stderr = result
                if return_code == 0:
                    self.status.set(f"✓ Compilation successful ({elapsed:.2f}s)", widgets.STATUS_OK)
                    self._test_chip = (widgets.CHIP_OK, f"Compiles ({elapsed:.2f}s)", "")
                else:
                    self.status.set(
                        f"✗ Compilation failed (exit code: {return_code}, {elapsed:.2f}s)", widgets.STATUS_FAIL
                    )
                    self._test_chip = (
                        widgets.CHIP_ERROR,
                        f"Compilation failed (exit code {return_code})",
                        "The output is in the output pane below.",
                    )
                self.console.set_text(describe_compilation_test(return_code, elapsed, stdout, stderr))
            self._testing = False
            self.test_compilation_button.setText(TEST_BUTTON_TEXT)
            self._update_chip()
            self._update_buttons()

        start_work(self, compile_once, handle)

    # ── derive ──────────────────────────────────────────────────────────────

    def derive_settings(self) -> None:
        """Derive dp, hd and par settings from seq_settings.json."""
        try:
            from discopop_library.ProjectManager.utilities.deriveSettingsFiles import derive_settings_files

            derive_settings_files(self.arguments.project_config_dir)
            self.status.set("Derived settings created successfully", widgets.STATUS_OK, reset_ms=2000)
            self.load_files()
            self.project_state.publish(ConfigurationsChanged())
        except Exception as e:
            self.status.set(f"Error deriving settings: {e}", widgets.STATUS_FAIL, reset_ms=3000)
