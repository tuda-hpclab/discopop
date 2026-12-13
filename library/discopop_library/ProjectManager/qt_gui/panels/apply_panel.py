# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The Apply Suggestions stage: writing chosen suggestions into the project's sources, with a preview and an undo.

What happens is in ``services/apply_suggestions.py`` (the patch applicator in the project's ``.discopop``); the panel
only reads the selection, shows the combined diff and asks for the confirmations. The preview, the apply, the undo and
the look at git run on a worker thread (``WorkRunner``); the main window blocks the stage while a job of another stage
runs (:meth:`set_blocked`) and the others while this one writes the sources. After an apply or an undo the panel
publishes ``SourcesChanged``: Build, Profiling and Pattern Detection then show up as stale.
"""

from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QShowEvent
from PySide6.QtWidgets import QLabel, QMenu, QSplitter, QToolButton, QVBoxLayout, QWidget

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.qt_gui.panel import Panel, TabHost
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.suggestion_selector import SuggestionSelector
from discopop_library.ProjectManager.qt_gui.tabs import TAB_PATTERN_DETECTION
from discopop_library.ProjectManager.services import apply_suggestions as service
from discopop_library.ProjectManager.services.applied_patches import problem_text
from discopop_library.ProjectManager.services.apply_transaction import (
    PRE_RESTORE_DIRECTORY,
    Interrupted,
    changed_since_backup,
    interrupted_operation,
    recover_interrupted,
)
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished, WorkRunner
from discopop_library.ProjectManager.services.outside_patches import (
    CONFIRMATION_TITLE,
    apply_confirmation_text,
    outside_project_suggestions,
)
from discopop_library.ProjectManager.services.patches import applied_suggestions, has_patches
from discopop_library.ProjectManager.services.project_state import (
    AutotuningChanged,
    AutotuningFinished,
    ConfigChanged,
    PatternsChanged,
    ProjectState,
    ResultsChanged,
    SourcesChanged,
)
from discopop_library.ProjectManager.services.selections import has_selection
from discopop_library.ProjectManager.services.suggestions import load_suggestions

DESCRIPTION = "Write suggestions into the project sources."
APPLY_TEXT = "Apply to project"
UNDO_TEXT = "Undo applied suggestions"
BEST_TEXT = "Use the autotuner's best combination"
STORAGE_KEY = "apply_scope"
NOTHING_APPLIED = "Nothing applied"
SELECT_HINT = "Select suggestions to see their changes."
NO_SUGGESTIONS_TITLE = "No suggestions"
NO_SUGGESTIONS_TEXT = "Run the Pattern Detection first."
NO_BEST_TOOLTIP = "The autotuner has no result for this configuration."
UNDO_TITLE = "Undo applied suggestions"
FORGET_TEXT = "Forget suggestions whose patch changed\u2026"
FORGET_TITLE = "Forget applied suggestions"
INTERRUPTED_TITLE = "Interrupted"
NO_LONGER_VALID = "The situation changed while checking git; nothing was applied. Apply again."
GIT_TITLE = "Uncommitted changes"
PREVIEW_DELAY_MS = 150


class ApplyPanel(Panel):
    """The Apply Suggestions stage.

    Subscribes to the events that change the suggestions or the autotuner's result; publishes ``SourcesChanged``.
    ``tabs`` is the main window (the banner leads to Pattern Detection).
    """

    def __init__(
        self,
        arguments: ProjectManagerArguments,
        project_state: ProjectState,
        status: StatusLine,
        tabs: TabHost,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(arguments, project_state, status, parent)
        self._tabs = tabs
        self._work_running = False
        self._runner: Optional[WorkRunner] = None
        self._blocked = False
        self._block_reason = ""
        self._offered = False
        self._applied: List[str] = []
        self._preview: Optional[service.Preview] = None
        self._preview_dirty = False
        self._git_generation = 0
        self._interrupted: Optional[Interrupted] = None
        self._writing = False
        self._changed_patches: Dict[str, str] = {}

        self.apply_button = widgets.primary_button(
            APPLY_TEXT, self.apply, tooltip="Write the selected suggestions into the source files"
        )
        self.undo_action = QAction(UNDO_TEXT, self)
        self.undo_action.triggered.connect(lambda _checked=False: self.undo())
        self.more_button = QToolButton()
        self.more_button.setText("⋯")
        self.more_button.setToolTip("More")
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.more_button)
        self.forget_action = QAction(FORGET_TEXT, self)
        self.forget_action.triggered.connect(lambda _checked=False: self.forget())
        self.menu.addAction(self.undo_action)
        self.menu.addAction(self.forget_action)
        self.more_button.setMenu(self.menu)
        self.header = widgets.PanelHeader("Apply Suggestions", DESCRIPTION, [self.more_button, self.apply_button])

        self.no_suggestions_banner = widgets.WarningBanner()
        self.no_suggestions_banner.set_message(NO_SUGGESTIONS_TITLE, NO_SUGGESTIONS_TEXT)
        self.no_suggestions_banner.add_action(
            widgets.primary_button("Go to Pattern Detection", lambda: self._tabs.show_tab(TAB_PATTERN_DETECTION))
        )
        self.git_banner = widgets.WarningBanner()
        self.git_banner.hide()
        self.interrupted_banner = widgets.WarningBanner()
        self.interrupted_banner.hide()
        self.restore_button = widgets.primary_button("Restore", lambda: self.recover(True))
        self.discard_button = widgets.create_button("Discard", lambda: self.recover(False))
        self.interrupted_banner.add_action(self.restore_button)
        self.interrupted_banner.add_action(self.discard_button)
        self.patches_banner = widgets.WarningBanner()
        self.patches_banner.hide()
        self.patches_banner.add_action(widgets.create_button(FORGET_TEXT, lambda: self.forget()))

        self.selector = SuggestionSelector(arguments.dot_dp, STORAGE_KEY, self._on_selection_changed, list_height=140)
        self.best_button = widgets.create_button(BEST_TEXT, self.use_best_combination)
        self.summary_label = widgets.caption_label("")
        self.summary_label.setWordWrap(True)
        section = widgets.FormSection("Suggestions")
        section.add_widget(self.selector)
        section.add_widget(widgets.hbox(self.best_button, self.summary_label, None))

        self.preview_view = widgets.CodeView()
        self.preview_view.setMinimumHeight(120)
        self.preview_note = QLabel("")
        self.preview_note.setWordWrap(True)
        preview_box = QWidget()
        preview_layout = QVBoxLayout(preview_box)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.addWidget(widgets.heading_label("Preview"))
        preview_layout.addWidget(self.preview_note)
        preview_layout.addWidget(self.preview_view, 1)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(section)
        self.splitter.addWidget(preview_box)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.header)
        layout.addWidget(self.no_suggestions_banner)
        layout.addWidget(self.interrupted_banner)
        layout.addWidget(self.patches_banner)
        layout.addWidget(self.git_banner)
        layout.addWidget(self.splitter, 1)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(PREVIEW_DELAY_MS)
        self._preview_timer.timeout.connect(self.update_preview)

        for event_type in (ConfigChanged, PatternsChanged, ResultsChanged, AutotuningChanged, AutotuningFinished):
            project_state.subscribe(event_type, lambda _event: self.refresh())
        project_state.subscribe(SourcesChanged, lambda _event: self.refresh())
        # nothing is selected until the user chooses: unlike the other selectors, this one writes to the sources
        if not has_selection(arguments.dot_dp, STORAGE_KEY):
            self.selector.set_selected_ids([])
        self.refresh()

    # --- display ---

    def refresh(self) -> None:
        """Read the suggestions and what is applied again (small files; git is asked on activation and before an
        apply, in the background)."""
        dot_dp = self.arguments.dot_dp
        self.selector.refresh()
        self._applied = applied_suggestions(dot_dp)
        self._offered = has_patches(dot_dp)
        if not self._work_running:  # while one runs, its marker is its own
            self._interrupted = interrupted_operation(dot_dp)
        self._changed_patches = service.changed_applied_patches(dot_dp)
        self.interrupted_banner.setVisible(self._interrupted is not None)
        if self._interrupted is not None:
            self.interrupted_banner.set_message(
                INTERRUPTED_TITLE,
                f"The {self._interrupted.action} of suggestion(s) {', '.join(self._interrupted.suggestions)} did not "
                "finish. Restore puts the files back as they were before it; Discard keeps what is there, and "
                "the files may stay half-applied.",
            )
        self.patches_banner.setVisible(bool(self._changed_patches))
        if self._changed_patches:
            self.patches_banner.set_message("Patches changed", problem_text(self._changed_patches) + ".")
        self.no_suggestions_banner.setVisible(not self._offered and not self._applied)
        best = service.autotuner_best(dot_dp, self.project_state.current_config)
        self.best_button.setEnabled(bool(best))
        self.best_button.setToolTip("" if best else NO_BEST_TOOLTIP)
        if self._applied:
            self.header.chip.set_status(widgets.CHIP_OK, f"{len(self._applied)} applied: " + ", ".join(self._applied))
        else:
            self.header.chip.set_status(widgets.CHIP_IDLE, NOTHING_APPLIED)
        self._update_buttons()
        self._on_selection_changed()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt's name)
        super().showEvent(event)
        self._check_git()

    def set_blocked(self, blocked: bool, reason: str = "") -> None:
        """A job of another stage runs (``blocked``): the sources must not change meanwhile."""
        self._blocked = blocked
        self._block_reason = reason or "A job is running."
        self._update_buttons()

    def is_writing(self) -> bool:
        """The sources are being written (apply, undo, restore, forget) right now."""
        return self._writing

    def is_blocked(self) -> bool:
        return self._blocked

    def _update_buttons(self) -> None:
        reason = ""
        if self._interrupted is not None:
            reason = "Restore or discard the interrupted operation first."
        elif self._blocked:
            reason = self._block_reason
        elif self._work_running:
            reason = "Working..."
        elif self._preview is not None and self._preview.blocking:
            reason = self._preview.problems()
        self.apply_button.setEnabled(self._offered and not reason)
        self.apply_button.setToolTip(reason or "Write the selected suggestions into the source files")
        undo_reason = ""
        if self._interrupted is not None:
            undo_reason = "Restore or discard the interrupted operation first."
        elif self._blocked:
            undo_reason = self._block_reason
        elif self._work_running:
            undo_reason = "Working..."
        self.undo_action.setEnabled(bool(self._applied) and not undo_reason)
        self.undo_action.setToolTip(undo_reason)
        self.forget_action.setEnabled(bool(self._changed_patches) and not undo_reason)
        for button in (self.restore_button, self.discard_button):
            button.setEnabled(not self._blocked and not self._work_running)

    def selected_ids(self) -> List[str]:
        """The selected suggestions that can still be applied."""
        applied = set(applied_suggestions(self.arguments.dot_dp))
        return [sid for sid in self.selector.get_selected_ids() if sid not in applied]

    def _on_selection_changed(self) -> None:
        ids = self.selector.get_selected_ids()
        approved = service.agent_approved_ids(load_suggestions(self.arguments.dot_dp), ids)
        text = f"{len(ids)} selected"
        if approved:
            text += f", {len(approved)} agent-approved (they rest on an LLM agent's assumptions)"
        self.summary_label.setText(text)
        self._preview_timer.start()

    # --- background work ---

    def _submit(self, work: Callable[[], Any], done: Callable[[Any], None], *, writes: bool = False) -> None:
        """Run ``work`` on a worker thread and ``done(result)`` on the main thread; one at a time. ``writes``: it
        changes the sources, so the sidebar shows the stage as busy and the stages that run the program wait."""
        self._work_running = True
        self._writing = writes
        if writes:
            self.set_busy(True)
        self._update_buttons()

        def handle(event: WorkEvent) -> None:
            if not isinstance(event, WorkFinished):
                return
            self._work_running = False
            self._writing = False
            if writes:
                self.set_busy(False)
            if event.error is not None:
                dialogs.show_error(self, "Apply Suggestions", event.error)
                self.refresh()  # a marker the failed work left shows its banner at once
            else:
                done(event.result)
            self._update_buttons()
            if self._preview_dirty and not self._work_running:
                self.update_preview()

        self._runner = start_work(self, lambda _context: work(), handle)

    def update_preview(self) -> None:
        """Compute the combined diff of the selection on a worker thread and show it (nothing is written)."""
        self._preview_timer.stop()
        if self._work_running:
            self._preview_dirty = True
            return
        self._preview_dirty = False
        ids = self.selector.get_selected_ids()
        if not ids:
            self._preview = None
            self.preview_note.setText(SELECT_HINT)
            self.preview_view.set_code("")
            self._update_buttons()
            return
        self.preview_note.setText("Computing...")
        self._submit(lambda: service.preview(self.arguments, ids), lambda result: self._show_preview(ids, result))

    def _show_preview(self, ids: List[str], result: service.Preview) -> None:
        if ids != self.selector.get_selected_ids():
            self._preview_dirty = True  # the selection changed meanwhile
            return
        self._preview = result
        notes = []
        if result.already_applied:
            notes.append("Already applied, left out: " + ", ".join(result.already_applied) + ".")
        if result.problems():
            notes.append(result.problems())
        self.preview_note.setText(" ".join(notes))
        if result.diff:
            self.preview_view.set_diff(result.diff)
        else:
            self.preview_view.set_code(service.NOTHING_TO_SHOW)

    def _check_git(self) -> None:
        """Look at git for uncommitted changes (of the files the selection patches) in the background."""
        self._git_generation += 1
        generation = self._git_generation
        root = self.arguments.project_root
        dot_dp = self.arguments.dot_dp
        ids = self.selector.get_selected_ids()

        def work() -> Optional[str]:
            files = service.suggestion_target_files(dot_dp, ids) if ids else []
            return service.uncommitted_changes_warning(root, files)

        def handle(event: WorkEvent) -> None:
            if isinstance(event, WorkFinished) and event.error is None and generation == self._git_generation:
                self._show_git_warning(event.result)

        start_work(self, lambda _context: work(), handle)

    def _show_git_warning(self, warning: Optional[str]) -> None:
        self.git_banner.setVisible(warning is not None)
        if warning is not None:
            self.git_banner.set_message(GIT_TITLE, warning)

    # --- actions ---

    def use_best_combination(self) -> None:
        """Select the combination the autotuner found best for the selected configuration."""
        self.selector.set_selected_ids(service.autotuner_best(self.arguments.dot_dp, self.project_state.current_config))

    def apply(self) -> None:
        if self._blocked or self._work_running:
            return
        ids = self.selected_ids()
        if not ids:
            self.status.set(service.NOTHING_TO_APPLY, widgets.STATUS_IDLE, reset_ms=5000)
            return
        outside = outside_project_suggestions(self.arguments.dot_dp, ids)
        if outside and not dialogs.ask_yes_no(self, CONFIRMATION_TITLE, apply_confirmation_text(outside)):
            return
        root = self.arguments.project_root
        files = service.suggestion_target_files(self.arguments.dot_dp, ids)
        # git is asked right before the apply, not from an earlier look
        self._submit(
            lambda: service.uncommitted_changes_warning(root, files),
            lambda warning: self._after_git_check(ids, bool(outside), warning),
        )

    def _may_continue(self, ids: List[str]) -> bool:
        """Whether the selection is still the one asked for and no other stage started a job meanwhile (the git check
        and its question take time)."""
        if self._blocked or self._work_running or self._interrupted is not None:
            self.status.set(NO_LONGER_VALID, widgets.STATUS_FAIL, reset_ms=8000)
            return False
        if self.selected_ids() != ids:
            self.status.set(NO_LONGER_VALID, widgets.STATUS_FAIL, reset_ms=8000)
            return False
        return True

    def _after_git_check(self, ids: List[str], allow_outside: bool, warning: Optional[str]) -> None:
        self._show_git_warning(warning)
        if not self._may_continue(ids):
            return
        if warning is not None:
            if not dialogs.ask_yes_no(self, GIT_TITLE, warning + "\n\nApply anyway?"):
                return
            if not self._may_continue(ids):  # the question is modal, but the events go on
                return
        self._submit(
            lambda: service.apply_selection(self.arguments, ids, allow_outside_project=allow_outside),
            lambda outcome: self._after_change(outcome.message(), outcome.ok, outcome.log, outcome.committed),
            writes=True,
        )

    def undo(self) -> None:
        if self._blocked or self._work_running:
            return
        applied = applied_suggestions(self.arguments.dot_dp)
        if not applied:
            return
        if self._changed_patches:
            self.forget()  # these cannot be undone: offer to forget them first
            return
        question = (
            f"This takes {len(applied)} suggestion(s) out of the project sources: {', '.join(applied)}.\n\n"
            "All suggestions applied to them are reverted, also those applied outside the GUI."
        )
        if not dialogs.ask_yes_no(self, UNDO_TITLE, question):
            return
        self._submit(
            lambda: service.undo_applied(self.arguments),
            lambda outcome: self._after_change(outcome.message(), outcome.ok, outcome.log, bool(outcome.undone)),
            writes=True,
        )

    def _after_change(self, message: str, ok: bool, log: str, changed: bool) -> None:
        self.status.set(message, widgets.STATUS_OK if ok else widgets.STATUS_FAIL, reset_ms=8000)
        if not ok:
            dialogs.show_error(self, "Apply Suggestions", message + ("\n\n" + log.strip() if log.strip() else ""))
        if changed:
            self.project_state.publish(SourcesChanged())
        else:
            self.refresh()

    def forget(self) -> None:
        """Drop the suggestions whose patch changed or no longer exists from the record (after a confirmation)."""
        if self._blocked or self._work_running:
            return
        problems = service.changed_applied_patches(self.arguments.dot_dp)
        if not problems:
            return
        question = (
            problem_text(problems)
            + ", so they cannot be undone.\n\nForget them? The sources keep their changes, and you have to revert "
            "them yourself (for example with git)."
        )
        if not dialogs.ask_yes_no(self, FORGET_TITLE, question):
            return
        ids = list(problems)
        self._submit(
            lambda: service.forget_applied(self.arguments, ids),
            lambda message: self._after_change(message, True, "", True),
            writes=True,
        )

    def recover(self, restore_files: bool) -> None:
        """Deal with an interrupted apply / undo: restore the files from its backup, or discard the backup."""
        if self._blocked or self._work_running or self._interrupted is None:
            return
        interrupted = self._interrupted
        what = (
            f"the interrupted {interrupted.action} of suggestion(s) {', '.join(interrupted.suggestions)}"
            if not interrupted.unknown
            else "the interrupted operation"
        )
        if restore_files:
            question = f"Restore the files of {what}?"
            edited = changed_since_backup(self.arguments.dot_dp)
            if edited:
                question += (
                    " Differing from the backup (patched, or edited since the interruption): "
                    + ", ".join(edited)
                    + ". Their current content is saved to .discopop/"
                    + PRE_RESTORE_DIRECTORY
                    + "."
                )
        else:
            question = f"Discard the backup of {what}? The files may stay half-applied."
        if not dialogs.ask_yes_no(self, INTERRUPTED_TITLE, question):
            return

        def done(problems: List[str]) -> None:
            if problems:
                self._after_change("Could not restore: " + ", ".join(problems), False, "", True)
            else:
                self._interrupted = None
                self._after_change("Restored the files." if restore_files else "Discarded the backup.", True, "", True)

        self._submit(lambda: recover_interrupted(self.arguments.dot_dp, restore_files), done, writes=True)
