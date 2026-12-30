# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The predicted selection in the Autotuning stage: its state, its chart and what to do with it.

Shows what ``services/optimizer_selection.py`` reads from the disk; the panel runs the jobs and places the chart and the
table.
"""

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, cast

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.plots import selection_chart
from discopop_library.ProjectManager.qt_gui import chart_embedding, widgets
from discopop_library.ProjectManager.services import optimizer_selection as service
from discopop_library.ProjectManager.services.optimizer_selection import Selection, SelectionMeasurement
from discopop_library.discopop_optimizer.utilities.progress import PHASES

COLUMNS = ("ID", "Loop", "Predicted saving", "Result")
CONTINUE = "Continue with Autotuning"
HIDE = "Hide Autotuning"
MEASURE = "Measure Speedup"
MEASURE_TIP = "Compares the run time of the sequential program and of the selection. The output is not checked."
LEGEND = f'<span style="color:{selection_chart.SELECTED_COLOR}">■</span> selected&nbsp;&nbsp; ' + (
    f'<span style="color:{selection_chart.OTHER_COLOR}">■</span> not selected'
)
MEASUREMENTS_LEGEND = f'<span style="color:{selection_chart.SELECTED_COLOR}">■</span> faster&nbsp;&nbsp; ' + (
    f'<span style="color:{selection_chart.OTHER_COLOR}">■</span> not faster, or failed'
)
# narrower, the titles are cut
_LOOPS_WIDTH_PX = 560
_MEASUREMENTS_WIDTH_PX = 280
_HISTORY_HEIGHT_PX = 240
NOT_PREDICTED = "Not run yet: the optimizer predicts the most beneficial loops from the hotspot data."
NOT_MEASURED = "Not run yet: compares the run time of the selection with the sequential program."
WAITING = "The solution is shown here as soon as the loops are selected."
NO_CHART = "Predict a selection to see which loops pay off."
OUTDATED = "Out of date: the suggestions, the hotspot data or the sources changed since."
NOTHING_SELECTED = "The optimizer expects none of the rated loops to pay off."
COVERAGE = (
    "Rated are do-all and reduction loops of hot functions with hotspot measurements. Tasks, agent-approved "
    "suggestions and all other loops are only tried by the autotuning."
)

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
    """Shows what the optimizer is doing and how its solution develops."""

    def __init__(self) -> None:
        super().__init__()
        self.phases = QLabel()
        self.phases.setContentsMargins(8, 6, 8, 4)
        self.chart = _ChartCard("Every step adds a loop to the selection.")
        self.stack = QStackedWidget()
        self.stack.addWidget(widgets.empty_state_label(WAITING))
        self.stack.addWidget(self.chart)
        layout = widgets.vbox(self.phases, self.stack, margins=4)
        layout.setStretchFactor(self.stack, 1)
        self.setLayout(layout)
        self.steps: List[Tuple[str, float]] = []

    def start(self) -> None:
        self.steps = []
        self.stack.setCurrentIndex(0)
        self._show_phase(next(iter(PHASES)))

    def ingest(self, event: Dict[str, Any]) -> None:
        if event.get("event") == "phase" and event.get("phase") in PHASES:
            self._show_phase(str(event["phase"]))
        elif event.get("event") == "step":
            self.steps.append((str(event["change"]), float(event["share"])))
            selection_chart.render_history(self.chart.figure, self.steps)
            self.chart.redraw(_LOOPS_WIDTH_PX, _HISTORY_HEIGHT_PX)
            self.stack.setCurrentIndex(1)

    def _show_phase(self, current: str) -> None:
        texts = []
        reached = list(PHASES).index(current)
        for index, title in enumerate(PHASES.values()):
            if index < reached:
                texts.append(f'<span style="color:{widgets.STATUS_OK}">✓ {title}</span>')
            elif index == reached:
                texts.append(f"<b>▸ {title}…</b>")
            else:
                texts.append(f'<span style="color:{widgets.STATUS_IDLE}">○ {title}</span>')
        self.phases.setText("&nbsp;&nbsp;&nbsp;&nbsp;".join(texts))


class OptimizerSection(QWidget):
    """The card with the state of the prediction and the actions. ``chart`` and ``loops`` are placed by the panel."""

    def __init__(
        self,
        dot_dp: str,
        apply_selection: Callable[[], None],
        measure: Callable[[], None],
        stop: Callable[[], None],
        toggle_autotuning: Callable[[], None],
        change_settings: Callable[[], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._dot_dp = dot_dp
        self.selection: Optional[Selection] = None
        self.measurements: List[SelectionMeasurement] = []
        self.verdict = OPEN

        self.predict_label = QLabel()
        self.measure_label = QLabel()
        self.predict_label.setWordWrap(True)
        self.measure_label.setWordWrap(True)
        self.all_inputs_check = QCheckBox()
        self.all_inputs_check.setToolTip(
            "A selection which is good for large inputs can be slower for small ones. Every input takes further runs."
        )
        self.banner = widgets.WarningBanner()
        self.apply_button = widgets.create_button("Apply Selection", apply_selection)
        self.measure_button = widgets.RunStopButton(MEASURE, measure, stop)
        self.measure_button.setToolTip(MEASURE_TIP)
        self.continue_button = widgets.create_button(CONTINUE, toggle_autotuning)
        self.run_label = widgets.caption_label("")
        self.run_label.setWordWrap(False)
        self.settings_button = widgets.create_button("Change…", change_settings)

        steps = widgets.FormSection("Predicted Selection")
        # a grid: the rows of a form are too low for wrapped labels
        rows = QGridLayout()
        rows.setColumnStretch(1, 1)
        rows.setHorizontalSpacing(12)
        top_right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop
        rows.addWidget(QLabel("Prediction:"), 0, 0, top_right)
        rows.addWidget(self.predict_label, 0, 1)
        rows.addWidget(QLabel("Measurement:"), 1, 0, top_right)
        rows.addWidget(self.measure_label, 1, 1)
        # how it is measured; while a search is set up, its settings say that
        self.measurement_settings = QWidget()
        run_row = widgets.hbox(self.run_label, self.settings_button, None, spacing=10)
        self.measurement_settings.setLayout(widgets.vbox(run_row, self.all_inputs_check))
        rows.addWidget(self.measurement_settings, 2, 1)
        actions = widgets.hbox(self.apply_button, self.measure_button, self.continue_button, None)
        steps_layout = cast(QVBoxLayout, steps.layout())
        steps_layout.addLayout(rows)
        steps_layout.addLayout(actions)

        self.chart = QStackedWidget()
        self.chart.addWidget(widgets.empty_state_label(NO_CHART))
        # each chart in a frame of its own and scrolled on its own
        self.loops_chart = _ChartCard(LEGEND)
        self.measurements_chart = _ChartCard(MEASUREMENTS_LEGEND)
        chart_page = QWidget()
        page_layout = widgets.hbox(self.loops_chart, self.measurements_chart, margins=4, spacing=10)
        page_layout.setStretch(0, 3)
        page_layout.setStretch(1, 2)
        chart_page.setLayout(page_layout)
        self.chart.addWidget(chart_page)
        self.waiting_page = _WaitingPage()
        self.chart.addWidget(self.waiting_page)
        self._is_waiting = False

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.loops = QWidget()
        self.loops.setLayout(widgets.vbox(_caption(COVERAGE), self.table))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(widgets.CARD_SPACING)
        layout.addWidget(steps)
        layout.addWidget(self.banner)
        # the chart below gives way, not the buttons
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.set_autotuning_shown(False)
        self.banner.hide()

    def set_autotuning_shown(self, shown: bool) -> None:
        self.continue_button.setText(HIDE if shown else CONTINUE)
        self.measurement_settings.setVisible(not shown)

    def other_configurations(self, configuration: Optional[str]) -> List[str]:
        """The other configurations to be measured: those with hotspot data, if the user wants it."""
        if self.all_inputs_check.isHidden() or not self.all_inputs_check.isChecked():
            return []
        return self._get_others(configuration)

    def _get_others(self, configuration: Optional[str]) -> List[str]:
        return [c for c in service.configurations_with_hotspots(self._dot_dp) if c != configuration]

    def show_step(self, step: int, text: str) -> None:
        """What a running step does. The results of an earlier run are not valid any more."""
        self.banner.hide()
        self.apply_button.setEnabled(False)
        self.measure_button.setEnabled(False)
        label = self.predict_label if step == 1 else self.measure_label
        label.setText(text)
        widgets.set_label_color(label, widgets.STATUS_BUSY)

    def start_waiting(self) -> None:
        """The optimizer runs: its progress is shown instead of the results until :meth:`end_waiting`."""
        self.show_step(1, "The optimizer rates the loops…")
        self._is_waiting = True
        self.waiting_page.start()
        self.chart.setCurrentWidget(self.waiting_page)

    def end_waiting(self) -> None:
        """Call :meth:`refresh` afterwards."""
        self._is_waiting = False

    def refresh(self, configuration: Optional[str], error: str = "", error_title: str = "Prediction failed") -> None:
        """Show what is on the disk; ``error``: why the last step ended early."""
        others = self._get_others(configuration)
        self.all_inputs_check.setVisible(bool(others))
        self.all_inputs_check.setText("Also measure the other inputs with hotspot data: " + ", ".join(others))
        self.selection = service.read_selection(self._dot_dp)
        measurements = service.read_measurements(self._dot_dp).values() if self.selection else []
        self.measurements = sorted(measurements, key=lambda m: m.configuration != configuration)
        outdated = service.is_outdated(self._dot_dp)
        self._show_prediction(outdated)
        self._show_measurements(outdated)
        self._fill_table()
        problem = error or self._get_problem(configuration)
        self.verdict = BAD if problem else GOOD if self.measurements and not outdated else OPEN
        self.banner.setVisible(bool(problem))
        if problem:
            self.banner.set_message(error_title if error else "No good selection found", problem)
        selected = self.selection is not None and bool(self.selection.suggestions) and not outdated
        self.apply_button.setEnabled(selected and all(m.status == service.VALID for m in self.measurements))
        self.measure_button.setEnabled(selected)
        # what to do next is the primary action
        self._set_primary(self.apply_button, self.verdict == GOOD)
        self._set_primary(self.measure_button, selected and self.verdict == OPEN)
        self._set_primary(self.continue_button, self.verdict == BAD and not error)
        self._draw_chart()

    def _draw_chart(self) -> None:
        if self._is_waiting:
            return
        if self.selection is None or not self.selection.loops:
            self.chart.setCurrentIndex(0)
            return
        rows = selection_chart.count_rows(self.selection, self.measurements)
        height = selection_chart.needed_height(self.selection, self.measurements)
        selection_chart.render_loops(self.loops_chart.figure, self.selection, rows)
        self.loops_chart.redraw(_LOOPS_WIDTH_PX, height)
        self.measurements_chart.setVisible(bool(self.measurements))
        if self.measurements:
            selection_chart.render_measurements(self.measurements_chart.figure, self.measurements, rows)
            self.measurements_chart.redraw(_MEASUREMENTS_WIDTH_PX, height)
        self.chart.setCurrentIndex(1)

    def _show_prediction(self, outdated: bool) -> None:
        if self.selection is None:
            text, color = NOT_PREDICTED, widgets.STATUS_IDLE
        elif outdated:
            text, color = OUTDATED, widgets.STATUS_STOP
        else:
            selected = sum(loop.selected for loop in self.selection.loops)
            saving = sum(loop.saved_share for loop in self.selection.loops if loop.selected)
            text, color = f"{selected} of {len(self.selection.loops)} rated loops selected", widgets.STATUS_OK
            if selected:
                text += f", saving {saving:.0%} compared to sequential execution"
            if self.selection.without_patch:
                text += "; without a patch: " + ", ".join(self.selection.without_patch)
        self.predict_label.setText(text)
        widgets.set_label_color(self.predict_label, color)

    def _show_measurements(self, outdated: bool) -> None:
        if not self.measurements:
            text, color = NOT_MEASURED, widgets.STATUS_IDLE
        else:
            text = "\n".join(m.configuration + ": " + m.describe() for m in self.measurements)
            color = widgets.STATUS_OK if service.is_good(self.measurements) else widgets.STATUS_FAIL
            if outdated:
                color = widgets.STATUS_IDLE
        self.measure_label.setText(text)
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

    def _fill_table(self) -> None:
        loops = self.selection.loops if self.selection is not None else ()
        self.table.setRowCount(len(loops))
        for row, loop in enumerate(loops):
            texts: Sequence[str] = (loop.suggestion, loop.loop, f"{loop.saved_share:.1%}", loop.reason)
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if column == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if loop.selected:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.table.setItem(row, column, item)

    @staticmethod
    def _set_primary(button: QPushButton, primary: bool) -> None:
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
