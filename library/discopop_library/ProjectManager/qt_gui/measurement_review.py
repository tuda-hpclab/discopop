# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Measuring this computer: the user sees the formulas and the measured values, and accepts or declines them."""

import traceback
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QButtonGroup, QDialog, QLabel, QRadioButton, QSlider, QVBoxLayout, QWidget

from discopop_library.ProjectManager.plots import overhead_chart
from discopop_library.ProjectManager.plots.cost_chart import format_time
from discopop_library.ProjectManager.qt_gui import chart_embedding, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.services import computer_measurement as service
from discopop_library.ProjectManager.services.computer_measurement import ComputerMeasurement, Decision
from discopop_library.ProjectManager.services.jobs import WorkContext, WorkEvent, WorkFinished, WorkOutput, WorkRunner
from discopop_library.discopop_optimizer.classes.system import system_store

MEASURE = "Measure This Computer"
MEASURING = "Measuring…"
MEASURE_TIP = (
    "Measures how parallel loops scale on this computer, and shows the result before it is used. Takes about 10 "
    "seconds. Other programs should not run meanwhile."
)
ACCEPT = "Accept"
DECLINE = "Decline, Use Simple Values"
KEEP_FORMULAS = "Keep Previous Formulas"
KEEP_ENTERED = "Keep Entered Values"
_EXPLANATION = (
    "The prediction estimates the time of a parallel loop as <i>sequential time / threads + overhead</i>. The surfaces "
    "show the formulas for the overhead, the points what was measured on this computer. They should be close to each "
    "other; if many points are far away, other programs may have disturbed the measurement. Drag a plot to rotate it, "
    "with the right button to zoom."
)
_TITLES = {"do_all": "Do-all", "reduction": "Reduction"}
_BAD_DEVIATION = 0.2


# for the console
ACCEPTED = "The measured formulas were accepted."
DECLINED = "The measured formulas were declined, the simple values are used."
KEPT = "The previous values were kept."


