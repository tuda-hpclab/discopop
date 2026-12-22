# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The Blocker Resolution tab: an LLM agent resolves the blockers of the unsure suggestions of the pattern detection.

Runs ``discopop_blocker_resolution`` (``BlockerResolution``) as a subprocess, built like the Patch Repair tab; what the
tab shows is computed by ``services/blocker_resolution_view.py``. An approval is the agent's judgement, not DiscoPoP's
analysis: it is used by the other stages once published (``BlockerResolution/publish.py``): at the end of a run unless
"Use approvals right away" is off, or by "Use approved suggestions", which the user confirms after reading the
assumption it rests on. "Withdraw" takes it back.
"""

import queue
from typing import Any, Dict, List, Optional, Set, Tuple

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from discopop_library.BlockerResolution.BlockerResolutionArguments import DEFAULT_AGENT_JOBS
from discopop_library.PatchRepair.PatchRepairArguments import DEFAULT_HOTSPOT_TYPES
from discopop_library.ProjectManager.plots.data import split_progress_events
from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui.help_dialogs import text_help_button
from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import QtJobAdapter
from discopop_library.ProjectManager.qt_gui.llm_agent_panel import LlmAgentPanel
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.services import blocker_resolution_view as view
from discopop_library.ProjectManager.services.commands import blocker_resolution_command
from discopop_library.ProjectManager.services.jobs import (
    CancelPolicy,
    JobEvent,
    JobFailedToStart,
    JobFinished,
    JobOutput,
    JobRunner,
    JobSpec,
)
from discopop_library.ProjectManager.services.project_state import (
    AutotuningChanged,
    HotspotsChanged,
    PatternsChanged,
    ProjectState,
    ResultsChanged,
)
from discopop_library.ProjectManager.services.requests import BlockerResolutionRequest
from discopop_library.ProjectManager.services.text import clean_ansi_output
from discopop_library.BlockerResolution import mode_settings
from discopop_library.BlockerResolution.modes import MODE_DESCRIPTIONS, MODES, OPTIMISTIC
from discopop_library.ProjectManager.qt_gui.mode_settings_dialog import OPTIMISTIC_HINT
from discopop_library.BlockerResolution.results import PROGRESS_PREFIX

RUN_TEXT = "Run Blocker Resolution"
_SETTINGS_WIDTH = 480
DESCRIPTION = "An LLM agent resolves the blockers of loops DiscoPoP did not suggest; approvals rest on its assumptions."
DESCRIPTION_TOOLTIP = (
    "An LLM agent resolves the blockers of loops DiscoPoP did not suggest, adding the clauses and changes they "
    "need. An approval rests on the agent's assumption, not on DiscoPoP's analysis."
)
MODES_HINT = "How far results may differ from the sequential program; hover for details."
REVIEW_HINT = "A fresh conversation reads the changes in a read-only copy."
REVIEW_TOOLTIP = (
    "A fresh conversation reads the changes in a read-only copy; if it disagrees, the suggestion is rejected."
)
ESCALATE_HINT = "Loops of hotspot type YES are tried in each selected mode, the strictest first."
ESCALATE_TOOLTIP = (
    "Loops of hotspot type YES are worth more agent calls: they are checked in each selected mode, from the "
    "strictest one, until one approves, so that an approval keeps the results identical where it can. Modes "
    "that are not selected are left out. Without hotspot results every loop counts as YES, and none is "
    "checked twice."
)
TOOLS_HINT = "Side effects and reasons for missing suggestions, read-only."
TOOLS_TOOLTIP = (
    "The side effects of functions and why DiscoPoP did not parallelize the lines, through "
    "discopop_mcp_server (read-only), if it is installed."
)
USE_HINT = "Approvals are used when the run ends; Withdraw takes one back."
USE_TOOLTIP = (
    "Approved suggestions are put into use when the run ends (their patches go to patch_generator/, marked "
    "with the assumption they rest on). Withdraw takes one back. Off: nothing is used until "
    '"Use approved suggestions".'
)
HOTSPOT_TYPES_HINT = "NO is skipped by default to save agent cost; without hotspot results all count as YES."
HOTSPOT_TYPES_TOOLTIP = (
    "NO suggestions are skipped by default to save time and agent cost. "
    "Without hotspot results every suggestion counts as YES. Ids named above are checked regardless."
)
BUDGET_TOOLTIP = (
    "A prompt is an independent attempt with a fresh conversation and a fresh copy of the project; a "
    "retry is a follow-up turn in the same conversation, told what was wrong."
)
NOT_RUN_TEXT = "Not run yet"
NO_RESULTS_TEXT = "No blocker resolution run yet."
NO_UNSURE_TEXT = (
    "No unsure suggestions. Run the Pattern Detection with unsure suggestions "
    "(discopop_explorer --unsure-suggestions) first."
)
STALE_TEXT = "Results of an earlier explorer run"
STALE_DETAIL = (
    "The pattern detection ran again since this run, so an id may now name another loop. "
    "Run the blocker resolution again before using its approvals."
)
# the exit code of a run the check aborted because the project itself changed (BlockerResolution/run.py)
ABORTED_RETURNCODE = 2

_TONE_COLORS = {
    view.TONE_IDLE: widgets.STATUS_IDLE,
    view.TONE_BUSY: widgets.STATUS_BUSY,
    view.TONE_OK: widgets.STATUS_OK,
    view.TONE_FAIL: widgets.STATUS_FAIL,
    view.TONE_STOP: widgets.STATUS_STOP,
}
_CHIP_LEVELS = {
    view.TONE_IDLE: widgets.CHIP_IDLE,
    view.TONE_BUSY: widgets.CHIP_BUSY,
    view.TONE_OK: widgets.CHIP_OK,
    view.TONE_FAIL: widgets.CHIP_ERROR,
    view.TONE_STOP: widgets.CHIP_WARN,
}
_COST_COLUMN = view.COLUMNS.index("Cost")


MODES_HELP = (
    "How far the results of an approval may differ from the sequential program, and what it may assume: "
    "accurate - identical; rounding - floating-point operations in another order; relaxed - also other "
    "random numbers of the same distributions, another order of elements nothing depends on, another choice "
    "on ties, and changes outside the loop for problems that are no listed blockers; optimistic - as relaxed, "
    "and an approval may rest on assumptions the code does not prove (listed with it). Every approval declares "
    "its differences and is marked with the mode they fit in. relaxed and optimistic need a validate.sh that "
    "does not compare the results exactly but catches wrong ones."
)


class BlockerResolutionPanel(LlmAgentPanel):
    """The Blocker Resolution tab.

    Subscribes to ``PatternsChanged`` (a new pattern detection brings other unsure suggestions and makes the results
    stale). Publishes ``ResultsChanged`` after a check run (the sidebar shows its state) and ``PatternsChanged``,
    ``AutotuningChanged`` and ``ResultsChanged`` after approvals were put into use or withdrawn: they are suggestions
    of the other stages then.
    """

    output_title = "Blocker Resolution"
    # the check refuses backend and model alone when several connections are stored

    def __init__(
        self,
        arguments: ProjectManagerArguments,
        project_state: ProjectState,
        status: StatusLine,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(arguments, project_state, status, parent)
        self.running = False
        self._job: Optional[JobRunner] = None
        # results.json as it currently stands, keyed by suggestion id (as a string)
        self._records: Dict[str, Dict[str, Any]] = {}
        self._stale = False
        # (id, hotspot type) of the suggestions the last run skipped by the hotspot filter
        self._skipped: List[Tuple[str, str]] = []
        # hotspot class (YES, MAYBE, NO) of the unsure suggestions a hotspot loop starts in
        self._hotspots: Dict[str, str] = {}
        self._unsure: Dict[str, view.UnsureEntry] = {}
        self._file_mapping: Dict[int, str] = {}
        self._published: List[str] = []
        # whether the running check puts its approvals into use
        self._used_approvals = True
        # the number of suggestions the running check announced
        self._total = 0
        # the suggestions being checked right now, and how many are finished
        self._active: Set[int] = set()
        self._done = 0

        self.console = self.make_console()
        self.run_button = widgets.RunStopButton(RUN_TEXT, self._run, self._stop)
        self.run_button.setEnabled(False)
        self.header = widgets.PanelHeader(
            "Blocker Resolution",
            DESCRIPTION,
            [
                text_help_button(self, "Blocker Resolution", DESCRIPTION_TOOLTIP + "\n\nModes\n" + MODES_HELP),
                self.run_button,
            ],
        )
        self.header.chip.set_status(widgets.CHIP_IDLE, NOT_RUN_TEXT)
        self._build_agent_settings()
        self._build_check_settings()
        self._build_scope()
        self._build_advanced()

        column = QWidget()
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(0, 0, 0, 0)
        column_layout.addWidget(self._agent_box)
        column_layout.addWidget(self._check_box)
        column_layout.addWidget(self._scope_box)
        column_layout.addWidget(self._advanced)
        self.splitter = widgets.SettingsSplitter(column, self._build_results(), _SETTINGS_WIDTH)
        self.header.add_action(self.splitter.toggle_button, 0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.header)
        layout.addWidget(self.splitter, 1)

        project_state.subscribe(PatternsChanged, lambda _event: self._on_patterns_changed())
        # the hotspot column follows new hotspot results
        project_state.subscribe(HotspotsChanged, lambda _event: self._reload_unsure())
        self.reload_connections()
        self._update_budget()
        self._reload_unsure()
        self._update_ui()
        self._load_results_from_file()
        self._show_loaded_summary()
        # no results.json yet means nothing rendered the detail panes, which would leave them blank rather than
        # saying why
        self._on_row_selected()

    # ── construction ────────────────────────────────────────────────────────

    def _build_agent_settings(self) -> None:
        self._agent_box = self.build_llm_agent_section(
            "Empty: the default model. Any model the backend accepts can be typed."
        )

    def _build_check_settings(self) -> None:
        self.review_check = QCheckBox("Have every approval reviewed by a second agent call")
        self.review_check.setChecked(True)
        # one check box per mode: the widest selected one is the mode of the run, the hot loops climb through the
        # selected ones; optimistic is opt-in
        self.mode_checks: Dict[str, QCheckBox] = {}
        # the project's defaults (Settings > Blocker resolution modes), otherwise DiscoPoP's
        default_modes = mode_settings.default_modes(self.arguments.dot_dp)
        for mode in MODES:
            check = QCheckBox(mode)
            check.setToolTip(MODE_DESCRIPTIONS[mode] + "\n\n" + MODES_HELP)
            check.setChecked(mode in default_modes)
            check.toggled.connect(lambda _checked: self._update_mode_hint())
            self.mode_checks[mode] = check
        self.optimistic_hint = widgets.caption_label(OPTIMISTIC_HINT)
        self.optimistic_hint.setToolTip(MODE_DESCRIPTIONS[OPTIMISTIC])
        self.escalate_check = QCheckBox("Check hot loops in each selected mode, the strictest first")
        self.escalate_check.setChecked(True)
        self.use_check = QCheckBox("Use approvals right away")
        self.use_check.setChecked(True)
        self.tools_check = QCheckBox("Give the agent DiscoPoP's data (MCP)")
        self.tools_check.setChecked(True)
        self.review_check.toggled.connect(lambda _checked: self._update_budget())

        section = widgets.FormSection("Check")
        mode_hint = section.add_row(
            "Modes:",
            widgets.vbox(widgets.hbox(*self.mode_checks.values(), None, spacing=20), self.optimistic_hint, spacing=2),
            MODES_HINT,
        )
        assert mode_hint is not None
        self.mode_caption = mode_hint
        self._update_mode_hint()
        # what the standard path rarely changes: behind a toggle with a summary
        options = widgets.FormSection()
        for check, hint, tooltip in (
            (self.review_check, REVIEW_HINT, REVIEW_TOOLTIP),
            (self.escalate_check, ESCALATE_HINT, ESCALATE_TOOLTIP),
            (self.tools_check, TOOLS_HINT, TOOLS_TOOLTIP),
            (self.use_check, USE_HINT, USE_TOOLTIP),
        ):
            check.setToolTip(tooltip)
            options.add_widget(check, hint)
        self.check_options = widgets.CollapsibleSection(
            "More options", options, summary="review, hot loops, DiscoPoP's data, use right away"
        )
        self.check_options.set_summary_provider(self._check_options_summary)
        for check in (self.review_check, self.escalate_check, self.tools_check, self.use_check):
            check.toggled.connect(lambda _checked: self.check_options.refresh_summary())
        section.add_widget(self.check_options)
        self._check_box = section

    def _build_scope(self) -> None:
        self.scope_edit = QLineEdit()
        self.scope_edit.setPlaceholderText("all, or e.g. 12,15-18")
        self.scope_edit.textChanged.connect(lambda _text: self._update_scope_caption())
        self.max_spin = QSpinBox()
        self.max_spin.setRange(0, 10000)
        self.max_spin.setSpecialValueText("no limit")
        self.max_spin.setValue(0)
        # as in the Patch Repair tab: NO is unchecked by default, a cold loop is not worth the agent calls
        default_types = [t.strip() for t in DEFAULT_HOTSPOT_TYPES.split(",")]
        self.hotspot_checks: Dict[str, QCheckBox] = {}
        for htype in ["yes", "maybe", "no"]:
            check = QCheckBox(htype.upper())
            check.setChecked(htype in default_types)
            check.setToolTip(HOTSPOT_TYPES_TOOLTIP)
            self.hotspot_checks[htype] = check

        section = widgets.FormSection("Suggestion Scope")
        scope_hint = section.add_row("Considered Suggestions:", self.scope_edit, " ", stretch_field=True)
        assert scope_hint is not None
        self.scope_caption = scope_hint
        self.scope_caption.setWordWrap(True)
        section.add_row(
            "Hotspot types:",
            widgets.hbox(*self.hotspot_checks.values(), None, spacing=20),
            HOTSPOT_TYPES_HINT,
        )
        section.add_row("Max. suggestions:", self.max_spin, "Check at most this many of the selected ones.")
        self._scope_box = section

    def _build_advanced(self) -> None:
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(10, 7200)
        self.timeout_spin.setSingleStep(30)
        self.timeout_spin.setValue(600)
        self.prompts_spin = QSpinBox()
        self.prompts_spin.setRange(1, 10)
        self.prompts_spin.setValue(2)
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 10)
        self.retries_spin.setValue(2)
        self.prompts_spin.valueChanged.connect(lambda _value: self._update_budget())
        self.retries_spin.valueChanged.connect(lambda _value: self._update_budget())
        self.jobs_spin = QSpinBox()
        self.jobs_spin.setRange(0, 64)
        self.jobs_spin.setSpecialValueText("all")
        self.jobs_spin.setValue(DEFAULT_AGENT_JOBS)
        self.log_level_combo = widgets.log_level_selector("WARNING")

        section = widgets.FormSection()
        section.add_row(
            "Parallel agents:",
            self.jobs_spin,
            "Suggestions checked at the same time. More finish sooner, but reach the rate limits of the model sooner.",
        )
        section.add_row("Agent timeout (s):", self.timeout_spin)
        budget_hint = section.add_row(
            "Prompts / retries:",
            widgets.hbox(
                self.prompts_spin,
                widgets.caption_label("prompts"),
                12,
                self.retries_spin,
                widgets.caption_label("retries"),
                None,
            ),
            " ",
        )
        assert budget_hint is not None
        self.budget_label = budget_hint
        for spin in (self.prompts_spin, self.retries_spin):
            spin.setToolTip(BUDGET_TOOLTIP)
        budget_hint.setToolTip(BUDGET_TOOLTIP)
        section.add_row("Log level:", self.log_level_combo)
        self._advanced = widgets.CollapsibleSection(
            "Advanced", section, summary="parallel agents, agent timeout, prompts, retries, log level"
        )
        self._advanced.set_summary_provider(self._advanced_summary)
        for spin in (self.jobs_spin, self.timeout_spin, self.prompts_spin, self.retries_spin):
            spin.valueChanged.connect(lambda _value: self._advanced.refresh_summary())
        self.log_level_combo.currentTextChanged.connect(lambda _text: self._advanced.refresh_summary())

    def _build_results(self) -> QTabWidget:
        notebook = QTabWidget()

        self.table = QTableWidget(0, len(view.COLUMNS))
        self.table.setHorizontalHeaderLabels(list(view.COLUMNS))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        # several approvals can be put into use (or withdrawn) at once
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        # Suggestion, Location, Blockers, Hotspot, State, Mode, Result differences, Tool calls, Review, Model
        for column, width in enumerate((80, 130, 70, 75, 110, 260, 130, 75, 75, 120)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(column, width)
        header.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._on_row_selected)

        self.assumption_label = QLabel("")
        self.assumption_label.setWordWrap(True)
        self.assumption_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.publish_button = widgets.primary_button("Use approved suggestions", self._publish)
        self.withdraw_button = widgets.create_button("Withdraw", self._withdraw)
        self.publish_button.setToolTip(
            "Copy the approved patches to patch_generator/, where the patch applicator, the autotuner and the other "
            "stages find them, marked as agent-approved. " + view.AGENT_NOTE
        )
        self.withdraw_button.setToolTip("Remove approvals that are in use from patch_generator/ again.")
        results_page = QWidget()
        results_layout = QVBoxLayout(results_page)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.addWidget(self.table, 1)
        results_layout.addWidget(widgets.caption_label(view.AGENT_NOTE + " Nothing is used until you say so."))
        results_layout.addWidget(self.assumption_label)
        results_layout.addLayout(widgets.hbox(self.publish_button, self.withdraw_button, None))

        # an empty table says what to do instead of showing bare column headers
        self.empty_label = widgets.empty_state_label(NO_RESULTS_TEXT)
        self.results_stack = QStackedWidget()
        self.results_stack.addWidget(self.empty_label)
        self.results_stack.addWidget(results_page)
        self._results_page = results_page
        # the suggestions the last run skipped by the hotspot filter; shown even if it checked none
        self.skipped_label = widgets.caption_label("")
        self.skipped_label.setWordWrap(True)
        self.skipped_label.setVisible(False)
        results_tab = QWidget()
        results_tab_layout = QVBoxLayout(results_tab)
        results_tab_layout.setContentsMargins(0, 0, 0, 0)
        results_tab_layout.addWidget(self.results_stack, 1)
        results_tab_layout.addWidget(self.skipped_label)
        notebook.addTab(results_tab, "Results")

        # which suggestion is shown is the one selected in the Results tab
        self.details_view = widgets.CodeView(wrap=True)
        notebook.addTab(self.details_view, "Details")

        self.patch_combo = QComboBox()
        self.patch_combo.setMinimumContentsLength(20)
        self.patch_combo.activated.connect(lambda _index: self._show_patch())
        self.patch_view = widgets.CodeView()
        patch_tab = QWidget()
        patch_layout = QVBoxLayout(patch_tab)
        patch_layout.addLayout(widgets.hbox(QLabel("File:"), self.patch_combo, None))
        patch_layout.addWidget(self.patch_view, 1)
        notebook.addTab(patch_tab, "Patch")

        self.transcript_combo = QComboBox()
        self.transcript_combo.setMinimumContentsLength(24)
        self.transcript_combo.activated.connect(lambda _index: self._show_transcript())
        self.transcript_view = widgets.CodeView(wrap=True)
        transcript_tab = QWidget()
        transcript_layout = QVBoxLayout(transcript_tab)
        transcript_layout.addLayout(widgets.hbox(QLabel("File:"), self.transcript_combo, None))
        transcript_layout.addWidget(
            widgets.caption_label(
                "Per agent call: the prompt, the answer and the tool calls (*_tools.txt: what it read, searched for "
                "and changed)."
            )
        )
        transcript_layout.addWidget(self.transcript_view, 1)
        notebook.addTab(transcript_tab, "Transcript")
        self.notebook = notebook
        return notebook

    def output_console(self) -> widgets.OutputConsole:
        return self.console

    # ── state ───────────────────────────────────────────────────────────────

    def _update_budget(self) -> None:
        self.budget_label.setText(
            view.budget_text(self.prompts_spin.value(), self.retries_spin.value(), self.review_check.isChecked())
        )
        widgets.set_label_color(self.budget_label, widgets.STATUS_IDLE)

    def _on_patterns_changed(self) -> None:
        """A pattern detection ran: other unsure suggestions, and the results may belong to the earlier run."""
        self._reload_unsure()
        self._update_ui()
        if not self.running:
            self._load_results_from_file()
            self._show_loaded_summary()

    def _reload_unsure(self) -> None:
        self._unsure = view.load_unsure(self.arguments.dot_dp)
        self._file_mapping = view.read_file_mapping(self.arguments.dot_dp)
        self._update_scope_caption()
        self._hotspots = view.hotspot_classes(self.arguments.dot_dp, self._unsure)
        # the candidates are rows of the table before they have a result
        self._refresh_table()

    def _available_ids(self) -> List[str]:
        return sorted(self._unsure, key=view.sort_key)

    def _update_scope_caption(self) -> None:
        available = self._available_ids()
        self.scope_caption.setText(view.scope_text(view.parse_scope(self.scope_edit.text(), available), available))
        widgets.set_label_color(self.scope_caption, widgets.STATUS_IDLE)

    def _update_ui(self) -> None:
        """Enable the run button only once there are unsure suggestions to check."""
        if self.running:
            return
        self.run_button.setEnabled(view.has_unsure_suggestions(self.arguments.dot_dp))
        self._update_publish_buttons()

    def _set_summary(self, text: str, tone: str) -> None:
        """Show the outcome in the header chip: the first sentence as the chip, the rest behind "Details"."""
        first, _separator, rest = text.partition(". ")
        if rest:
            self.header.chip.set_status(_CHIP_LEVELS[tone], first, rest)
        else:
            self.header.chip.set_status(_CHIP_LEVELS[tone], text)

    def _show_loaded_summary(self) -> None:
        """The chip for the results on disk: stale, or what they hold."""
        if not view.has_unsure_suggestions(self.arguments.dot_dp) and not self._records:
            self.header.chip.set_status(widgets.CHIP_IDLE, "No unsure suggestions", NO_UNSURE_TEXT)
            return
        if not self._records and not self._skipped:
            self.header.chip.set_status(widgets.CHIP_IDLE, NOT_RUN_TEXT)
            return
        if self._stale:
            self.header.chip.set_status(widgets.CHIP_WARN, STALE_TEXT, STALE_DETAIL)
            return
        approved = len(view.approved_ids(self._records))
        self.header.chip.set_status(
            widgets.CHIP_OK if approved else widgets.CHIP_IDLE,
            str(len(self._records))
            + " checked, "
            + str(approved)
            + " approved"
            + (", " + str(len(self._skipped)) + " skipped (cold)" if self._skipped else ""),
            view.AGENT_NOTE,
        )

    # ── running ─────────────────────────────────────────────────────────────

    def _run(self) -> None:
        if self.running:
            dialogs.show_error(self, "Already Running", "The blocker resolution is already running.")
            return
        self._reload_unsure()
        if not self._unsure:
            dialogs.show_error(self, "No Unsure Suggestions", NO_UNSURE_TEXT)
            return
        if self._connection_problem:
            # the check would fail on it before checking anything
            dialogs.show_error(self, "LLM Connection", self._connection_problem)
            return
        request = self._snapshot_request()
        if not request.modes:
            dialogs.show_error(self, "No Mode Selected", "Select at least one mode under Check > Modes.")
            return
        self._used_approvals = request.use_approved
        if request.suggestion_ids is not None and not request.suggestion_ids:
            dialogs.show_error(
                self,
                "No Suggestion Selected",
                "None of the ids in the scope is an unsure suggestion. Available: " + ", ".join(self._available_ids()),
            )
            return

        self.running = True
        self.run_button.set_running(True)
        self.set_busy(True)
        self._update_publish_buttons()
        self.output_requested.emit()
        self.status.set("Blocker resolution in progress...", widgets.STATUS_BUSY)

        self.console.clear()
        self._records = {}
        self._skipped = []
        self._show_skipped()
        self._stale = False
        self._total = 0
        self._active = set()
        self._done = 0
        self._refresh_table()
        self.header.chip.set_status(widgets.CHIP_BUSY, "Starting…")

        dot_discopop = self.arguments.dot_dp
        self.console.append_text("Starting the blocker resolution...\n")
        self._announce_request(request)

        events: "queue.Queue[JobEvent]" = queue.Queue()
        # A subprocess, never in-process: the check drives an external agent. SIGINT rather than terminate(): the
        # check stops between calls and leaves results.json consistent; sent to the process group, so the agent stops
        # too.
        job = JobRunner(
            JobSpec(
                blocker_resolution_command(request, dot_discopop),
                cwd=dot_discopop,
                cancel_policy=CancelPolicy.SIGINT_GROUP,
                new_session=True,
            ),
            events,
        )
        self._job = job
        QtJobAdapter(self, events, self._on_job_event).start()
        job.start()

    def _snapshot_request(self) -> BlockerResolutionRequest:
        """Read the panel into an immutable request; call on the main thread only."""
        return BlockerResolutionRequest(
            connection=self._selected_connection(),
            prompts=self.prompts_spin.value(),
            retries=self.retries_spin.value(),
            agent_timeout=self.timeout_spin.value(),
            agent_jobs=self.jobs_spin.value(),
            log_level=self.log_level_combo.currentText(),
            backend=self.backend_combo.currentText(),
            model=self.model_combo.currentText().strip(),
            review=self.review_check.isChecked(),
            modes=self.selected_modes(),
            escalate_yes=self.escalate_check.isChecked(),
            discopop_tools=self.tools_check.isChecked(),
            use_approved=self.use_check.isChecked(),
            max_suggestions=self.max_spin.value(),
            suggestion_ids=view.parse_scope(self.scope_edit.text(), self._available_ids()),
            hotspot_types=self._hotspot_types(),
        )

    def reload_default_modes(self) -> None:
        """select the project's default modes again (after Settings > Blocker resolution modes saved them)"""
        default_modes = mode_settings.default_modes(self.arguments.dot_dp)
        for mode, check in self.mode_checks.items():
            check.setChecked(mode in default_modes)
        self._update_mode_hint()

    def selected_modes(self) -> Tuple[str, ...]:
        return tuple(mode for mode, check in self.mode_checks.items() if check.isChecked())

    def _check_options_summary(self) -> str:
        """The options that are switched off (all are on by default)."""
        off = [
            text
            for check, text in (
                (self.review_check, "review off"),
                (self.escalate_check, "hot loops not escalated"),
                (self.tools_check, "no DiscoPoP data"),
                (self.use_check, "approvals not used right away"),
            )
            if not check.isChecked()
        ]
        return ", ".join(off) if off else "review, hot loops, DiscoPoP's data, use right away (defaults)"

    def _advanced_summary(self) -> str:
        parts = []
        if self.jobs_spin.value() != DEFAULT_AGENT_JOBS:
            parts.append(f"{self.jobs_spin.text()} parallel agents")
        if self.timeout_spin.value() != 600:
            parts.append(f"timeout {self.timeout_spin.value()} s")
        if self.prompts_spin.value() != 2:
            parts.append(f"{self.prompts_spin.value()} prompts")
        if self.retries_spin.value() != 2:
            parts.append(f"{self.retries_spin.value()} retries")
        if self.log_level_combo.currentText() != "WARNING":
            parts.append("log level " + self.log_level_combo.currentText())
        return ", ".join(parts) if parts else "parallel agents, agent timeout, prompts, retries, log level (defaults)"

    def _update_mode_hint(self) -> None:
        """the run button needs a mode; the caption says which one every loop is checked in"""
        modes = self.selected_modes()
        self.mode_caption.setText(
            ("Select at least one mode." if not modes else "Every loop is checked in " + modes[-1] + ".")
            + " Defaults: Settings > Blocker resolution modes."
        )

    def _hotspot_types(self) -> str:
        selected = [name for name, check in self.hotspot_checks.items() if check.isChecked()]
        return ",".join(selected) if selected else DEFAULT_HOTSPOT_TYPES

    def _announce_request(self, request: BlockerResolutionRequest) -> None:
        if request.suggestion_ids is not None:
            self.console.append_text("Restricting to unsure suggestions: " + ", ".join(request.suggestion_ids) + "\n")
        self.console.append_text("Configuration:\n")
        self.console.append_text("  Hotspot types: " + request.hotspot_types + "\n")
        if request.connection:
            self.console.append_text("  Connection: " + request.connection + "\n")
        else:
            self.console.append_text("  Backend: " + request.backend + "\n")
            self.console.append_text("  Model: " + (request.model or "(default)") + "\n")
        self.console.append_text(
            "  Parallel agents: " + (str(request.agent_jobs) if request.agent_jobs else "all") + "\n"
        )
        self.console.append_text("  Review: " + ("on" if request.review else "off") + "\n")
        widest = request.modes[-1]
        self.console.append_text("  Mode: " + widest + " (" + MODE_DESCRIPTIONS[widest] + ")")
        if request.escalate_yes and len(request.modes) > 1:
            self.console.append_text(", hot loops climb " + " → ".join(request.modes))
        self.console.append_text("\n  DiscoPoP's data (MCP): " + ("on" if request.discopop_tools else "off") + "\n\n")

    def _on_job_event(self, event: JobEvent) -> None:
        """Handle one event of the check's job; runs on the main thread."""
        if isinstance(event, JobOutput):
            progress_events, residual = split_progress_events(event.line + "\n", PROGRESS_PREFIX)
            for progress_event in progress_events:
                self._on_progress(progress_event)
            cleaned = clean_ansi_output(residual.rstrip("\n"))
            if cleaned:
                self.console.append_text(cleaned + "\n")
        elif isinstance(event, JobFinished):
            self._job = None
            if event.cancelled:
                self.console.append_text("\nBlocker resolution stopped.\n")
                self._on_complete(stopped=True)
            elif event.returncode == ABORTED_RETURNCODE:
                self.console.append_text("\nBlocker resolution aborted: the project changed while it ran.\n")
                self._on_complete(aborted=True)
            elif event.returncode != 0:
                self.console.append_text(
                    "\nError: The blocker resolution exited with return code " + str(event.returncode) + "\n"
                )
                self._on_complete(error=True)
            else:
                self.console.append_text("\nBlocker resolution completed.\n")
                self._on_complete()
        elif isinstance(event, JobFailedToStart):
            self._job = None
            self.console.append_text("\nError: " + event.error + "\n")
            self._on_complete(error=True, started=False)

    def _on_progress(self, event: Dict[str, Any]) -> None:
        """Update the table and the summary from one structured progress event."""
        kind = str(event.get("event") or "")
        if kind == "start":
            self._total = len(event.get("suggestions") or [])
            self._active = set()
            self._done = 0
        elif kind == "check":
            self._active.add(int(event["pattern_id"]))
        elif kind in ("done", "skipped_by_hotspot"):
            # results.json is written before the event: it holds the whole record
            self._load_results_from_file()
            if kind == "done":
                self._active.discard(int(event["pattern_id"]))
                self._done += 1
        for text, tone in view.progress_summary(event, self._total, sorted(self._active), self._done):
            self._set_summary(text, tone)

    def _stop(self) -> None:
        if self._job is not None:
            self._job.cancel()
        self.run_button.set_stopping()
        self.status.set("Stopping the blocker resolution...", widgets.STATUS_STOP)

    def _on_complete(
        self, error: bool = False, stopped: bool = False, aborted: bool = False, started: bool = True
    ) -> None:
        self.running = False
        # results.json is the authoritative record: rebuild from it so the table is complete even if a live event
        # was missed
        self._load_results_from_file()
        self.run_button.set_running(False, enabled_after=view.has_unsure_suggestions(self.arguments.dot_dp))
        self.set_busy(False)
        self._update_publish_buttons()
        if started:
            # the sidebar shows the state of the check
            self.project_state.publish(ResultsChanged())

        if aborted:
            if self.header.chip.level != widgets.CHIP_ERROR:
                self.header.chip.set_status(
                    widgets.CHIP_ERROR, "Aborted", "The project changed while the check ran; see the output pane."
                )
            self.status.set("Blocker resolution aborted", widgets.STATUS_FAIL, reset_ms=4000)
            return
        if error:
            self.header.chip.set_status(widgets.CHIP_ERROR, "Failed", "See the output pane for the error.")
            self.status.set("Blocker resolution failed", widgets.STATUS_FAIL, reset_ms=4000)
            return
        if stopped:
            self.header.chip.set_status(widgets.CHIP_WARN, "Stopped")
            self.status.set("Blocker resolution stopped", widgets.STATUS_IDLE, reset_ms=4000)
            return
        if self.header.chip.level == widgets.CHIP_BUSY:  # no "end" event arrived
            self.header.chip.set_status(widgets.CHIP_OK, "Completed")
        self.run_succeeded.emit()

        approved = len(view.approved_ids(self._records))
        in_use = set(view.published_suggestions(self.arguments.dot_dp))
        if approved and self._used_approvals and in_use & set(view.approved_ids(self._records)):
            # the run put its approvals into use: the other stages show them as suggestions now
            self._after_publishing(True)
            self.status.set(
                "Blocker resolution completed - " + str(approved) + " approved, in use (Withdraw takes them back)",
                widgets.STATUS_OK,
                reset_ms=6000,
            )
        elif approved:
            self.status.set(
                "Blocker resolution completed - " + str(approved) + " approved (not in use yet)",
                widgets.STATUS_OK,
                reset_ms=6000,
            )
        else:
            self.status.set("Blocker resolution completed", widgets.STATUS_IDLE, reset_ms=6000)

    def cancel_jobs(self) -> None:
        if self._job is not None:
            self._job.cancel()
        self._cancel_backend_query()

    # ── publishing ──────────────────────────────────────────────────────────

    def _update_publish_buttons(self) -> None:
        selected = self._selected_ids()
        publish = view.publish_plan(self._records, selected)
        withdraw = view.withdraw_plan(self._published, selected)
        self.publish_button.setText(publish.label)
        self.withdraw_button.setText(withdraw.label)
        # a running check rewrites results.json and the approved patches
        self.publish_button.setEnabled(not self.running and bool(publish.ids) and not self._stale)
        self.withdraw_button.setEnabled(not self.running and bool(withdraw.ids))
        self.assumption_label.setText(view.assumption_text(self._records, publish.ids))

    def _publish(self) -> None:
        plan = view.publish_plan(self._records, self._selected_ids())
        if self.running or not plan.ids:
            return
        if not dialogs.ask_yes_no(
            self, "Use Agent-Approved Suggestions", view.confirm_publish_text(self._records, plan.ids)
        ):
            return
        result = view.publish(self.arguments.dot_dp, plan.ids)
        message = view.publish_message(result)
        self.console.append_text(message + "\n")
        if result.skipped:
            dialogs.show_warning(self, "Suggestions Not Used" if not result.published else "Some Not Used", message)
        else:
            dialogs.show_message(self, "Suggestions In Use", message + "\n\n" + view.AGENT_NOTE)
        self._after_publishing(bool(result.published))
        if result.published:
            self.status.set(
                str(len(result.published)) + " agent-approved suggestion(s) in use", widgets.STATUS_OK, reset_ms=6000
            )

    def _withdraw(self) -> None:
        plan = view.withdraw_plan(self._published, self._selected_ids())
        if self.running or not plan.ids:
            return
        withdrawn = view.withdraw(self.arguments.dot_dp, plan.ids)
        self.console.append_text("Withdrawn: " + (", ".join(withdrawn) or "nothing") + "\n")
        self._after_publishing(bool(withdrawn))
        if withdrawn:
            self.status.set("Withdrawn: " + ", ".join(withdrawn), widgets.STATUS_IDLE, reset_ms=6000)

    def _after_publishing(self, changed: bool) -> None:
        self._refresh_table()
        if changed:
            # patch_generator/ changed: the suggestion lists, the tuner and the report read it
            self.project_state.publish(PatternsChanged())
            self.project_state.publish(AutotuningChanged())
            self.project_state.publish(ResultsChanged())

    # ── results display ─────────────────────────────────────────────────────

    def _load_results_from_file(self) -> None:
        dot_dp = self.arguments.dot_dp
        document = view.load_document(dot_dp)
        records = view.records_of(document)
        if records is not None:
            self._records = records
            self._stale = view.results_are_stale(dot_dp, document)
            # a suggestion checked by an earlier run keeps its row; the line names the others
            self._skipped = [s for s in view.skipped_by_hotspot(document) if s[0] not in records and not self._stale]
        self._show_skipped()
        self._refresh_table()

    def _show_skipped(self) -> None:
        self.skipped_label.setText(view.skipped_text(self._skipped))
        self.skipped_label.setVisible(bool(self._skipped))

    def _selected_ids(self) -> List[str]:
        ids = []
        for index in self.table.selectionModel().selectedRows(0):
            item = self.table.item(index.row(), 0)
            if item is not None:
                ids.append(item.text())
        return sorted(ids, key=view.sort_key)

    def _selected_id(self) -> Optional[str]:
        """The suggestion the detail tabs show: the current row if it is selected, else the first selected one."""
        current = self.table.currentRow()
        selected = self._selected_ids()
        if current >= 0:
            item = self.table.item(current, 0)
            if item is not None and item.text() in selected:
                return item.text()
        return selected[0] if selected else None

    def _refresh_table(self) -> None:
        previous = self._selected_ids()
        self._published = view.published_suggestions(self.arguments.dot_dp)
        rows = view.result_rows(
            self._records, self._file_mapping, self._published, self._unsure, self._skipped_for_rows(), self._hotspots
        )
        self.table.blockSignals(True)
        try:
            self.table.clearSelection()
            self.table.setRowCount(len(rows))
            self.results_stack.setCurrentWidget(self._results_page if rows else self.empty_label)
            self.empty_label.setText(
                NO_RESULTS_TEXT if view.has_unsure_suggestions(self.arguments.dot_dp) else NO_UNSURE_TEXT
            )
            for index, row in enumerate(rows):
                color = QColor(_TONE_COLORS[row.tone])
                for column, value in enumerate(row.cells()):
                    item = QTableWidgetItem(value)
                    item.setForeground(color)
                    self.table.setItem(index, column, item)
            # the cost column only when the check recorded one
            self.table.setColumnHidden(_COST_COLUMN, not view.has_cost(rows))
            ids = [row.suggestion_id for row in rows]
            # the detail tabs render the selected suggestion, and rebuilding the table on every progress event would
            # otherwise drop the user's selection
            chosen = [i for i in previous if i in ids]
            preferred = view.preferred_row(rows, None)
            if not chosen and preferred is not None:
                chosen = [preferred]
            flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
            for suggestion_id in chosen:
                self.table.selectionModel().select(self.table.model().index(ids.index(suggestion_id), 0), flags)
            if chosen:
                first = ids.index(chosen[0])
                self.table.setCurrentCell(first, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
                first_item = self.table.item(first, 0)
                if first_item is not None:
                    self.table.scrollToItem(first_item)
        finally:
            self.table.blockSignals(False)
        self._on_row_selected()

    def _skipped_for_rows(self) -> List[Tuple[str, str]]:
        return [] if self._stale else self._skipped

    def _on_row_selected(self) -> None:
        suggestion_id = self._selected_id()
        record = self._records.get(suggestion_id) if suggestion_id is not None else None
        unsure = self._unsure.get(suggestion_id) if suggestion_id is not None else None
        marker = view.marker(self.arguments.dot_dp, suggestion_id) if suggestion_id is not None else None
        if suggestion_id is None and not self._records:
            self.details_view.set_code(NO_RESULTS_TEXT)
        else:
            self.details_view.set_code(
                view.detail_text(
                    suggestion_id,
                    record,
                    unsure,
                    self._file_mapping,
                    marker,
                    dict(self._skipped).get(suggestion_id or ""),
                    self._hotspots.get(suggestion_id or "", ""),
                )
            )

        self.patch_combo.clear()
        self.transcript_combo.clear()
        if suggestion_id is not None:
            self.patch_combo.addItems(
                ["file " + f for f in view.approved_patch_files(self.arguments.dot_dp, suggestion_id)]
            )
            self.transcript_combo.addItems(
                view.transcript_files(self.arguments.dot_dp, view.transcript_id(suggestion_id, record) or "")
            )
        self._show_patch()
        self._show_transcript()
        self._update_publish_buttons()

    def _show_patch(self) -> None:
        suggestion_id = self._selected_id()
        record = self._records.get(suggestion_id) if suggestion_id is not None else None
        file_id = self.patch_combo.currentText().replace("file ", "", 1).strip()
        if suggestion_id is None and not self._records:
            self.patch_view.set_diff("(no results yet: run the blocker resolution)")
            return
        self.patch_view.set_diff(view.patch_text(self.arguments.dot_dp, suggestion_id, file_id, record))

    def _show_transcript(self) -> None:
        suggestion_id = self._selected_id()
        if suggestion_id is None and not self._records:
            self.transcript_view.set_code("(no results yet: run the blocker resolution)")
            return
        record = self._records.get(suggestion_id) if suggestion_id is not None else None
        self.transcript_view.set_code(
            view.transcript_text(
                self.arguments.dot_dp, view.transcript_id(suggestion_id, record), self.transcript_combo.currentText()
            )
        )
