# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The Autotuning tab: the predicted selection and its measurement, the options of the autotuner, the live progress of
its search and its console.

"Predict Selection" runs the optimizer, which selects the most beneficial loops. The user measures the speedup of the
selection over the sequential program, applies it, or runs the search of the autotuner, which measures many
combinations. ``optimizer_section.py`` shows both steps.
"""

import os
import queue
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QLabel,
    QRadioButton,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.configurations.repetitions import (
    DEFAULT_TUNING_REPETITIONS,
    validate_repetitions,
)
from discopop_library.EmpiricalAutotuning.output.progress import PROGRESS_PREFIX
from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.discopop_optimizer.classes.system.system_store import SystemStoreError
from discopop_library.discopop_optimizer.utilities.progress import PROGRESS_PREFIX as OPTIMIZER_PREFIX
from discopop_library.ProjectManager.plots import autotuning_chart, mode_style
from discopop_library.ProjectManager.plots.autotuning_chart import ProgressModel
from discopop_library.ProjectManager.plots.data import parse_progress_jsonl, split_progress_events
from discopop_library.ProjectManager.plots.hotspot_data import hotspots_available_for_explorer
from discopop_library.ProjectManager.plots.stage_graph import STAGE_EVENTS, StageGraphModel
from discopop_library.ProjectManager.qt_gui import chart_embedding, dialogs, widgets
from discopop_library.ProjectManager.qt_gui.cluster_connection import log_in
from discopop_library.ProjectManager.qt_gui.help_dialogs import text_help_button
from discopop_library.ProjectManager.qt_gui.job_adapter import QtJobAdapter, start_work
from discopop_library.ProjectManager.qt_gui.tabs import TAB_AUTOTUNING, TAB_PATTERN_DETECTION, TAB_PROFILING
from discopop_library.ProjectManager.qt_gui.evaluation_view import ConfigurationDialog
from discopop_library.ProjectManager.qt_gui.measurement_review import measure_and_review
from discopop_library.ProjectManager.qt_gui.panel import Panel, TabHost
from discopop_library.ProjectManager.qt_gui.execution_section import CLUSTER, ExecutionSection
from discopop_library.ProjectManager.qt_gui.stage_graph_view import StageGraphView
from discopop_library.ProjectManager.qt_gui.optimizer_section import (
    GOOD,
    PREDICTION,
    PREDICTION_TITLE,
    SEARCH,
    SEARCH_TITLE,
    OptimizerSection,
)
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.suggestion_browser import open_suggestion_browser
from discopop_library.ProjectManager.qt_gui.suggestion_selector import SuggestionSelector
from discopop_library.ProjectManager.qt_gui.system_setup import SystemSetupDialog, open_system_setup
from discopop_library.ProjectManager.services import cluster_access, computer_measurement, optimizer_selection
from discopop_library.ProjectManager.services.autotuner_results import (
    PreviousResults,
    autotuner_results_exist,
    read_autotuner_applied_suggestions,
    read_autotuner_machine,
)
from discopop_library.ProjectManager.services.commands import autotuner_command, optimizer_command
from discopop_library.ProjectManager.services.optimizer_selection import SelectionMeasurement
from discopop_library.ProjectManager.services.computer_measurement import ComputerMeasurement, Decision
from discopop_library.ProjectManager.services.configurations import list_configurations
from discopop_library.ProjectManager.services.jobs import (
    CancelPolicy,
    JobEvent,
    JobFailedToStart,
    JobFinished,
    JobOutput,
    JobRunner,
    JobSpec,
    WorkEvent,
    WorkFinished,
    WorkRunner,
)
from discopop_library.ProjectManager.services.patches import sort_suggestion_ids
from discopop_library.ProjectManager.services.evaluation_progress import EvaluationProgress
from discopop_library.ProjectManager.services.prediction_evaluation import get_thread_choices, read_predictions
from discopop_library.ProjectManager.services.project_state import (
    AutotuningChanged,
    AutotuningFinished,
    ConfigChanged,
    HotspotsChanged,
    PatternsChanged,
    ProjectState,
    ResultsChanged,
)
from discopop_library.ProjectManager.services.requests import AutotunerRequest
from discopop_library.ProjectManager.services.text import clean_ansi_output
from discopop_library.ProjectManager.services.unfinished_search import (
    UnfinishedSearch,
    discard,
    resume_command,
    unfinished_search,
)
from discopop_library.ProjectManager.services.workflow_status import (
    MISSING_PROFILING_DATA,
    MISSING_SUGGESTIONS,
    autotuning_missing,
)

# what the page says while a prerequisite of the autotuner is missing: title, explanation
PREREQUISITE_TEXTS: Dict[str, Tuple[str, str]] = {
    MISSING_PROFILING_DATA: (
        "Prerequisites not met: no profiling data",
        "The autotuner measures combinations of the parallelization suggestions, which the pattern detection finds "
        "in the profiling data. Profile the configuration in the Profiling stage, then run the pattern detection.",
    ),
    MISSING_SUGGESTIONS: (
        "Prerequisites not met: no parallelization suggestions",
        "The autotuner measures combinations of the parallelization suggestions. Run the pattern detection first; "
        "if it found no suggestions, there is nothing to tune.",
    ),
}

# the titles of the settings of each step
SETTINGS_TITLES = {PREDICTION: "Prediction Settings", SEARCH: "Autotuning Settings"}
SHARED_SETTINGS = "The cards Execution and Measurement apply to both steps."

SEARCH_MODE = "search"
EVALUATE_MODE = "evaluate"

# the algorithm choices: the description shown and the value of the autotuner's algorithm option
ALGORITHM_OPTIONS: List[Tuple[str, str]] = [
    ("0", "No combination (measure only)"),
    ("1", "Linear combination"),
    ("3", "Evolutionary combination"),
    ("4", "Greedy combination"),
    ("5", "Coordinate descent combination"),
    ("6", "Hotspot-guided region descent"),
    ("7", "Ceiling-guided batch search (budgeted)"),
]
# the algorithms that need hotspot detection results (the share of the runtime each suggestion parallelizes)
HOTSPOT_ALGORITHMS = ("6", "7")
CEILING_ALGORITHM = "7"
# the entry of the correctness configuration selector that stands for the tuning configuration
SAME_CONFIGURATION = "(same as the tuning configuration)"
_MAX_BUDGET_MINUTES = 100000
# the deterministic search: repeating a tuning run reproduces its decisions, which the randomized evolutionary
# search cannot promise
DEFAULT_ALGORITHM = "Hotspot-guided region descent"
HOTSPOT_TYPES = ("yes", "maybe", "no")
DESCRIPTION = "Finds a fast combination of suggestions: predicted first, then measured."
AUTOTUNING_HELP = (
    "Both steps identify the combination of suggestions that is expected to speed up the program the most. They differ "
    "in how they evaluate the combinations.\n\n"
    "1 Prediction\n"
    "Estimates the benefit of each loop from the hotspot data, without running the program. This is fast and takes all "
    "inputs measured in the Hotspots stage into account, but is limited to do-all and reduction loops. Use Measure "
    "Speedup to verify the estimated benefit, and Evaluate Prediction to compare the predicted with the measured "
    "speedups of several configurations.\n\n"
    "2 Autotuning\n"
    "Builds and runs the program with many different combinations and selects the fastest one with a valid result "
    "(checked by validate.sh). This is based on real measurements and supports all types of suggestions, but takes "
    "considerably longer and only covers the selected configuration. As not every combination is tested, the best one "
    "may be missed.\n\n"
    "Recommendation: start with the prediction, and continue with the autotuning if the achieved speedup is not "
    "sufficient. If both results are available, the better one is marked with ★ best."
)
FIND = "Predict Selection"
UNMEASURED_TEXT = (
    "The selection is only a prediction: neither its speedup nor the correctness of the results was checked. Continue?"
)
SLOWER_TEXT = "The selection was not faster than the sequential program. Continue anyway?"
NO_PLOT_TEXT = (
    "The autotuning searches for the fastest combination of suggestions by measuring many of them.\n"
    "Run it to see its progress here."
)
WAITING_PLOT_TEXT = "Waiting for the first measurement…"
# above this many ids the header chip names their number; the ids are behind its "Details"
_MAX_CHIP_IDS = 6

SYSTEM_TOOLTIP = "The values of this computer the prediction assumes."

RESUME = "Resume"
DISCARD_AND_START = "Discard and Start New"
RESUME_LATER = "Resume Later"
END_SEARCH = "End the Search"

_MAX_REPETITIONS = 1000
_OPTIONS_MIN_WIDTH = 480


def _set_state_text(label: QLabel, text: str, active: bool) -> None:
    """Show ``text`` in the normal text color when ``active``, else grayed out."""
    label.setText(text)
    label.setStyleSheet("" if active else f"color: {widgets.HINT_COLOR};")


@dataclass
class _SelectionRun:
    """The measurement of the predicted selection."""

    button: widgets.RunStopButton
    request: AutotunerRequest
    # still to be measured, one after the other
    configurations: List[str]
    previous_results: PreviousResults
    suggestions: Tuple[str, ...]
    evaluation: EvaluationProgress
    # the one measured now
    measuring: str = ""
    failed: List[str] = field(default_factory=list)
    # of that one; the charts keep showing the last search
    progress: ProgressModel = field(default_factory=ProgressModel)


class AutotuningPanel(Panel):
    """The Autotuning tab.

    ``tabs`` is the main window. The stage is always reachable; while profiling data or parallelization suggestions
    are missing, a warning on the page says which and where to get it, and Run is unavailable (``update_tab_state``;
    the window calls it after events that can change the prerequisites, the panel itself as well).
    """

    output_title = "Autotuning"

    def __init__(
        self,
        arguments: ProjectManagerArguments,
        project_state: ProjectState,
        status: StatusLine,
        tabs: TabHost,
        parent: Optional[QWidget] = None,
        open_clusters: Callable[[], object] = lambda: None,
        apply_selection: Callable[[Sequence[str]], object] = lambda _suggestions: None,
    ) -> None:
        """``open_clusters`` shows *Settings > Clusters*, ``apply_selection`` the stage *Apply Suggestions* with the
        given suggestions selected."""
        super().__init__(arguments, project_state, status, parent)
        self._tabs = tabs
        self._open_clusters = open_clusters
        self._apply_selection = apply_selection
        self._selection_run: Optional[_SelectionRun] = None
        self._predicting = False
        self._measurement: Optional[WorkRunner] = None  # of this computer
        self.running = False
        # a run on a cluster is about to start: login, first transfer
        self._preparing = False
        # the cluster the present run uses
        self._running_on = ""
        self._uses_slurm = False
        # the window closes, and the search is to be resumed later
        self._leave = False
        self._unfinished: Optional[UnfinishedSearch] = None
        self._system_window: Optional[SystemSetupDialog] = None
        self.settings_step: Optional[str] = None  # whose settings are shown
        self._job: Optional[JobRunner] = None
        self._reported_not_applied = 0
        self.progress_model = ProgressModel()

        self.console = self.make_console()
        self.find_button = widgets.RunStopButton(FIND, self.find_selection, self.stop)
        self.run_button = widgets.RunStopButton("Run Autotuning", self.run, self.stop)
        # each step has its buttons next to its result, not in the header
        self.header = widgets.PanelHeader(
            "Autotuning", DESCRIPTION, [text_help_button(self, "Autotuning", AUTOTUNING_HELP)]
        )
        self.optimizer_section = OptimizerSection(
            arguments.dot_dp,
            self.find_button,
            self.run_button,
            self.apply_selection,
            self.apply_search,
            self.measure_selection,
            self.evaluate_prediction,
            self.stop,
            lambda: self.running,
            self._refresh_suggestions_display,
            self.console.append_text,
        )
        self.prerequisites_banner = widgets.WarningBanner()
        self.goto_profiling_button = widgets.primary_button(
            "Go to Profiling", lambda: self._tabs.show_tab(TAB_PROFILING)
        )
        self.goto_pattern_detection_button = widgets.primary_button(
            "Go to Pattern Detection", lambda: self._tabs.show_tab(TAB_PATTERN_DETECTION)
        )
        self.prerequisites_banner.add_action(self.goto_profiling_button)
        self.prerequisites_banner.add_action(self.goto_pattern_detection_button)
        self.prerequisites_banner.setVisible(False)
        self.unfinished_banner = widgets.WarningBanner()
        self.resume_button = widgets.primary_button(RESUME, self.resume)
        self.discard_button = widgets.create_button("Discard", self._ask_discard)
        self.unfinished_banner.add_action(self.resume_button)
        self.unfinished_banner.add_action(self.discard_button)

        self.splitter = widgets.SettingsSplitter(self._build_left_side(), self._build_right_side(), _OPTIONS_MIN_WIDTH)
        # both steps share the column at the left, which shows the settings of one of them
        self.settings_buttons = {PREDICTION: QToolButton(), SEARCH: self.splitter.toggle_button}
        self.settings_buttons[PREDICTION].setObjectName(widgets.FLAT_NAME)
        self.splitter.toggle_button.clicked.disconnect()
        for step, button in self.settings_buttons.items():
            button.clicked.connect(lambda _checked=False, step=step: self._toggle_settings(step))
        self.optimizer_section.add_settings_buttons(self.settings_buttons)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.header)
        layout.addWidget(self.prerequisites_banner)
        layout.addWidget(self.unfinished_banner)
        layout.addWidget(self.splitter, 1)
        self._show_settings(None)

        self.threads.currentTextChanged.connect(lambda _text: self._show_run_settings())
        self.repetitions.valueChanged.connect(lambda _value: self._show_run_settings())
        self.execution_section.changed.connect(self._show_run_settings)
        self.execution_section.changed.connect(self._update_algorithm_hint)
        self._update_mode_widgets()
        self._update_algorithm_hint()
        self._update_ui()
        self._update_unfinished()
        # show the last run (if any) so the plot is not empty on open
        self._load_progress_from_file()

        project_state.subscribe(ConfigChanged, lambda _event: self._refresh_suggestions_display())
        project_state.subscribe(ConfigChanged, lambda _event: self._fill_correctness_configurations())
        project_state.subscribe(PatternsChanged, lambda _event: self._update_ui())
        project_state.subscribe(HotspotsChanged, lambda _event: self._update_ui())
        project_state.subscribe(HotspotsChanged, lambda _event: self._update_algorithm_hint())
        project_state.subscribe(AutotuningChanged, lambda _event: self._refresh_suggestions_display())
        project_state.subscribe(AutotuningFinished, lambda _event: self._refresh_suggestions_display())

    def _toggle_settings(self, step: str) -> None:
        self._show_settings(None if step == self.settings_step else step)

    def _show_settings(self, step: Optional[str]) -> None:
        """Show the settings of the prediction or of the search; None: hide them."""
        if step is not None:
            self.settings_title.setText(SETTINGS_TITLES[step])
            for card in self._search_cards:
                card.setVisible(step == SEARCH)
            self.system_card.setVisible(step == PREDICTION)
        if step != self.settings_step:
            self.splitter.settings_area.verticalScrollBar().setValue(0)
        self.settings_step = step
        self._update_execution_rows()
        self.splitter.set_settings_visible(step is not None)
        for button_step, button in self.settings_buttons.items():
            button.setText("◂ Hide Settings" if button_step == step else "▸ Show Settings")
            button.setToolTip(("Hide the " if button_step == step else "Show the ") + SETTINGS_TITLES[button_step])
        self._show_run_settings()

    def _update_execution_rows(self) -> None:
        """Only a search has candidates that are built and run in parallel."""
        self.execution_section.set_search(self.mode() == SEARCH_MODE and self.settings_step != PREDICTION)

    # ── building ─────────────────────────────────────────────────────────────

    def _build_left_side(self) -> QWidget:
        options = QWidget()
        options_layout = QVBoxLayout(options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        self.settings_title = widgets.heading_label("")
        options_layout.addWidget(self.settings_title)
        options_layout.addWidget(widgets.caption_label(SHARED_SETTINGS))
        self.system_button = widgets.create_button("Set Up System…", self._open_system_setup)
        self.system_button.setToolTip(SYSTEM_TOOLTIP)
        self.system_card = widgets.FormSection("System")
        self.system_card.add_widget(
            widgets.hbox(self.system_button, None),
            "The devices the prediction assumes, with their speedups and delays.",
        )
        options_layout.addWidget(self.system_card)
        self._add_run_settings(options_layout)
        self._search_cards = (self._build_settings(), self._build_selection(), self._build_advanced())
        for card in self._search_cards:
            options_layout.addWidget(card)
        return options

    def _add_run_settings(self, layout: QVBoxLayout) -> None:
        """Where and how programs are measured, for the predicted selection and the search alike."""
        self.execution_section = ExecutionSection(self.arguments.project_dir, open_clusters=self._open_clusters)
        self.threads = widgets.ThreadSelector()
        # Kept apart from the count used for the measured runs (Execute tab): the search performs one program
        # execution per candidate, so repeating every one of them multiplies the tuning time. It changes the
        # results, so it stays visible rather than under "Advanced".
        self.repetitions = QSpinBox()
        self.repetitions.setRange(1, _MAX_REPETITIONS)
        self.repetitions.setValue(DEFAULT_TUNING_REPETITIONS)
        measurement = widgets.FormSection("Measurement")
        measurement.add_row("Threads:", self.threads, "auto = CPU count / 2; custom counts can be typed.")
        measurement.add_row(
            "Repetitions:",
            self.repetitions,
            "Runs per candidate; the median decides its rank. Above 1 multiplies the tuning time. A predicted "
            f"selection is measured with at least {optimizer_selection.MIN_REPETITIONS} runs.",
        )
        layout.addWidget(self.execution_section)
        layout.addWidget(measurement)

    def _show_run_settings(self) -> None:
        execution, threads = self.execution_section, self.threads.value()
        if execution.place == CLUSTER:
            place = "the cluster " + execution.cluster if execution.cluster else "a cluster (none selected)"
        else:
            place = "Slurm" if execution.selected else "this computer"
        if threads != widgets.THREAD_AUTO:
            count = threads + " threads"
        elif execution.place == CLUSTER:
            count = "number of threads missing"
        else:
            count = f"{optimizer_selection.get_local_threads(threads)} threads"
        runs = max(self.repetitions.value(), optimizer_selection.MIN_REPETITIONS)
        self.optimizer_section.run_label.setText(
            f"Measured on {place}, {count}, {runs} runs per program; the output is not checked"
        )
        self.optimizer_section.run_label.setVisible(not self.splitter.settings_visible())  # they say the same

    def _prediction_threads(self) -> int:
        """Predicted for the threads of the measurement; the nodes of a cluster are not known here."""
        return optimizer_selection.get_local_threads(
            "auto" if self.execution_section.selected else self.threads.value()
        )

    def _open_system_setup(self) -> None:
        self._system_window = open_system_setup(
            self,
            self.arguments.dot_dp,
            self._prediction_threads(),
            self._refresh_suggestions_display,
            lambda: self.running,
            self.console.append_text,
            self._system_window,
        )

    def _build_settings(self) -> QWidget:
        self.hotspot_type_checks: Dict[str, QCheckBox] = {}
        for hotspot_type in HOTSPOT_TYPES:
            check = QCheckBox(hotspot_type.upper())
            check.setChecked(hotspot_type == "yes")
            self.hotspot_type_checks[hotspot_type] = check

        self.algorithm_map = {description: value for value, description in ALGORITHM_OPTIONS}
        self.algorithm_combo = QComboBox()
        self.algorithm_combo.addItems([description for _value, description in ALGORITHM_OPTIONS])
        self.algorithm_combo.setCurrentText(DEFAULT_ALGORITHM)
        self.algorithm_combo.currentTextChanged.connect(lambda _text: self._update_algorithm_hint())

        # algorithm 7 only: the time budget of the whole search and where the correctness is checked
        self.budget_minutes = QSpinBox()
        self.budget_minutes.setRange(0, _MAX_BUDGET_MINUTES)
        self.budget_minutes.setSuffix(" min")
        self.budget_minutes.setSpecialValueText("unlimited")
        self.correctness_combo = QComboBox()
        self._fill_correctness_configurations()

        section = widgets.FormSection("Settings")
        # the default algorithm stops immediately when no hotspot detection results exist, so say that here rather
        # than letting the run fail for a reason that is only visible in the console output
        algorithm_hint = section.add_row("Algorithm:", self.algorithm_combo, " ", stretch_field=True)
        assert algorithm_hint is not None
        self.algorithm_hint = algorithm_hint
        self.settings_section = section
        section.add_row(
            "Time budget:",
            self.budget_minutes,
            "Wall clock of the whole search (checks and timed runs, plus the final re-run). 0 = unlimited.",
        )
        section.add_row(
            "Correctness on:",
            self.correctness_combo,
            "Correctness is checked on this configuration; a smaller one than the tuning configuration saves time.",
        )
        section.add_row(
            "Hotspot types:",
            widgets.hbox(*self.hotspot_type_checks.values(), None, spacing=20),
            "Only suggestions of these hotspot classes are considered.",
        )
        return section

    def _fill_correctness_configurations(self) -> None:
        """The project's configurations into the correctness selector, keeping the selection if it still exists."""
        previous = self.correctness_combo.currentText()
        self.correctness_combo.clear()
        self.correctness_combo.addItem(SAME_CONFIGURATION)
        self.correctness_combo.addItems(list_configurations(self.arguments.project_config_dir))
        index = self.correctness_combo.findText(previous)
        self.correctness_combo.setCurrentIndex(index if index >= 0 else 0)

    def _selected_algorithm(self) -> str:
        return self.algorithm_map.get(self.algorithm_combo.currentText(), "0")

    def _build_advanced(self) -> QWidget:
        self.log_level = widgets.log_level_selector("WARNING")
        section = widgets.FormSection()
        section.add_row("Log level:", self.log_level)
        self.kept_build_trees_check = QCheckBox("Compile candidates in the kept build tree")
        self.kept_build_trees_check.setChecked(True)
        section.add_row(
            "Build trees:",
            self.kept_build_trees_check,
            "One candidate after the other in the mode's build tree; off: a copy per candidate.",
        )
        self.kept_build_trees_check.setToolTip(
            "One candidate after the other in the build tree of its mode (seq, par), incrementally with a "
            "compile_incremental.sh. Off: a copy of the project per candidate, deleted after its run."
        )
        advanced = widgets.CollapsibleSection("Advanced", section, summary="log level, build trees")

        def summary() -> str:
            parts = []
            if self.log_level.currentText() != "WARNING":
                parts.append("log level " + self.log_level.currentText())
            if not self.kept_build_trees_check.isChecked():
                parts.append("copies instead of build trees")
            return ", ".join(parts) if parts else "log level, build trees (defaults)"

        advanced.set_summary_provider(summary)
        self.log_level.currentTextChanged.connect(lambda _text: advanced.refresh_summary())
        self.kept_build_trees_check.toggled.connect(lambda _checked: advanced.refresh_summary())
        return advanced

    def _build_selection(self) -> QWidget:
        # pick between searching for the best combination (algorithm + restricted search space) and evaluating one
        # fixed combination
        self.search_mode_radio = QRadioButton("Search for best combination")
        self.evaluate_mode_radio = QRadioButton("Evaluate a specific combination")
        self.search_mode_radio.setChecked(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.search_mode_radio)
        self.mode_group.addButton(self.evaluate_mode_radio)
        self.search_mode_radio.toggled.connect(lambda _checked: self._update_mode_widgets())

        # an overview of the active selector and a shortcut to the patch viewer, as on the Execute tab
        self.suggestions_count_label = QLabel("No suggestions available")
        self.browse_button = widgets.create_button("Browse / Edit →", self._open_suggestion_browser)
        self.browse_button.setEnabled(False)

        self.search_space_selector = SuggestionSelector(
            self.arguments.dot_dp, "autotuner_search_space", on_change=self._update_suggestion_count
        )
        self.search_space_container = QWidget()
        search_layout = QVBoxLayout(self.search_space_container)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.addWidget(widgets.caption_label("Suggestions the algorithm may explore:"))
        search_layout.addWidget(self.search_space_selector)

        self.evaluate_selector = SuggestionSelector(
            self.arguments.dot_dp, "autotuner_evaluate", on_change=self._update_suggestion_count
        )
        self.evaluate_container = QWidget()
        evaluate_layout = QVBoxLayout(self.evaluate_container)
        evaluate_layout.setContentsMargins(0, 0, 0, 0)
        evaluate_layout.addWidget(widgets.caption_label("Suggestions to apply together and compare to the baseline:"))
        evaluate_layout.addWidget(self.evaluate_selector)

        section = widgets.FormSection("Suggestion Selection")
        section.add_widget(self.search_mode_radio)
        section.add_widget(self.evaluate_mode_radio)
        section.add_widget(widgets.hbox(self.suggestions_count_label, self.browse_button, None))
        section.add_widget(self.search_space_container)
        section.add_widget(self.evaluate_container)
        return section

    def _build_right_side(self) -> QWidget:
        # the live search plot, refreshed from the autotuner's @@AT_PROGRESS stream (the human-readable log is in the
        # output pane)
        self.tile_values: List[QLabel] = []
        self.tile_captions: List[QLabel] = []
        tiles = widgets.hbox(margins=2)
        # placeholder tiles; the values come from an empty model, so they read "—"
        for key, value in ProgressModel().summary_tiles():
            value_label = widgets.heading_label(value)
            # the ceiling-guided search has longer values (the excluded suggestions by reason)
            value_label.setWordWrap(True)
            caption = widgets.caption_label(key)
            self.tile_values.append(value_label)
            self.tile_captions.append(caption)
            tiles.addLayout(widgets.vbox(caption, value_label, spacing=0), 1)

        # a configuration whose patches did not apply was never run, so it is not a parallel measurement: called out
        # here as well as in the plot, because it invalidates the conclusion one would otherwise draw from the run
        self.warning_label = QLabel("")
        self.warning_label.setWordWrap(True)
        widgets.set_label_color(self.warning_label, mode_style.status_color(mode_style.NOT_APPLIED_STATUS))
        self.warning_label.hide()

        canvas_widget, self.figure, self.canvas, toolbar = chart_embedding.create_canvas()
        chart_area = chart_embedding.ScrollableChart(canvas_widget, self.canvas)
        chart_area.set_needed_size(520, 260)
        chart_page = QWidget()
        chart_page.setLayout(widgets.vbox(chart_area, toolbar))  # the toolbar does not scroll
        # before the first event there is nothing to plot: a caption says what to do
        self.plot_empty_label = widgets.empty_state_label(NO_PLOT_TEXT)
        self.plot_stack = QStackedWidget()
        self.plot_stack.addWidget(self.plot_empty_label)
        self.plot_stack.addWidget(chart_page)

        plot_tab = QWidget()
        plot_layout = QVBoxLayout(plot_tab)
        plot_layout.setContentsMargins(0, 0, 0, 0)
        plot_layout.setSpacing(widgets.CARD_SPACING)
        plot_layout.addWidget(self.optimizer_section)
        self.connection_banner = widgets.WarningBanner()
        self.login_button = widgets.primary_button("Log in", self._log_in_again)
        self.connection_banner.add_action(self.login_button)
        self.connection_banner.hide()
        plot_layout.addWidget(self.connection_banner)
        speedup_page = QWidget()
        speedup_layout = QVBoxLayout(speedup_page)
        speedup_layout.setContentsMargins(0, 0, 0, 0)
        self.tiles = QWidget()
        self.tiles.setLayout(tiles)
        speedup_layout.addWidget(self.tiles)
        speedup_layout.addWidget(self.warning_label)
        speedup_layout.addWidget(self.plot_stack, 1)
        self.stage_view = StageGraphView()
        self.search_pages = QStackedWidget()
        self.search_pages.addWidget(speedup_page)
        self.search_pages.addWidget(self.stage_view)
        self.speedup_radio = QRadioButton("Speedup")
        self.stages_radio = QRadioButton("Stages")
        self.speedup_radio.setChecked(True)
        self.stages_radio.toggled.connect(lambda checked: self.search_pages.setCurrentIndex(int(checked)))
        self.search_choice = QWidget()
        self.search_choice.setLayout(widgets.hbox(QLabel("Show:"), self.speedup_radio, self.stages_radio, None))
        self.search_view = QWidget()
        search_layout = widgets.vbox(self.search_choice, self.search_pages, margins=4)
        search_layout.setStretchFactor(self.search_pages, 1)
        self.search_view.setLayout(search_layout)
        self.views = QTabWidget()
        self.views.addTab(self.optimizer_section.suggestions, "Selected Suggestions")
        self.views.addTab(self.optimizer_section.chart, PREDICTION_TITLE)
        self.views.addTab(self.search_view, SEARCH_TITLE)
        self._show_plot_or_caption(NO_PLOT_TEXT)
        plot_layout.addWidget(self.views, 1)
        return plot_tab

    def output_console(self) -> widgets.OutputConsole:
        return self.console

    # ── the options ──────────────────────────────────────────────────────────

    def _update_algorithm_hint(self) -> None:
        """Warn when the selected algorithm needs hotspot data the project lacks.

        The hotspot-guided descent hard-requires ``Hotspots.json`` and aborts without measuring anything when none
        exists; the ceiling-guided batch search needs it for the shares and falls back to coordinate descent. Since
        the descent is the default, a project that never ran hotspot detection would otherwise look as though the
        tuner simply did nothing.
        """
        algorithm = self._selected_algorithm()
        ceiling = algorithm == CEILING_ALGORITHM
        # the time in the queue of Slurm would count
        self.settings_section.set_row_visible(self.budget_minutes, ceiling and not self.execution_section.selected)
        self.execution_section.set_independent_candidates(self.mode() == SEARCH_MODE and algorithm in ("0", "3"))
        self.settings_section.set_row_visible(self.correctness_combo, ceiling)
        if algorithm not in HOTSPOT_ALGORITHMS:
            self.algorithm_hint.setText("")
            widgets.set_label_color(self.algorithm_hint, widgets.STATUS_IDLE)
        elif hotspots_available_for_explorer(self.arguments.dot_dp):
            self.algorithm_hint.setText(
                "Ranks suggestions by their Amdahl ceiling and times only promising batches, within the budget."
                if ceiling
                else "Ranks hot code regions by their measured runtime. Reproducible across runs."
            )
            widgets.set_label_color(self.algorithm_hint, widgets.STATUS_IDLE)
        else:
            self.algorithm_hint.setText("No hotspot results: run Hotspot Detection first, or pick another algorithm.")
            widgets.set_label_color(self.algorithm_hint, widgets.STATUS_FAIL)
        self.algorithm_hint.setVisible(bool(self.algorithm_hint.text()))

    def mode(self) -> str:
        return SEARCH_MODE if self.search_mode_radio.isChecked() else EVALUATE_MODE

    def _active_selector(self) -> SuggestionSelector:
        return self.search_space_selector if self.mode() == SEARCH_MODE else self.evaluate_selector

    def _update_mode_widgets(self) -> None:
        """Show / enable the selector of the active suggestion mode and disable the other.

        In 'evaluate' mode the optimization algorithm does not run (the autotuner checks the one fixed
        combination), so its dropdown is disabled too.
        """
        search = self.mode() == SEARCH_MODE
        self.search_space_container.setVisible(search)
        self.evaluate_container.setVisible(not search)
        self.search_space_selector.set_enabled(search)
        self.evaluate_selector.set_enabled(not search)
        self.algorithm_combo.setEnabled(search)
        self._update_execution_rows()
        self._update_algorithm_hint()
        self._update_suggestion_count()

    def _update_suggestion_count(self) -> None:
        """Update the 'N of M selected' overview for the active selector."""
        selector = self._active_selector()
        total = len(selector.get_available_ids())
        selected = len(selector.get_selected_ids())
        if total == 0:
            _set_state_text(self.suggestions_count_label, "No suggestions available", False)
        else:
            _set_state_text(self.suggestions_count_label, f"{selected} of {total} selected", selected > 0)

    def _open_suggestion_browser(self) -> None:
        open_suggestion_browser(self, self.arguments.dot_dp)

    def _update_ui(self) -> None:
        self._refresh_suggestions_display()
        self.update_tab_state()

    def update_tab_state(self) -> None:
        """Show what the autotuner is missing on the page; Run is available when nothing is.

        The stage stays reachable: the sidebar shows it locked with the reason, the page says what to do.
        """
        missing = autotuning_missing(self.arguments.dot_dp)
        self.prerequisites_banner.setVisible(missing is not None)
        if missing is not None:
            self.prerequisites_banner.set_message(*PREREQUISITE_TEXTS[missing])
        self.goto_profiling_button.setVisible(missing == MISSING_PROFILING_DATA)
        self.goto_pattern_detection_button.setVisible(missing == MISSING_SUGGESTIONS)
        for button in (self.resume_button, self.discard_button):
            button.setEnabled(not self._preparing)
        # a running tuning keeps showing Stop and Run unavailable; _on_complete decides again at its end
        for button in (self.find_button, self.run_button):
            button.setEnabled(missing is None and not self.running and not self._preparing)
            button.setToolTip("" if missing is None else PREREQUISITE_TEXTS[missing][0])
        self._tabs.set_tab_enabled(TAB_AUTOTUNING, True, "")

    def _refresh_suggestions_display(self) -> None:
        """Re-read the suggestions and the autotuner's results into the selectors and the overview."""
        self.search_space_selector.refresh()
        self.evaluate_selector.refresh()
        self.browse_button.setEnabled(len(self.search_space_selector.get_available_ids()) > 0)
        self._update_suggestion_count()

        if self.running:
            return  # the chip shows the run
        self.optimizer_section.refresh(self.project_state.current_config)
        autotuner_executed = autotuner_results_exist(self.arguments.dot_dp)
        suggested_ids: List[str] = []
        machine = ""
        if autotuner_executed:
            config_key = self.project_state.current_config or ""
            suggested_ids = sort_suggestion_ids(read_autotuner_applied_suggestions(self.arguments.dot_dp, config_key))
            machine = read_autotuner_machine(self.arguments.dot_dp, config_key)

        # what the box "Selected Suggestion IDs" showed: the combination the last run chose
        chip = self.header.chip
        selection = self.optimizer_section.selection
        measured_selection = self.optimizer_section.chip()
        predicted_ids = sort_suggestion_ids(selection.suggestions) if selection is not None else []
        # otherwise, a search of the autotuner which found something else has the best combination
        if suggested_ids and suggested_ids != predicted_ids and self.optimizer_section.best == PREDICTION:
            count = f"{len(predicted_ids)} predicted suggestions" if len(predicted_ids) != 1 else predicted_ids[0]
            chip.set_status(widgets.CHIP_OK, "Best combination: " + count, ", ".join(predicted_ids))
        elif measured_selection is not None and (not suggested_ids or suggested_ids == predicted_ids):
            chip.set_status(*measured_selection)
        elif suggested_ids:
            joined = ", ".join(suggested_ids)
            # another machine may prefer another combination
            measured = " (measured on " + machine + ")" if machine else ""
            if len(suggested_ids) > _MAX_CHIP_IDS:
                text = f"Best combination: {len(suggested_ids)} suggestions{measured}"
                chip.set_status(widgets.CHIP_OK, text, joined)
            else:
                chip.set_status(widgets.CHIP_OK, "Best combination: " + joined + measured, joined)
        elif autotuner_executed:
            chip.set_status(widgets.CHIP_IDLE, "No suggestions selected")
        else:
            chip.set_status(widgets.CHIP_IDLE, "Autotuner not yet executed")

    # ── the live plot ────────────────────────────────────────────────────────

    def _on_progress(self, event: Dict[str, Any]) -> None:
        """Ingest one progress event and refresh the stage graph and the live plot."""
        if event.get("event") == "connection":
            self._show_connection(str(event.get("cluster", "")), bool(event.get("connected")))
            return
        if self._selection_run is not None:
            self._selection_run.progress.ingest(event)
            self._selection_run.evaluation.ingest(event)
            self.optimizer_section.measuring_row.update_progress()
            self._announce_not_applied(event)
            return
        self.stage_view.ingest(event)
        if event.get("event") in STAGE_EVENTS:
            return  # nothing in the plot changes, and drawing it is slow
        self.progress_model.ingest(event)
        self._show_plot_or_caption(WAITING_PLOT_TEXT)
        self._announce_not_applied(event)
        self._redraw_plot()
        self._update_tiles()

    def _show_connection(self, cluster: str, connected: bool) -> None:
        """The search pauses while the connection to its cluster is lost, until there is a new login."""
        self.connection_banner.set_message(
            "Connection to " + cluster + " lost",
            "The search pauses until you log in again. Submitted Slurm jobs go on, and their results are kept. The "
            "states below are the last known.",
        )
        self.connection_banner.setVisible(not connected)
        if connected:
            self.header.chip.set_status(widgets.CHIP_BUSY, "Tuning on " + cluster + "\u2026")
        else:
            self.header.chip.set_status(widgets.CHIP_WARN, "Connection lost")

    def _log_in_again(self) -> None:
        self.login_button.setEnabled(False)
        # the tuner notices the login and says so
        log_in(self, self._running_on, lambda _connected: self.login_button.setEnabled(True))

    def _announce_not_applied(self, event: Dict[str, Any]) -> None:
        """Echo a not-applied measurement to the console as it happens.

        The plot already encodes the state, but the console is the place a user looks when a search "found
        nothing": without this line an unpatchable suggestion set is indistinguishable from one that simply did not
        help.
        """
        if event.get("event") != "measurement":
            return
        failed = event.get("failed_suggestions") or []
        if not (event.get("application_failed") or failed):
            return
        self._reported_not_applied += 1
        suggestions = failed or event.get("suggestions") or []
        self.console.append_text(
            "⚠ Suggestion application failed for "
            + (", ".join(str(s) for s in suggestions) if suggestions else "(unknown)")
            + " - configuration skipped, not measured.\n"
        )

    def _show_plot_or_caption(self, text: str) -> None:
        """Show the plot once the model has events; otherwise the caption ``text``."""
        if self.progress_model.measurements or self.progress_model.generations or self.progress_model.checks:
            self.plot_stack.setCurrentIndex(1)
        else:
            self.plot_empty_label.setText(text)
            self.plot_stack.setCurrentIndex(0)
        has_plot = self.plot_stack.currentIndex() == 1
        self.tiles.setVisible(has_plot)
        # the stages come before the first measurement
        self.search_choice.setVisible(has_plot or self.running or bool(self.stage_view.model.stages))

    def _redraw_plot(self) -> None:
        autotuning_chart.render(self.figure, self.progress_model)
        chart_embedding.redraw(self.canvas)

    def _update_tiles(self) -> None:
        # the ceiling-guided search shows tiles of its own: the captions follow the model
        for label, caption, (key, value) in zip(
            self.tile_values, self.tile_captions, self.progress_model.summary_tiles()
        ):
            caption.setText(key)
            label.setText(value)
        self._update_warning()

    def _update_warning(self) -> None:
        """Show / hide the not-applied banner above the live plot."""
        warning = self.progress_model.not_applied_warning()
        lines = []
        if warning is not None:
            lines.append(warning + " Their runtimes are not measurements - the code was left unmodified.")
        # the ceiling-guided search's batches whose gain the ceiling does not explain
        lines += ["⚠ " + text for text in self.progress_model.ceiling_warnings()]
        if not lines:
            self.warning_label.hide()
            self.warning_label.setText("")
            return
        self.warning_label.setText("\n".join(lines))
        self.warning_label.show()

    def _load_progress_from_file(self) -> None:
        """Populate the live plot from a previous run's progress.jsonl, if present."""
        path = os.path.join(self.arguments.dot_dp, "auto_tuner", "progress.jsonl")
        if not os.path.exists(path):
            return
        try:
            with open(path, "r") as f:
                events = parse_progress_jsonl(f.read())
        except OSError:
            return
        if not events:
            return
        self.progress_model = ProgressModel.from_events(events)
        self.stage_view.set_model(StageGraphModel.from_events(events))
        self._show_plot_or_caption(NO_PLOT_TEXT)
        self._redraw_plot()
        self._update_tiles()

    # ── running ──────────────────────────────────────────────────────────────

    def _update_unfinished(self) -> None:
        """Offer to resume a search that was left."""
        self._unfinished = None if self.running else unfinished_search(self.arguments.dot_dp)
        self.unfinished_banner.setVisible(self._unfinished is not None)
        if self._unfinished is not None:
            text = self._unfinished.describe() + " Resuming keeps these results and the settings of that search."
            self.unfinished_banner.set_message("Unfinished search", text)

    def resume(self) -> None:
        unfinished = self._unfinished
        if self.running or self._preparing or unfinished is None:
            return
        command = resume_command(self.arguments.dot_dp, self.log_level.currentText())

        def start(connected: bool) -> None:
            self._preparing = False
            if connected:
                self._launch(command, unfinished.cluster, unfinished.executor != "local")
                self.console.append_text("Resuming the search. " + unfinished.describe() + "\n")
            self.update_tab_state()

        self._after_login(unfinished.cluster, start)

    def _ask_discard(self) -> None:
        if self._preparing or self._unfinished is None:
            return
        if dialogs.ask_yes_no(
            self, "Discard Unfinished Search", "Its results are lost. " + self._unfinished.describe()
        ):
            self._discard(lambda: None)

    def _discard(self, then: Callable[[], object]) -> None:
        assert self._unfinished is not None

        def ended(event: WorkEvent) -> None:
            if not isinstance(event, WorkFinished):
                return
            self._preparing = False
            self._update_unfinished()
            self.update_tab_state()
            error = event.error or event.result
            if error:
                dialogs.show_error(self, "Discard Unfinished Search", error)
            else:
                then()

        def start(connected: bool) -> None:
            if connected:
                start_work(self, lambda _context: discard(self.arguments.dot_dp), ended)
            else:
                self._preparing = False
                self.update_tab_state()

        self._after_login(self._unfinished.cluster, start)

    def _after_login(self, cluster: str, then: Callable[[bool], None]) -> None:
        """``then`` gets whether there is a connection to ``cluster``, if one is needed."""
        self._preparing = True
        self.update_tab_state()
        if cluster:
            log_in(self, cluster, then)
        else:
            then(True)

    def run(self) -> None:
        """Start the search of the autotuner."""
        self._run_if_possible(self._start, SEARCH)

    def measure_selection(self) -> None:
        """Compare the predicted selection with the sequential program."""

        def start(request: AutotunerRequest) -> None:
            self._start_measurement(request, self.optimizer_section.measure_button, [request.configuration])

        self._run_if_possible(start, PREDICTION)

    def evaluate_prediction(self) -> None:
        """Compare the predicted with the measured speedups, for configurations the user chooses."""
        if not self._can_start():
            return

        predictions = read_predictions(self.arguments.dot_dp)
        threads = predictions.threads or self._prediction_threads()
        uses_slurm = self.execution_section.selected

        def start(configurations: List[str], counts: List[int]) -> None:
            def measure(request: AutotunerRequest) -> None:
                if request.slurm is None:
                    # compared with the prediction, whatever the settings of the measurement say by now
                    others = tuple(count for count in counts if count != threads)
                    request = replace(request, threads=str(threads), scaling_threads=others)
                self._start_measurement(request, self.optimizer_section.evaluate_button, configurations)

            self._run_if_possible(measure, PREDICTION)

        ConfigurationDialog(
            {
                name: name in predictions.by_configuration
                for name in list_configurations(self.arguments.project_config_dir)
            },
            self.project_state.current_config or "",
            # the prediction is for this computer: how the program scales on another one is not evaluated
            [] if uses_slurm else get_thread_choices(os.cpu_count() or 1, threads),
            threads,
            start,
            self,
        ).open()

    def _can_start(self) -> bool:
        if self.running or self._preparing:
            dialogs.show_error(self, "Already Running", "Autotuning is already running.")
            return False
        if not self.project_state.current_config:
            dialogs.show_error(self, "No Configuration Selected", "Please select a configuration first.")
            return False
        missing = autotuning_missing(self.arguments.dot_dp)
        if missing is not None:
            dialogs.show_error(self, "Prerequisites Not Met", "\n\n".join(PREREQUISITE_TEXTS[missing]))
            return False
        return True

    def _run_if_possible(self, start: Callable[[AutotunerRequest], None], step: str) -> None:
        if not self._can_start():
            return
        self._update_unfinished()
        if self._unfinished is not None:
            action = dialogs.ask_action(
                self,
                "Unfinished Search",
                self._unfinished.describe() + "\n\nA project has one unfinished search at a time.",
                (RESUME, DISCARD_AND_START),
            )
            if action == RESUME:
                self.resume()
            elif action == DISCARD_AND_START:
                self._discard(lambda: self._run_new(start, step))
            return
        self._run_new(start, step)

    def _run_new(self, start: Callable[[AutotunerRequest], None], step: str) -> None:
        if self.execution_section.place != CLUSTER:
            start(self._snapshot_request())
        elif not self.execution_section.cluster:
            self._show_settings(step)
            dialogs.show_error(self, "No Cluster Selected", "Set up a cluster in the card Execution first.")
        elif self.threads.value() == widgets.THREAD_AUTO:
            self._show_settings(step)
            text = "Enter the number of threads: the nodes of the cluster differ from this computer."
            dialogs.show_error(self, "Number of Threads", text)
            self.threads.setFocus()
        else:
            self._prepare(self._snapshot_request(), self.execution_section.cluster, start)

    def _prepare(self, request: AutotunerRequest, cluster: str, begin: Callable[[AutotunerRequest], None]) -> None:
        """Log in on the cluster, and ask before the project is transferred for the first time."""
        self._preparing = True
        self.run_button.setEnabled(False)
        self.status.set("Connecting to " + cluster + "...", widgets.STATUS_BUSY)
        project = os.path.dirname(os.path.abspath(self.arguments.dot_dp))

        def end(start: bool) -> None:
            self._preparing = False
            self.execution_section.connection.refresh()
            self.update_tab_state()
            if start:
                begin(request)
            else:
                self.status.set("Autotuning was not started", widgets.STATUS_IDLE, reset_ms=3000)

        def ask(event: WorkEvent) -> None:
            if not isinstance(event, WorkFinished):
                return
            if event.error is not None:
                dialogs.show_error(self, "Cluster " + cluster, event.error)
                end(False)
                return
            title = "Transfer the project to " + cluster + "?"
            end(event.result is None or dialogs.ask_yes_no(self, title, event.result))

        def logged_in(connected: bool) -> None:
            if connected:
                start_work(self, lambda _context: cluster_access.first_transfer(cluster, project), ask)
            else:
                end(False)

        log_in(self, cluster, logged_in)

    def find_selection(self) -> None:
        """Let the optimizer predict a selection, on this computer."""
        if not self._can_start():
            return
        dot_dp = self.arguments.dot_dp
        obstacle = optimizer_selection.prediction_obstacle(dot_dp)
        optimizer_selection.discard_selection(dot_dp)
        self.optimizer_section.refresh(self.project_state.current_config, obstacle or "")
        self.views.setCurrentWidget(self.optimizer_section.chart)
        if obstacle is not None:
            return
        self._predicting = True
        self.optimizer_section.start_waiting()
        remote = self.execution_section.selected
        threads = self._prediction_threads()
        command = optimizer_command()
        env = {**os.environ, "OMP_NUM_THREADS": str(threads)}
        self._begin(self.find_button, "Predicting the best selection...", "Predicting…")
        self.console.set_text("")
        self.console.append_text(f"Predicting the most beneficial selection for {threads} threads...\n")
        if remote:
            self.console.append_text("The prediction assumes this computer, the measurement uses the cluster.\n")
        spec = JobSpec(command, dot_dp, CancelPolicy.SIGTERM_GROUP, env, new_session=True)
        if computer_measurement.is_needed(dot_dp, threads):
            self._measure_computer(threads, lambda: self._start_job(spec))
        else:
            self._start_job(spec)

    def _measure_computer(self, threads: int, then: Callable[[], None]) -> None:
        """Before the first prediction on this computer; the user has to accept or decline the formulas."""

        def end(measurement: Optional[ComputerMeasurement], decision: Optional[Decision], error: str) -> None:
            self._measurement = None
            if decision is not None:
                try:
                    decision.store(self.arguments.dot_dp, threads)
                except (SystemStoreError, OSError) as store_error:
                    self.console.append_text(f"The decision could not be stored: {store_error}\n")
            elif not error and (measurement is None or measurement.loop_models is not None):
                # stopped, or closed without a decision: the next prediction asks again
                self.console.append_text("The prediction was not started, as the measurement was not accepted.\n")
                self._end_prediction(None, True)
                return
            # the optimizer copes with missing formulas
            self.optimizer_section.waiting_page.start()
            then()

        self.optimizer_section.waiting_page.show_measurement()
        system = self.optimizer_section.load_system()
        self._measurement = measure_and_review(self, threads, system, self.console.append_text, end)

    def _end_prediction(self, returncode: Optional[int], cancelled: bool) -> None:
        """``returncode``: None if the optimizer could not be started."""
        self._predicting = False
        self.optimizer_section.end_waiting()
        self._end_run(self.find_button)
        if cancelled:
            self.status.set("Stopped", widgets.STATUS_IDLE, reset_ms=3000)
        elif returncode != 0 or self.optimizer_section.selection is None:
            self._show_failure("Prediction failed", "The optimizer failed, see its output below.")
        else:
            self.status.set("Predicted a selection", widgets.STATUS_OK, reset_ms=6000)

    def _show_failure(self, title: str, error: str) -> None:
        self.output_requested.emit()
        self.optimizer_section.refresh(self.project_state.current_config, error, title)
        self.header.chip.set_status(widgets.CHIP_ERROR, title, error)
        self.status.set(title, widgets.STATUS_FAIL, reset_ms=3000)

    def _start_measurement(
        self, request: AutotunerRequest, button: widgets.RunStopButton, configurations: List[str]
    ) -> None:
        section = self.optimizer_section
        if section.selection is None or not section.selection.suggestions:
            return
        dot_dp = self.arguments.dot_dp
        self._selection_run = _SelectionRun(
            button,
            request,
            list(configurations),
            PreviousResults(dot_dp),
            section.selection.suggestions,
            EvaluationProgress(
                configurations, optimizer_selection.get_local_threads(request.threads), len(request.scaling_threads)
            ),
        )
        section.measuring_row.start(self._selection_run.evaluation)
        section.evaluation_radio.setChecked(True)
        self._begin(button, "Measuring the speedup...", "Measuring…")
        self.views.setCurrentWidget(section.chart)
        self.console.set_text("")
        self._measure_next(self._selection_run)

    def _continue_measurement(self, run: _SelectionRun, returncode: Optional[int], cancelled: bool) -> None:
        """One configuration was measured. ``returncode``: None if the tuner could not be started."""
        measurement: Optional[SelectionMeasurement] = None
        if returncode == 0 and not cancelled:
            cluster = run.request.slurm.cluster if run.request.slurm is not None else ""
            threads = optimizer_selection.get_local_threads(run.request.threads)
            measurement = optimizer_selection.get_measurement(run.progress, run.measuring, threads, cluster)
        run.previous_results.restore(run.measuring)
        if cancelled:
            self._end_measurement("", stopped=True)
            return
        if measurement is None:
            optimizer_selection.discard_measurement(self.arguments.dot_dp, run.measuring)
            run.failed.append(run.measuring)
        else:
            optimizer_selection.store_measurement(self.arguments.dot_dp, measurement)
        if run.configurations:
            self.optimizer_section.refresh(self.project_state.current_config)
            self.optimizer_section.disable_actions()
            self._measure_next(run)
        elif run.failed:
            self._end_measurement(
                "Not measured: " + ", ".join(run.failed) + ". The sequential program does not compile or run, or the "
                "patches were refused. The output below tells the reason."
            )
        else:
            self._end_measurement("")

    def _measure_next(self, run: _SelectionRun) -> None:
        dot_dp = self.arguments.dot_dp
        run.measuring = run.configurations.pop(0)
        run.progress = ProgressModel()
        run.evaluation.enter(run.measuring)
        self.optimizer_section.measuring_row.update_progress()
        self.optimizer_section.show_step(
            self.optimizer_section.measure_label,
            "Comparing the selection with the sequential program: " + run.measuring,
        )
        self._launch_tuner(
            autotuner_command(
                replace(
                    run.request,
                    configuration=run.measuring,
                    # only this combination: none of the options of a search apply
                    algorithm="0",
                    hotspot_types="yes,no,maybe",
                    repetitions=max(run.request.repetitions, optimizer_selection.MIN_REPETITIONS),
                    local_workers=1,
                    mode=EVALUATE_MODE,
                    evaluate_ids=run.suggestions,
                    exact_combination=True,
                    search_space_ids=None,
                    time_budget_s=0.0,
                    correctness_config="",
                ),
                dot_dp,
            ),
            run.request.slurm.cluster if run.request.slurm is not None else "",
            run.request.slurm is not None,
        )

    def _end_measurement(self, error: str, stopped: bool = False) -> None:
        run, self._selection_run = self._selection_run, None
        assert run is not None
        self.optimizer_section.measuring_row.stop()
        self._end_run(run.button)
        self.project_state.publish(AutotuningFinished())
        if error:
            self._show_failure("Measurement failed", error)
            return
        if stopped:
            self.status.set("Stopped", widgets.STATUS_IDLE, reset_ms=3000)
        else:
            self.status.set("Measured the speedup", widgets.STATUS_OK, reset_ms=6000)
            if self.optimizer_section.verdict == GOOD:
                self.run_succeeded.emit()

    def apply_selection(self) -> None:
        section = self.optimizer_section
        if section.selection is None or self.running:
            return
        if section.verdict != GOOD:
            question = SLOWER_TEXT if section.measurements else UNMEASURED_TEXT
            if not dialogs.ask_yes_no(self, "Apply Selection", question):
                return
        self._apply_selection(section.selection.suggestions)

    def apply_search(self) -> None:
        if not self.running:
            self._apply_selection(self.optimizer_section.search.suggestions)

    def _start(self, request: AutotunerRequest) -> None:
        self._launch(
            autotuner_command(request, self.arguments.dot_dp),
            request.slurm.cluster if request.slurm is not None else "",
            request.slurm is not None,
            lambda: self._announce_request(request),
        )

    def _launch(
        self, command: List[str], cluster: str, uses_slurm: bool, announce: Callable[[], object] = lambda: None
    ) -> None:
        self._begin(self.run_button, "Autotuning in progress...", "Tuning…")
        self.optimizer_section.show_step(self.optimizer_section.search_label, "Measuring combinations…")
        self.views.setCurrentWidget(self.search_view)
        self.console.set_text("")
        self.console.append_text("Starting autotuning...\n")
        announce()
        self._start_live_plot()
        self._launch_tuner(command, cluster, uses_slurm)

    def _begin(self, button: widgets.RunStopButton, status: str, chip: str) -> None:
        self.running = True
        self._update_unfinished()
        button.set_running(True)
        self.update_tab_state()
        self.optimizer_section.disable_actions()
        self.set_busy(True)
        if button is self.run_button:
            self.output_requested.emit()  # the other steps are short, and their chart needs the room
        self.status.set(status, widgets.STATUS_BUSY)
        self.header.chip.set_status(widgets.CHIP_BUSY, chip)

    def _start_live_plot(self) -> None:
        self.progress_model = ProgressModel()
        self.stage_view.set_model(StageGraphModel())
        self.stage_view.follow_check.setChecked(True)
        self._show_plot_or_caption(WAITING_PLOT_TEXT)
        self._redraw_plot()
        self._update_tiles()

    def _launch_tuner(self, command: List[str], cluster: str, uses_slurm: bool) -> None:
        self._uses_slurm = uses_slurm
        self._reported_not_applied = 0
        self._running_on = cluster
        # SIGINT (not SIGTERM/terminate()) so the autotuner's search loop takes the same KeyboardInterrupt path as a
        # manual Ctrl+C, letting it finish gracefully and save the best solution found so far. Sent to the process
        # group as a terminal does, so the program it is measuring stops too instead of running on.
        self._start_job(JobSpec(command, self.arguments.dot_dp, CancelPolicy.SIGINT_GROUP, new_session=True))

    def _start_job(self, spec: JobSpec) -> None:
        events: "queue.Queue[JobEvent]" = queue.Queue()
        job = JobRunner(spec, events)
        self._job = job
        QtJobAdapter(self, events, self._on_job_event).start()
        job.start()

    def _on_job_event(self, event: JobEvent) -> None:
        """Handle one event of the autotuner job (main thread)."""
        if isinstance(event, JobOutput):
            # Structured progress events drive the live plot and are kept out of the console; everything else is
            # echoed to the console. Events are extracted from anywhere in the line: stdout and stderr share one
            # stream, so a progress bar redraw can leave its bar text in front of an event.
            if self._predicting:
                prefix, ingest = OPTIMIZER_PREFIX, self.optimizer_section.waiting_page.ingest
            else:
                prefix, ingest = PROGRESS_PREFIX, self._on_progress
            progress_events, residual = split_progress_events(event.line + "\n", prefix)
            for progress_event in progress_events:
                ingest(progress_event)
            cleaned = clean_ansi_output(residual.rstrip("\n"))
            if cleaned:
                self.console.append_text(cleaned + "\n")
        elif isinstance(event, JobFinished):
            self._job = None
            if self._predicting:
                self._end_prediction(event.returncode, event.cancelled)
            elif self._selection_run is not None:
                self._continue_measurement(self._selection_run, event.returncode, event.cancelled)
            elif event.cancelled:
                # the tuner keeps what it measured until the stop, whatever its exit code
                self.console.append_text("\nAutotuning stopped.\n")
                self._on_complete(stopped=True)
            elif event.returncode != 0:
                self.console.append_text(f"\nError: Autotuner exited with return code {event.returncode}\n")
                self._on_complete(error=True)
            else:
                self.console.append_text("\nAutotuning completed.\n")
                self._on_complete()
        elif isinstance(event, JobFailedToStart):
            self._job = None
            self.console.append_text(f"\nError: {event.error}\n")
            if self._predicting:
                self._end_prediction(None, False)
            elif self._selection_run is not None:
                self._continue_measurement(self._selection_run, None, False)
            else:
                self._on_complete(error=True)

    def _snapshot_request(self) -> AutotunerRequest:
        """Read the panel into an immutable request."""
        selected_types = [hotspot_type for hotspot_type, check in self.hotspot_type_checks.items() if check.isChecked()]
        hotspot_types = ",".join(selected_types) if selected_types else "yes,no,maybe"

        # an unusable value falls back to measuring each candidate once (the field only offers whole numbers >= 1,
        # the check keeps the request valid whatever the field is changed to)
        repetitions = self.repetitions.value()
        repetitions_warning = validate_repetitions(repetitions)
        if repetitions_warning is not None:
            repetitions = DEFAULT_TUNING_REPETITIONS

        mode = self.mode()
        evaluate_ids: Tuple[str, ...] = ()
        search_space_ids: Optional[Tuple[str, ...]] = None
        if mode == EVALUATE_MODE:
            evaluate_ids = tuple(self.evaluate_selector.get_selected_ids())
        elif not self.search_space_selector.is_all_selected():
            search_space_ids = tuple(self.search_space_selector.get_selected_ids())

        configuration = self.project_state.current_config or "tiny"
        algorithm = self._selected_algorithm()
        correctness = self.correctness_combo.currentText()
        slurm = self.execution_section.request()
        # the options of the ceiling-guided search are read for that algorithm only
        time_budget_s = (
            float(self.budget_minutes.value() * 60) if algorithm == CEILING_ALGORITHM and slurm is None else 0.0
        )
        correctness_config = (
            correctness
            if algorithm == CEILING_ALGORITHM and correctness not in ("", SAME_CONFIGURATION, configuration)
            else ""
        )
        return AutotunerRequest(
            configuration=configuration,
            hotspot_types=hotspot_types,
            threads=self.threads.value(),
            repetitions=repetitions,
            repetitions_warning=repetitions_warning,
            algorithm=algorithm,
            log_level=self.log_level.currentText(),
            mode=mode,
            evaluate_ids=evaluate_ids,
            search_space_ids=search_space_ids,
            kept_build_trees=self.kept_build_trees_check.isChecked(),
            local_workers=self.execution_section.parallel_builds(),
            time_budget_s=time_budget_s,
            correctness_config=correctness_config,
            slurm=slurm,
        )

    def _announce_request(self, request: AutotunerRequest) -> None:
        output: Callable[[str], None] = self.console.append_text
        if request.repetitions_warning is not None:
            output(
                "Ignoring the repetition count: " + request.repetitions_warning + ". Measuring each candidate once.\n"
            )

        output("Configuration:\n")
        output(f"  Configuration: {request.configuration}\n")
        output(f"  Hotspot Types: {request.hotspot_types}\n")
        output(f"  Threads: {request.threads}\n")
        output(f"  Repetitions: {request.repetitions}\n")
        output(f"  Algorithm: {request.algorithm}\n")
        if request.algorithm == CEILING_ALGORITHM:
            budget = f"{request.time_budget_s / 60:g} min" if request.time_budget_s > 0 else "unlimited"
            output(f"  Time budget: {budget}\n")
            output(f"  Correctness on: {request.correctness_config or request.configuration}\n")
        if request.slurm is not None:
            place = request.slurm.cluster or "Slurm"
            output(f"  Run on: {place} (job file header: {self.execution_section.header_label.text()})\n")
        output(f"  Log Level: {request.log_level}\n\n")

        if request.mode == EVALUATE_MODE:
            if request.evaluate_ids:
                output("Evaluating specific combination: " + ", ".join(request.evaluate_ids) + "\n")
            else:
                output("No suggestions selected to evaluate; running the search algorithm instead.\n")
        elif request.search_space_ids is not None:
            output(
                "Restricting search space to suggestion IDs: "
                + (", ".join(request.search_space_ids) or "(none)")
                + "\n"
            )
        output("Running autotuner...\n\n")

    @property
    def cluster_in_use(self) -> str:
        """The cluster a search is running on; empty: none."""
        return self._running_on

    def _end_run(self, button: widgets.RunStopButton) -> None:
        self.running = False
        self._running_on = ""
        self.connection_banner.hide()

        self._update_unfinished()

        # progress.jsonl is the authoritative record of the finished run: rebuild the plot from it, so the final view
        # is complete even if a live event was lost
        self._load_progress_from_file()
        self._show_plot_or_caption(NO_PLOT_TEXT)

        button.set_running(False, enabled_after=autotuning_missing(self.arguments.dot_dp) is None)
        self.update_tab_state()

        self.set_busy(False)
        self._refresh_suggestions_display()

    def _on_complete(self, error: bool = False, stopped: bool = False) -> None:
        self._end_run(self.run_button)
        if stopped:
            self.project_state.publish(AutotuningFinished())
            self.status.set("Autotuning stopped", widgets.STATUS_IDLE, reset_ms=3000)
        elif not error:
            self.project_state.publish(AutotuningFinished())
            not_applied = self.progress_model.counts()[3]
            if not_applied:
                self.status.set(
                    f"⚠ Autotuning completed - {not_applied} configuration(s) could not be patched",
                    widgets.STATUS_FAIL,
                    reset_ms=6000,
                )
            else:
                self.status.set("Autotuning completed successfully", widgets.STATUS_OK, reset_ms=6000)
            self.run_succeeded.emit()
        else:
            self.status.set("Autotuning failed", widgets.STATUS_FAIL, reset_ms=3000)
            self.header.chip.set_status(
                widgets.CHIP_ERROR, "Autotuning failed", "See the Autotuning tab of the output pane for the details."
            )

    def stop(self) -> None:
        if self._job is not None:
            self._job.cancel()
        if self._measurement is not None:
            self._measurement.cancel()  # ends with the benchmark, which takes some seconds
        tuning = not self._predicting and self._selection_run is None
        for button in (self.find_button, self.optimizer_section.measure_button, self.run_button):
            button.set_stopping()  # only the running one
        self.project_state.publish(ResultsChanged())
        self.status.set("Stopping autotuning..." if tuning else "Stopping...", widgets.STATUS_STOP)

    def confirm_close(self) -> bool:
        """Ask what becomes of a running search when the window closes; whether it may."""
        if self._job is None or self._predicting or self._selection_run is not None:
            return True  # nothing worth to be resumed: both steps are quickly repeated
        if self._uses_slurm:
            waiting = "Its Slurm jobs go on, and their results are collected when the search is resumed."
        else:
            waiting = "The candidate that is running now is measured again then."
        action = dialogs.ask_action(
            self,
            "Autotuning Is Running",
            "The search ends with this window. It can be resumed later: " + waiting,
            (RESUME_LATER, END_SEARCH),
        )
        self._leave = action == RESUME_LATER
        return action is not None

    def cancel_jobs(self) -> None:
        if self._job is None:
            return
        if self._leave:
            self._job.leave()
        else:
            self._job.cancel()