class FormulasView(QWidget):
    """The formulas as surfaces, together with the measured points."""

    def __init__(self, loop_models: Dict[str, Any]) -> None:
        """``loop_models``: as in "parallel_loop_models" of a system, with at least one formula."""
        super().__init__()
        explanation = QLabel(_EXPLANATION)
        explanation.setWordWrap(True)
        self._models = service.read_models(loop_models)
        self._points = service.read_points(loop_models)
        self.deviation_label = QLabel()
        self.deviation_label.setWordWrap(True)
        self._show_deviations()

        self.canvas_widget, self.figure, self.canvas, _toolbar = chart_embedding.create_canvas(toolbar=False)
        measured = {point.workload for points in self._points.values() for point in points}
        self.workloads = sorted(measured or overhead_chart.WORKLOADS)
        self.workload_slider = QSlider(Qt.Orientation.Horizontal)
        self.workload_slider.setRange(0, len(self.workloads) - 1)
        self.workload_slider.setPageStep(1)
        self.workload_slider.setValue(len(self.workloads) // 2)
        self.workload_slider.valueChanged.connect(lambda _index: self._draw())
        self.workload_label = QLabel()
        self.workload_label.setMinimumWidth(80)
        self.quantity_radios = {name: QRadioButton(name) for name in (overhead_chart.OVERHEAD, overhead_chart.SPEEDUP)}
        self._group = QButtonGroup(self)
        for radio in self.quantity_radios.values():
            self._group.addButton(radio)
        self.quantity_radios[overhead_chart.OVERHEAD].setChecked(True)
        self._group.buttonClicked.connect(lambda _button: self._draw())
        controls = widgets.hbox(
            QLabel("Show:"),
            *self.quantity_radios.values(),
            QLabel("Time per iteration:"),
            self.workload_slider,
            self.workload_label,
            spacing=12,
        )
        controls.setStretch(4, 1)
        layout = widgets.vbox(explanation, self.deviation_label, self.canvas_widget, controls, spacing=8)
        layout.setStretch(2, 1)
        self.setLayout(layout)
        self._draw()

    def _show_deviations(self) -> None:
        if not any(self._points.values()):
            self.deviation_label.setText(
                "The measured values were not stored. Measure this computer again to see them."
            )
            return
        deviations = {kind: service.get_deviation(m, self._points[kind]) for kind, m in self._models.items()}
        text = f"<b>Typical deviation from the measured times</b> (loops of at least {service.RELEVANT_TIME} µs): "
        text += ", ".join(f"{_TITLES[kind]} {deviation:.0%}" for kind, deviation in deviations.items())
        if max(deviations.values()) > _BAD_DEVIATION:
            text += ". This is much, consider measuring again."
            widgets.set_label_color(self.deviation_label, widgets.STATUS_FAIL)
        self.deviation_label.setText(text)

    def _draw(self) -> None:
        workload = self.workloads[self.workload_slider.value()]
        time = workload * next(iter(self._models.values())).time_per_workload
        self.workload_label.setText(format_time(time) if time >= 1 else f"{time * 1000:.3g} ns")
        quantity = next(name for name, radio in self.quantity_radios.items() if radio.isChecked())
        loops = [(_TITLES[kind], model, self._points[kind]) for kind, model in self._models.items()]
        overhead_chart.render_models(self.figure, loops, workload, quantity)
        chart_embedding.redraw(self.canvas)


class FormulasWindow(QDialog):
    """Shows the accepted formulas again. Non-modal, deleted when closed."""

    def __init__(self, loop_models: Dict[str, Any], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Formulas of This Computer")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowFlag(Qt.WindowType.Window)
        self.resize(1100, 760)
        self.setMinimumSize(760, 540)
        self.view = FormulasView(loop_models)
        self.close_button = widgets.create_button("Close", self._close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.view, 1)
        layout.addLayout(widgets.hbox(None, self.close_button))

    def _close(self) -> None:
        self.close()


class MeasurementReview(QDialog):
    """``decision`` is None if the window was closed without one."""

    def __init__(
        self, measurement: ComputerMeasurement, system: Optional[system_store.System], parent: QWidget
    ) -> None:
        """``system``: the one used so far."""
        super().__init__(parent)
        self.setWindowTitle(MEASURE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1100, 780)
        self.setMinimumSize(760, 560)
        self.decision: Optional[Decision] = None
        self.summary = "The measured formulas were neither accepted nor declined, nothing has changed."
        threads = measurement.threads
        is_entered = system is not None and system_store.is_entered(system, threads)
        has_formulas = system is not None and bool(system.get(system_store.LOOP_MODELS, {}).get(system_store.MODELS))

        self.view = FormulasView(measurement.loop_models or {})
        delays = measurement.values[system_store.DELAYS]
        text = (
            f"The simple values were measured for {threads} threads only: speedup "
            f"{measurement.values[system_store.SPEEDUP]:g}, start-up {delays['doall']:g} µs (do-all) and "
            f"{delays['reduction']:g} µs (reduction). They do not tell how loops scale with other numbers of threads."
        )
        if is_entered:
            text = f"{ACCEPT} replaces the values for {threads} threads which were entered by hand."
        self.values_label = widgets.caption_label(text)
        self.values_label.setWordWrap(True)

        self.accept_button = widgets.primary_button(ACCEPT, lambda: self._decide(service.accept(measurement), ACCEPTED))
        self.keep_button = widgets.create_button(
            KEEP_ENTERED if is_entered else KEEP_FORMULAS, lambda: self._decide(service.keep(), KEPT)
        )
        self.keep_button.setVisible(is_entered or has_formulas)
        self.decline_button = widgets.create_button(
            DECLINE, lambda: self._decide(service.decline(measurement), DECLINED)
        )
        self.decline_button.setVisible(not is_entered)
        self.accept_button.setDefault(True)

        layout = QVBoxLayout(self)
        layout.setSpacing(widgets.CARD_SPACING)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.values_label)
        layout.addLayout(widgets.hbox(None, self.decline_button, self.keep_button, self.accept_button))

    def _decide(self, decision: Decision, summary: str) -> None:
        self.summary = summary
        self.decision = decision
        self.accept()


def measure_and_review(
    parent: QWidget,
    threads: int,
    system: Optional[system_store.System],
    log: Callable[[str], object],
    on_end: Callable[[Optional[ComputerMeasurement], Optional[Decision], str], None],
) -> WorkRunner:
    """Measures in the background and lets the user decide. ``on_end`` gets the measurement, the decision and the error:
    without formulas, there is nothing to decide, and the measurement says why. All are empty if the measurement was
    cancelled; the decision is None if the window was closed. ``log`` gets the text for the console."""

    def measure(context: WorkContext) -> ComputerMeasurement:
        try:
            return service.measure(threads, lambda line: context.output(line + "\n"))
        except Exception:
            context.output(traceback.format_exc())
            raise

    def end(measurement: Optional[ComputerMeasurement], decision: Optional[Decision], error: str, text: str) -> None:
        log(text + "\n")
        on_end(measurement, decision, error)

    def show(event: WorkEvent) -> None:
        if isinstance(event, WorkOutput):
            log(event.text)
        if not isinstance(event, WorkFinished):
            return
        if runner.cancel_requested:
            end(None, None, "", "The measurement of this computer was stopped.")
        elif event.error is not None:
            end(None, None, event.error, f"This computer could not be measured: {event.error}")
        elif event.result.loop_models is None:
            end(event.result, None, "", f"No formulas for the overhead of parallel loops: {event.result.problem}")
        else:
            review = MeasurementReview(event.result, system, parent)
            review.finished.connect(lambda _code: end(event.result, review.decision, "", review.summary))
            review.open()

    runner = start_work(parent, measure, show)
    return runner
