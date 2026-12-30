# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The comparison of the prediction with measurements: the page with the results, and the choice of what to measure."""

from typing import Callable, Dict, List, Mapping, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QLineEdit, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from discopop_library.ProjectManager.plots import evaluation_chart
from discopop_library.ProjectManager.qt_gui import chart_embedding, widgets
from discopop_library.ProjectManager.services import prediction_evaluation as service
from discopop_library.ProjectManager.services.prediction_evaluation import Evaluation, Predictions

EVALUATE = "Evaluate Prediction…"
EVALUATE_TIP = (
    "Compares the predicted with the measured speedup of the selection, for several configurations and threads"
)
NOTHING_TO_SHOW = (
    "Measure the speedup, or evaluate the prediction for several configurations, to compare the predicted speedups "
    "with the measured ones."
)
LEGEND = f'<span style="color:{evaluation_chart.PREDICTED_COLOR}">- -</span> predicted&nbsp;&nbsp; ' + (
    f'<span style="color:{evaluation_chart.MEASURED_COLOR}">●</span> measured'
)
NO_OWN_PREDICTION = (
    "* There is no hotspot data of this configuration: compared with the prediction for all measured inputs together. "
    "Measure the configuration in the Hotspots stage and predict again to get a prediction of its own."
)
NO_PREDICTION = "There are no predicted speedups: the prediction was made by an older version. Predict again."
NO_SCALING = (
    "The speedup is only predicted for {threads} threads. Other numbers of threads need the formulas for the overhead "
    "on this computer: open Set Up System… in the settings of the prediction, measure this computer and predict again."
)


class EvaluationView(QStackedWidget):
    def __init__(self) -> None:
        super().__init__()
        self.addWidget(widgets.empty_state_label(NOTHING_TO_SHOW))
        canvas_widget, self.figure, self.canvas, _toolbar = chart_embedding.create_canvas(toolbar=False)
        self.area = chart_embedding.ScrollableChart(canvas_widget, self.canvas)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        self.note_label = widgets.caption_label("")
        page = QWidget()
        layout = widgets.vbox(self.summary_label, widgets.caption_label(LEGEND), self.area, self.note_label, margins=4)
        layout.setStretchFactor(self.area, 1)
        page.setLayout(layout)
        self.addWidget(page)

    def show_evaluations(self, evaluations: Sequence[Evaluation], predictions: Predictions) -> None:
        self.setCurrentIndex(int(bool(evaluations)))
        if not evaluations:
            return
        summary = service.summarize(evaluations)
        self.summary_label.setText(summary)
        self.summary_label.setVisible(bool(summary))
        notes = [
            f"{e.configuration}: measured on {e.machine}, predicted for this computer, not comparable."
            for e in evaluations
            if e.machine
        ]
        notes += [text for text in map(evaluation_chart.describe_failures, evaluations) if text]
        if any(not e.is_own_prediction and e.predicted for e in evaluations):
            notes.append(NO_OWN_PREDICTION)
        if predictions.threads is None:
            notes.append(NO_PREDICTION)
        elif not predictions.is_scaling_known:
            notes.append(NO_SCALING.format(threads=predictions.threads))
        elif any(point.threads > max(predictions.overall) for e in evaluations for point in e.points):
            notes.append(f"Predicted for up to {max(predictions.overall)} threads, as many as the formulas cover.")
        self.note_label.setText("\n".join(notes))
        self.note_label.setVisible(bool(notes))
        evaluation_chart.render_evaluations(self.figure, evaluations)
        self.area.set_needed_size(*evaluation_chart.get_needed_size(evaluations))
        chart_embedding.redraw(self.canvas)


class ConfigurationDialog(QDialog):
    """The choice of the configurations and the numbers of threads to be measured. Open it with ``open()``."""

    def __init__(
        self,
        configurations: Mapping[str, bool],
        current: str,
        threads: Sequence[int],
        predicted_threads: int,
        start: Callable[[List[str], List[int]], None],
        parent: QWidget,
    ) -> None:
        """``configurations``: name -> whether it has a prediction of its own. ``threads``: the choices, with the one
        of the prediction, which is always measured."""
        super().__init__(parent)
        self.setWindowTitle("Evaluate Prediction")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._start = start
        text = QLabel(
            "Runs the sequential program, and the program with the selected suggestions with every checked number of "
            "threads, at least three times each. Compares the measured with the predicted speedups. Large inputs can "
            "take long.\n\n"
            "Without hotspot data, there is "
            "no prediction for the input: it is compared with the one for all measured inputs together."
        )
        text.setWordWrap(True)
        self.checks: Dict[str, QCheckBox] = {}
        rows = widgets.vbox(margins=8, spacing=8)
        preselected = [name for name, has_prediction in configurations.items() if has_prediction] or [current]
        for name, has_prediction in configurations.items():
            check = QCheckBox(name)
            check.setChecked(name in preselected)
            check.toggled.connect(lambda _checked: self._update())
            self.checks[name] = check
            hint = "" if has_prediction else "no hotspot data"
            row = widgets.hbox(check, widgets.caption_label(hint), spacing=12)
            row.setStretch(1, 1)
            rows.addLayout(row)
        self.thread_checks: Dict[int, QCheckBox] = {}
        for count in threads:
            check = QCheckBox(str(count))
            # a single thread takes the longest and tells the least
            check.setChecked(count > 1)
            if count == predicted_threads:
                check.setEnabled(False)
                check.setToolTip("The selection was predicted for this number of threads")
            self.thread_checks[count] = check
        self.more_threads = QLineEdit()
        self.more_threads.setPlaceholderText("e.g. 6, 12")
        self.more_threads.setToolTip("Further numbers of threads, separated by commas")
        self.more_threads.textChanged.connect(lambda _text: self._update())
        self.start_button = widgets.primary_button("Start", self._accept)
        self.start_button.setDefault(True)
        rows.addStretch(1)
        content = QWidget()
        content.setLayout(rows)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(content)
        layout = QVBoxLayout(self)
        layout.setSpacing(widgets.CARD_SPACING)
        layout.addWidget(text)
        layout.addWidget(area, 1)
        if threads:
            layout.addLayout(widgets.hbox(QLabel("Threads:"), *self.thread_checks.values(), None, spacing=12))
            layout.addLayout(widgets.hbox(QLabel("More threads:"), self.more_threads, spacing=12))
        layout.addLayout(widgets.hbox(None, widgets.create_button("Cancel", self._cancel), self.start_button))
        self.resize(560, 420)
        self._update()

    def _get_selected(self) -> List[str]:
        return [name for name, check in self.checks.items() if check.isChecked()]

    def _update(self) -> None:
        is_valid = service.parse_threads(self.more_threads.text()) is not None
        self.start_button.setEnabled(bool(self._get_selected()) and is_valid)
        self.start_button.setToolTip("" if is_valid else "The numbers of threads have to be positive whole numbers")

    def _accept(self) -> None:
        selected = self._get_selected()
        self.accept()
        threads = {count for count, check in self.thread_checks.items() if check.isChecked()}
        self._start(selected, sorted(threads.union(service.parse_threads(self.more_threads.text()) or ())))

    def _cancel(self) -> None:
        self.reject()
