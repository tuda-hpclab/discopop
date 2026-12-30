# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The two steps of the Autotuning stage: their results, the charts of the prediction and what to do next.

Shows what ``services/optimizer_selection.py`` and ``services/autotuner_results.py`` read from the disk; the panel runs
the jobs and places the charts and the table.
"""

import os
from functools import partial
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, cast

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QProgressBar,
    QRadioButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.plots import selection_chart
from discopop_library.ProjectManager.qt_gui import chart_embedding, widgets
from discopop_library.ProjectManager.qt_gui.cost_tree_window import CostTreeWindow
from discopop_library.ProjectManager.qt_gui.evaluation_view import EVALUATE, EVALUATE_TIP, EvaluationView
from discopop_library.ProjectManager.qt_gui.measurement_review import measure_and_review
from discopop_library.ProjectManager.qt_gui.selected_suggestions import SelectedSuggestions
from discopop_library.ProjectManager.services import optimizer_selection as service
from discopop_library.ProjectManager.services.autotuner_results import SearchResult, read_search_result
from discopop_library.ProjectManager.services.computer_measurement import ComputerMeasurement, Decision
from discopop_library.ProjectManager.services.cost_tree import cost_tree_path, read_cost_tree
from discopop_library.ProjectManager.services.optimizer_selection import Selection, SelectionMeasurement
from discopop_library.ProjectManager.services.evaluation_progress import EvaluationProgress
from discopop_library.ProjectManager.services.prediction_evaluation import Predictions, evaluate, read_predictions
from discopop_library.ProjectManager.services.prediction_progress import PredictionProgress
from discopop_library.discopop_optimizer.classes.system import system_store
from discopop_library.discopop_optimizer.utilities.progress import PHASES

MEASURE = "Measure Speedup"
MEASURE_TIP = "Compares the run time of the sequential program and of the selection. The output is not checked."
LEGEND = f'<span style="color:{selection_chart.SELECTED_COLOR}">■</span> selected&nbsp;&nbsp; ' + (
    f'<span style="color:{selection_chart.OTHER_COLOR}">■</span> not selected'
)
# narrower, the title is cut
_LOOPS_WIDTH_PX = 560
NOT_PREDICTED = "Not run yet: the optimizer predicts the most beneficial loops from the hotspot data."
SAVINGS = "Predicted Savings"
EVALUATION = "Evaluation"
_MAX_LINES = 2  # of the measurements, the others are only shown in the evaluation
NOT_MEASURED = "Not measured yet: the speedup of the selection"
_BAR_WIDTH_PX = 420
_BAR_STEPS = 1000
NO_CHART = "Predict a selection to see which loops pay off."
OUTDATED = "Out of date: the suggestions, the hotspot data, the sources or the system setup changed since."
NOTHING_SELECTED = "The optimizer expects none of the rated loops to pay off."

BEST = "★ best"
APPLY = "Apply"
PREDICTION_TITLE = "1 Prediction"
SEARCH_TITLE = "2 Autotuning"
NOT_SEARCHED = (
    "Not run yet: searches for a better combination by measuring many of them, which takes longer than the prediction."
)
SEARCH_OUTDATED = "Out of date: the suggestions changed since."

EXPLORE = "Explore Cost Functions…"
EXPLORE_TIP = "Shows the estimated costs of the functions and loops, and how the program scales with the threads"
NO_COSTS = "Predict the selection again: this prediction did not store the cost functions, or an older version did."

# the steps
_CARD_MARGINS = 32
PREDICTION = "prediction"
SEARCH = "search"

# the states of the verdict
GOOD = "good"
BAD = "bad"
OPEN = "open"  # nothing predicted or measured yet, or outdated


def _caption(text: str) -> QLabel:
    """A caption at the top of a tab, apart from the frame of the tab."""
    label = widgets.caption_label(text)
    label.setContentsMargins(8, 4, 8, 4)
    return label


class _ChartCard(QFrame):
    """A chart in a frame, below a caption that does not scroll with it."""

    def __init__(self, caption: str) -> None:
        super().__init__()
        self.setObjectName(widgets.CARD_NAME)
        canvas_widget, self.figure, self.canvas, _toolbar = chart_embedding.create_canvas(toolbar=False)
        self.area = chart_embedding.ScrollableChart(canvas_widget, self.canvas)
        layout = widgets.vbox(_caption(caption), self.area, margins=4)
        layout.setStretchFactor(self.area, 1)
        self.setLayout(layout)

    def redraw(self, width: int, height: int) -> None:
        self.area.set_needed_size(width, height)
        chart_embedding.redraw(self.canvas)


class _WaitingPage(QWidget):
    """Shows how far the optimizer is and what it is doing."""

    def __init__(self, dot_dp: str) -> None:
        super().__init__()
        self._dot_dp = dot_dp
        self._progress = PredictionProgress(dot_dp)
        self.bar = QProgressBar()
        self.bar.setFixedWidth(_BAR_WIDTH_PX)
        self.remaining_label = widgets.caption_label("")
        self.phases = QLabel()
        column = widgets.vbox(None, self.bar, self.remaining_label, self.phases, None, spacing=10)
        self.setLayout(widgets.hbox(None, column, None, margins=24))
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._refresh)

    def start(self) -> None:
        self._progress = PredictionProgress(self._dot_dp)
        self.bar.setRange(0, _BAR_STEPS)
        self._show_phase()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def ingest(self, event: Dict[str, Any]) -> None:
        if event.get("event") == "phase" and event.get("phase") in PHASES:
            self._progress.enter(str(event["phase"]))
            self._show_phase()

    def show_measurement(self) -> None:
        """Before the prediction starts."""
        self.stop()
        self.bar.setRange(0, 0)  # it is unknown how long the user needs for the decision
        self.remaining_label.setText("Once for all projects, takes about 10 seconds")
        self.phases.setText("<b>▸ Measure this computer…</b>")

    def _refresh(self) -> None:
        self.bar.setValue(int(self._progress.get_share() * _BAR_STEPS))
        remaining = self._progress.get_remaining_time()
        if remaining is None:
            self.remaining_label.setText("The remaining time is known from the second prediction on")
        elif remaining < 1:
            self.remaining_label.setText("Almost done")
        else:
            text = f"{remaining:.0f} s" if remaining < 90 else f"{remaining / 60:.0f} min"
            self.remaining_label.setText(f"About {text} left")

    def _show_phase(self) -> None:
        texts = []
        reached = list(PHASES).index(self._progress.phase)
        for index, title in enumerate(PHASES.values()):
            if index < reached:
                texts.append(f'<span style="color:{widgets.STATUS_OK}">✓ {title}</span>')
            elif index == reached:
                texts.append(f"<b>▸ {title}…</b>")
            else:
                texts.append(f'<span style="color:{widgets.STATUS_IDLE}">○ {title}</span>')
        self.phases.setText("<br>".join(texts))
        self._refresh()


class _MeasuringRow(QWidget):
    """How far the measurement of the selection is, above the results it adds to."""

    def __init__(self) -> None:
        super().__init__()
        self._progress: Optional[EvaluationProgress] = None
        self.bar = QProgressBar()
        self.bar.setFixedWidth(_BAR_WIDTH_PX // 2)
        self.label = QLabel()
        self.label.setWordWrap(True)
        row = widgets.hbox(self.bar, self.label, spacing=12)
        row.setStretchFactor(self.label, 1)
        self.setLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.update_progress)
        self.hide()

    def start(self, progress: EvaluationProgress) -> None:
        self._progress = progress
        self.bar.setRange(0, progress.total)
        self.update_progress()
        self.show()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def update_progress(self) -> None:
        if self._progress is not None:
            self.bar.setValue(self._progress.finished)
            self.label.setText(self._progress.describe())


class OptimizerSection(QWidget):
    """The card with the two steps of the stage, the prediction and the search of the autotuner: their results and
    actions. ``chart`` and ``suggestions`` are placed by the panel, which owns ``find_button`` and ``run_button``."""

    def __init__(
        self,
        dot_dp: str,
        find_button: widgets.RunStopButton,
        run_button: widgets.RunStopButton,
        apply_selection: Callable[[], None],
        apply_search: Callable[[], None],
        measure: Callable[[], None],
        evaluate: Callable[[], None],
        stop: Callable[[], None],
        is_busy: Callable[[], bool],
        on_measured: Callable[[], object],
        log: Callable[[str], object],
        parent: Optional[QWidget] = None,
    ) -> None:
        """``is_busy``: whether something runs whose measurements would be disturbed; ``on_measured``: called when the
        values of this computer have changed; ``log``: gets the text of its measurement for the console."""
        super().__init__(parent)
        self._dot_dp = dot_dp
        self._is_busy = is_busy
        self._on_measured = on_measured
        self._log = log
        self.selection: Optional[Selection] = None
        self.measurements: List[SelectionMeasurement] = []
        self.search = SearchResult()
        self.verdict = OPEN
        # the step with the better combination for the configuration: PREDICTION, SEARCH or empty
        self.best = ""

        self.predict_label = QLabel()
        self.measure_label = QLabel()
        self.search_label = QLabel()
        for label in (self.predict_label, self.measure_label, self.search_label):
            label.setWordWrap(True)
        self.best_labels = {step: QLabel(BEST) for step in (PREDICTION, SEARCH)}
        for label in self.best_labels.values():
            widgets.set_label_color(label, widgets.STATUS_OK)
        self.banner = widgets.WarningBanner()
        self.suggestions = SelectedSuggestions(dot_dp)
        self.find_button = find_button
        self._prediction_buttons: List[QWidget] = [find_button]
        self.run_button = run_button
        self.measure_button = widgets.RunStopButton(MEASURE, measure, stop)
        self.measure_button.setToolTip(MEASURE_TIP)
        self.evaluate_button = widgets.RunStopButton(EVALUATE, evaluate, stop)
        self.evaluate_button.setToolTip(EVALUATE_TIP)
        self.apply_button = widgets.create_button(APPLY, apply_selection)
        self.apply_button.setToolTip("Open Apply Suggestions with the predicted selection")
        self.apply_search_button = widgets.create_button(APPLY, apply_search)
        self.apply_search_button.setToolTip("Open Apply Suggestions with the combination the autotuning found")
        self.run_label = widgets.caption_label("")

        card = widgets.FormSection()
        # a grid: the rows of a form are too low for wrapped labels
        rows = QGridLayout()
        rows.setColumnStretch(1, 1)
        rows.setHorizontalSpacing(16)
        self.search_actions = widgets.hbox(run_button, self.apply_search_button, None)
        # those which move into the second row
        self._result_buttons = [self.measure_button, self.evaluate_button, self.apply_button]
        self.prediction_actions = widgets.hbox(find_button, *self._result_buttons, None)
        self._second_actions = widgets.hbox(None)  # used in narrow windows, see _arrange_actions
        prediction = (
            self.predict_label,
            self.measure_label,
            widgets.vbox(self.prediction_actions, self._second_actions, spacing=6),
            self.run_label,
        )
        row = 0
        for step, title, lines in (
            (PREDICTION, PREDICTION_TITLE, prediction),
            (SEARCH, SEARCH_TITLE, (self.search_label, self.search_actions)),
        ):
            if row:
                rows.setRowMinimumHeight(row, 8)
                row += 1
            rows.addWidget(widgets.heading_label(title), row, 0, Qt.AlignmentFlag.AlignTop)
            rows.addWidget(self.best_labels[step], row, 2, Qt.AlignmentFlag.AlignTop)
            for line in lines:
                if isinstance(line, QWidget):
                    # beside the mark of the better step, or below it
                    rows.addWidget(line, row, 1, 1, 1 if line is lines[0] else 2)
                else:
                    rows.addLayout(line, row, 0, 1, 3)  # the buttons need the room in narrow windows
                row += 1
        cast(QVBoxLayout, card.layout()).addLayout(rows)

        self.chart = QStackedWidget()
        self.chart.addWidget(widgets.empty_state_label(NO_CHART))
        self.loops_chart = _ChartCard(LEGEND)
        self.evaluation_view = EvaluationView()
        self.results = QStackedWidget()
        self.results.addWidget(self.loops_chart)
        self.results.addWidget(self.evaluation_view)
        self.savings_radio = QRadioButton(SAVINGS)
        self.evaluation_radio = QRadioButton(EVALUATION)
        self.savings_radio.setChecked(True)
        self.evaluation_radio.toggled.connect(lambda checked: self.results.setCurrentIndex(int(checked)))
        self.cost_button = widgets.create_button(EXPLORE, self._explore_costs)
        self._cost_window: Optional[CostTreeWindow] = None
        chart_page = QWidget()
        choice = widgets.hbox(QLabel("Show:"), self.savings_radio, self.evaluation_radio, None, self.cost_button)
        self.measuring_row = _MeasuringRow()
        page_layout = widgets.vbox(choice, self.measuring_row, self.results, margins=4)
        page_layout.setStretchFactor(self.results, 1)
        chart_page.setLayout(page_layout)
        self.chart.addWidget(chart_page)
        self.waiting_page = _WaitingPage(dot_dp)
        self.chart.addWidget(self.waiting_page)
        self._is_waiting = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(widgets.CARD_SPACING)
        layout.addWidget(card)
        layout.addWidget(self.banner)
        # the chart below gives way, not the buttons
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.banner.hide()

    def add_settings_buttons(self, buttons: Mapping[str, QWidget]) -> None:
        """Each step (PREDICTION, SEARCH) has a button for its settings, after the one which runs it."""
        self.prediction_actions.insertWidget(1, buttons[PREDICTION])
        self.search_actions.insertWidget(1, buttons[SEARCH])
        self._prediction_buttons = [self.find_button, buttons[PREDICTION], *self._result_buttons]

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._arrange_actions()

    def _arrange_actions(self) -> None:
        """The buttons of the prediction in two rows if one is too narrow for them."""
        spacing = self.prediction_actions.spacing()
        needed = sum(button.sizeHint().width() + spacing for button in self._prediction_buttons) - spacing
        is_narrow = needed > self.width() - _CARD_MARGINS
        if is_narrow != (self._second_actions.indexOf(self.apply_button) >= 0):
            target, index = (self._second_actions, 0) if is_narrow else (self.prediction_actions, 2)
            for offset, button in enumerate(self._result_buttons):
                target.insertWidget(index + offset, button)

    def disable_actions(self) -> None:
        """While a step runs; :meth:`refresh` decides again after it."""
        for button in (*self._result_buttons, self.apply_search_button):
            button.setEnabled(False)

    def show_step(self, label: QLabel, text: str) -> None:
        """What a running step does, in the label of its result."""
        self.banner.hide()
        label.setText(text)
        label.show()
        widgets.set_label_color(label, widgets.STATUS_BUSY)

    def start_waiting(self) -> None:
        """The optimizer runs: its progress is shown instead of the results until :meth:`end_waiting`."""
        self.show_step(self.predict_label, "The optimizer rates the loops…")
        if self._cost_window is not None:
            self._cost_window.close()  # shows the last prediction
        self._is_waiting = True
        self.savings_radio.setChecked(True)
        self.waiting_page.start()
        self.chart.setCurrentWidget(self.waiting_page)

    def _explore_costs(self) -> None:
        if self._cost_window is None:
            tree = read_cost_tree(self._dot_dp)
            if tree is None:
                self.cost_button.setEnabled(False)
                self.cost_button.setToolTip(NO_COSTS)
                return
            system = self.load_system()
            if system is not None and system_store.LOOP_MODELS in system:  # can be newer than the prediction
                tree.set_models(system_store.get_loop_models(system, tree.threads))
            self._cost_window = CostTreeWindow(tree, partial(self._measure, tree.threads), self._is_busy, self)
            self._cost_window.destroyed.connect(self._forget_cost_window)
        self._cost_window.show()
        self._cost_window.raise_()

    def load_system(self) -> Optional[system_store.System]:
        try:
            return system_store.load_system(self._dot_dp)
        except system_store.SystemStoreError:
            return None  # reported by the system window and the next prediction

    def _measure(self, threads: int, parent: QWidget, on_end: Callable[[Optional[Dict[str, Any]], str], None]) -> None:
        def end(measurement: Optional[ComputerMeasurement], decision: Optional[Decision], error: str) -> None:
            if decision is None:
                on_end(None, error or (measurement.problem if measurement is not None else ""))
                return
            try:
                decision.store(self._dot_dp, threads)
            except (system_store.SystemStoreError, OSError) as store_error:
                on_end(None, str(store_error))
                return
            system = self.load_system()
            on_end(system_store.get_loop_models(system, threads) if system is not None else None, "")
            self._on_measured()

        measure_and_review(parent, threads, self.load_system(), self._log, end)

    def _forget_cost_window(self) -> None:
        self._cost_window = None

    def end_waiting(self) -> None:
        """Call :meth:`refresh` afterwards."""
        self._is_waiting = False
        self.waiting_page.stop()

    def refresh(self, configuration: Optional[str], error: str = "", error_title: str = "Prediction failed") -> None:
        """Show what is on the disk; ``error``: why the last step ended early."""
        self.selection = service.read_selection(self._dot_dp)
        measurements = service.read_measurements(self._dot_dp).values() if self.selection else []
        self.measurements = sorted(measurements, key=lambda m: m.configuration != configuration)
        outdated = service.is_outdated(self._dot_dp)
        self._show_prediction(outdated)
        self._show_measurements(outdated)
        self.search = read_search_result(self._dot_dp, configuration or "")
        self._show_search(configuration)
        self.suggestions.refresh(self.selection, self.search, configuration)
        problem = error or self._get_problem(configuration)
        self.verdict = BAD if problem else GOOD if self.measurements and not outdated else OPEN
        self.banner.setVisible(bool(problem))
        if problem:
            self.banner.set_message(error_title if error else "No good selection found", problem)
        selected = self.selection is not None and bool(self.selection.suggestions) and not outdated
        self.apply_button.setEnabled(selected and all(m.status == service.VALID for m in self.measurements))
        self.measure_button.setEnabled(selected)
        self.evaluate_button.setEnabled(selected)
        self.apply_search_button.setEnabled(bool(self.search.suggestions) and not self.search.is_outdated)
        self.best = self._get_best(configuration)
        for step, label in self.best_labels.items():
            label.setVisible(self.best == step and self.verdict != OPEN and self.search.exists)
        next_button = self._get_next(selected, bool(error))
        for button in (
            self.find_button,
            *self._result_buttons,
            self.run_button,
            self.apply_search_button,
        ):
            self._set_primary(button, button is next_button)
        self._draw_chart()

    def _get_best(self, configuration: Optional[str]) -> str:
        search = self.search
        found = bool(search.suggestions) and not search.is_outdated
        if self.verdict == GOOD and self.selection is not None:
            is_same = set(search.suggestions) == set(self.selection.suggestions)
            # speedups of different machines are not comparable
            is_faster = not search.machine and search.speedup is not None and self._is_faster(search, configuration)
            if not found or is_same or is_faster:
                return PREDICTION
        return SEARCH if found else ""

    def _is_faster(self, search: SearchResult, configuration: Optional[str]) -> bool:
        """Clearly: single measurements differ."""
        return any(
            m.configuration == configuration and m.speedup > (search.speedup or 0.0) * (1 + service.MIN_GAIN)
            for m in self.measurements
        )

    def _get_next(self, selected: bool, failed: bool) -> Optional[QPushButton]:
        """The recommended action, None after a failed step."""
        if failed:
            return None
        if selected and self.verdict == OPEN:
            return self.measure_button
        if self.best:
            return self.apply_button if self.best == PREDICTION else self.apply_search_button
        return self.run_button if self.verdict == BAD else self.find_button

    def _show_search(self, configuration: Optional[str]) -> None:
        search = self.search
        text, color = NOT_SEARCHED, widgets.STATUS_IDLE
        if search.exists and search.is_outdated:
            text, color = SEARCH_OUTDATED, widgets.STATUS_STOP
        elif search.exists and not search.suggestions:
            text = f"No combination was faster than the sequential program for {configuration}"
        elif search.exists:
            count = len(search.suggestions)
            text, color = f"{count} suggestion{'' if count == 1 else 's'} selected", widgets.STATUS_OK
            if search.speedup is not None:
                text += f", {configuration}: {search.speedup:.2f}x"
            if search.machine:
                text += " on " + search.machine
        self.search_label.setText(text)
        widgets.set_label_color(self.search_label, color)

    def _draw_chart(self) -> None:
        if self._is_waiting:
            return
        if self.selection is None or not self.selection.loops:
            self.chart.setCurrentIndex(0)
            return
        selection_chart.render_loops(self.loops_chart.figure, self.selection)
        self.loops_chart.redraw(_LOOPS_WIDTH_PX, selection_chart.needed_height(self.selection))
        # without a suggestion that can be measured, there is nothing to compare
        predictions = read_predictions(self._dot_dp) if self.selection.suggestions else Predictions()
        self.evaluation_view.show_evaluations(evaluate(predictions, self.measurements), predictions)
        has_costs = os.path.exists(cost_tree_path(self._dot_dp))
        self.cost_button.setEnabled(has_costs)
        self.cost_button.setToolTip(EXPLORE_TIP if has_costs else NO_COSTS)
        self.chart.setCurrentIndex(1)

    def _show_prediction(self, outdated: bool) -> None:
        if self.selection is None:
            text, color = NOT_PREDICTED, widgets.STATUS_IDLE
        elif outdated:
            text, color = OUTDATED, widgets.STATUS_STOP
        else:
            selected = sum(loop.selected for loop in self.selection.loops)
            text, color = f"{selected} of {len(self.selection.loops)} rated loops selected", widgets.STATUS_OK
            if selected:
                text += f", saving {self.selection.saved_share:.0%} compared to sequential execution"
            if self.selection.without_patch:
                text += "; without a patch: " + ", ".join(self.selection.without_patch)
        self.predict_label.setText(text)
        widgets.set_label_color(self.predict_label, color)

    def _show_measurements(self, outdated: bool) -> None:
        if not self.measurements:
            text, color = NOT_MEASURED, widgets.STATUS_IDLE
        else:
            lines = [m.configuration + ": " + m.describe() for m in self.measurements]
            if len(lines) > _MAX_LINES:
                lines[1:] = [f"and {len(lines) - 1} other configurations, see {EVALUATION}"]
            text = "\n".join(lines)
            color = widgets.STATUS_OK if service.is_good(self.measurements) else widgets.STATUS_FAIL
            if outdated:
                color = widgets.STATUS_IDLE
        self.measure_label.setText(text)
        self.measure_label.setVisible(self.selection is not None)
        widgets.set_label_color(self.measure_label, color)

    def _get_problem(self, configuration: Optional[str]) -> str:
        if self.selection is None or service.is_outdated(self._dot_dp):
            return ""
        if not self.selection.suggestions:
            return NOTHING_SELECTED + " " + self._continue_hint()
        if not self.measurements or service.is_good(self.measurements):
            return ""
        failed = [m for m in self.measurements if m.status != service.VALID]
        if failed:
            reasons = ", ".join(m.configuration + ": " + m.describe() for m in failed)
            return "The selection can not be used (" + reasons + "). " + self._continue_hint()
        return "The selection is not faster than the sequential program. " + self._continue_hint()

    @staticmethod
    def _continue_hint() -> str:
        return "The autotuning can search for a better combination by measuring many of them, which takes longer."

    @staticmethod
    def _set_primary(button: QPushButton, primary: bool) -> None:
        if isinstance(button, widgets.RunStopButton) and button.is_running():
            return  # it stops the step, e.g. between the measurements of two configurations
        widgets.set_button_variant(button, widgets.VARIANT_PRIMARY if primary else widgets.VARIANT_DEFAULT)

    def chip(self) -> Optional[Tuple[str, str]]:
        """Level and text for the header of the panel; None: nothing was predicted."""
        if self.verdict == BAD:
            return widgets.CHIP_WARN, "No good selection found"
        if self.verdict == GOOD:
            speedups = [f"{m.speedup:.2f}x" for m in self.measurements]
            return widgets.CHIP_OK, "Selection measured: " + ", ".join(speedups)
        if self.selection is not None and not service.is_outdated(self._dot_dp):
            return widgets.CHIP_IDLE, "Selection predicted, not measured"
        return None
