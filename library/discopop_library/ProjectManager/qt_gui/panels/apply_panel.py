# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The Apply Suggestions stage: writing chosen suggestions into the project's sources, with a preview and an undo.

What happens is in ``services/apply_suggestions.py`` (the patch applicator in the project's ``.discopop``); the panel
only reads the selection, shows the combined diff and asks for the confirmations. After an apply or an undo it
publishes ``SourcesChanged``: Build, Profiling and Pattern Detection then show up as stale.
"""

from typing import List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QLabel, QMenu, QSplitter, QToolButton, QVBoxLayout, QWidget

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.panel import Panel, TabHost
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.suggestion_selector import SuggestionSelector
from discopop_library.ProjectManager.qt_gui.tabs import TAB_PATTERN_DETECTION
from discopop_library.ProjectManager.services import apply_suggestions as service
from discopop_library.ProjectManager.services.outside_patches import (
    CONFIRMATION_TITLE,
    apply_confirmation_text,
    outside_project_suggestions,
)
from discopop_library.ProjectManager.services.patches import has_patches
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
        self.menu.addAction(self.undo_action)
        self.more_button.setMenu(self.menu)
        self.header = widgets.PanelHeader("Apply Suggestions", DESCRIPTION, [self.more_button, self.apply_button])

        self.no_suggestions_banner = widgets.WarningBanner()
        self.no_suggestions_banner.set_message(NO_SUGGESTIONS_TITLE, NO_SUGGESTIONS_TEXT)
        self.no_suggestions_banner.add_action(
            widgets.primary_button("Go to Pattern Detection", lambda: self._tabs.show_tab(TAB_PATTERN_DETECTION))
        )
        self.git_banner = widgets.WarningBanner()
        self.git_banner.hide()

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
        """Read the suggestions, what is applied and the state of the project again."""
        dot_dp = self.arguments.dot_dp
        self.selector.refresh()
        applied = service.applied_suggestions(dot_dp)
        offered = has_patches(dot_dp)
        self.no_suggestions_banner.setVisible(not offered and not applied)
        self.apply_button.setEnabled(offered)
        self.undo_action.setEnabled(bool(applied))
        best = service.autotuner_best(dot_dp, self.project_state.current_config)
        self.best_button.setEnabled(bool(best))
        self.best_button.setToolTip("" if best else NO_BEST_TOOLTIP)
        if applied:
            self.header.chip.set_status(widgets.CHIP_OK, f"{len(applied)} applied: " + ", ".join(applied))
        else:
            self.header.chip.set_status(widgets.CHIP_IDLE, NOTHING_APPLIED)
        warning = service.uncommitted_changes_warning(self.arguments.project_root)
        self.git_banner.setVisible(warning is not None)
        if warning is not None:
            self.git_banner.set_message("Uncommitted changes", warning)
        self._on_selection_changed()

    def selected_ids(self) -> List[str]:
        """The selected suggestions that can still be applied."""
        applied = set(service.applied_suggestions(self.arguments.dot_dp))
        return [sid for sid in self.selector.get_selected_ids() if sid not in applied]

    def _on_selection_changed(self) -> None:
        ids = self.selector.get_selected_ids()
        approved = service.agent_approved_ids(load_suggestions(self.arguments.dot_dp), ids)
        text = f"{len(ids)} selected"
        if approved:
            text += f", {len(approved)} agent-approved (they rest on an LLM agent's assumptions)"
        self.summary_label.setText(text)
        self._preview_timer.start()

    def update_preview(self) -> None:
        """Show the combined diff of the selection (nothing is written)."""
        self._preview_timer.stop()
        ids = self.selector.get_selected_ids()
        if not ids:
            self.preview_note.setText(SELECT_HINT)
            self.preview_view.set_code("")
            return
        result = service.preview(self.arguments, ids)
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

    # --- actions ---

    def use_best_combination(self) -> None:
        """Select the combination the autotuner found best for the selected configuration."""
        self.selector.set_selected_ids(service.autotuner_best(self.arguments.dot_dp, self.project_state.current_config))

    def apply(self) -> None:
        ids = self.selected_ids()
        if not ids:
            self.status.set(service.NOTHING_TO_APPLY, widgets.STATUS_IDLE, reset_ms=5000)
            return
        outside = outside_project_suggestions(self.arguments.dot_dp, ids)
        if outside and not dialogs.ask_yes_no(self, CONFIRMATION_TITLE, apply_confirmation_text(outside)):
            return
        outcome = service.apply_selection(self.arguments, ids, allow_outside_project=bool(outside))
        self._after_change(outcome.message(), outcome.ok, outcome.log, bool(outcome.applied))

    def undo(self) -> None:
        if not service.applied_suggestions(self.arguments.dot_dp):
            return
        outcome = service.undo_applied(self.arguments)
        self._after_change(outcome.message(), outcome.ok, outcome.log, bool(outcome.undone))

    def _after_change(self, message: str, ok: bool, log: str, changed: bool) -> None:
        self.status.set(message, widgets.STATUS_OK if ok else widgets.STATUS_FAIL, reset_ms=8000)
        if not ok:
            dialogs.show_error(self, "Apply Suggestions", message + ("\n\n" + log.strip() if log.strip() else ""))
        if changed:
            self.project_state.publish(SourcesChanged())
        else:
            self.refresh()
