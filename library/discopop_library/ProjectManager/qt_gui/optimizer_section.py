# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The first steps of the Autotuning stage: the predicted selection, its measurement and what to do with it.

Shows what ``services/optimizer_selection.py`` reads from the disk; the panel runs the jobs.
"""

from typing import Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.services import optimizer_selection as service
from discopop_library.ProjectManager.services.optimizer_selection import Selection, SelectionMeasurement

COLUMNS = ("ID", "Loop", "Predicted saving", "Result")
CONTINUE = "Continue with Autotuning"
HIDE = "Hide Autotuning"
NOT_PREDICTED = "Not run yet. The optimizer predicts the most beneficial loops from the hotspot data."
NOT_MEASURED = "Not run yet. The selection is compared with the sequential program."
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


class OptimizerSection(QWidget):
    """The two steps, the actions and the table of the rated loops.

    ``apply_selection`` / ``toggle_autotuning``: the actions of the user, handled by the panel.
    """

    def __init__(
        self,
        dot_dp: str,
        apply_selection: Callable[[], None],
        toggle_autotuning: Callable[[], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._dot_dp = dot_dp
        self.selection: Optional[Selection] = None
        self.measurements: List[SelectionMeasurement] = []
        self.verdict = OPEN

        self.predict_label = QLabel()
        self.measure_label = QLabel()
        for label in (self.predict_label, self.measure_label):
            label.setWordWrap(True)
            # a form gives only expanding fields the full width; a wrapped label asks for a narrow one
            policy = label.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
            label.setSizePolicy(policy)
        self.all_inputs_check = QCheckBox()
        self.all_inputs_check.setToolTip(
            "A selection which is good for large inputs can be slower for small ones. Every input takes further runs."
        )
        self.banner = widgets.WarningBanner()
        self.apply_button = widgets.create_button("Apply Selection", apply_selection)
        self.continue_button = widgets.create_button(CONTINUE, toggle_autotuning)

        steps = widgets.FormSection("Best Selection")
        steps.add_row("1. Predict:", self.predict_label, stretch_field=True)
        steps.add_row("2. Measure:", self.measure_label, stretch_field=True)
        self.settings_label = widgets.caption_label("")
        steps.add_widget(self.settings_label)
        steps.add_widget(self.all_inputs_check)
        self.steps = steps

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.addWidget(widgets.caption_label(COVERAGE))
        content_layout.addWidget(self.table)
        self.loops = widgets.CollapsibleSection("Rated loops", content)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(widgets.CARD_SPACING)
        # hidden while the autotuning is shown, whose charts and settings need the room
        self.details = QWidget()
        self.details.setLayout(widgets.vbox(steps, self.banner, self.loops, spacing=widgets.CARD_SPACING))
        layout.addWidget(self.details)
        layout.addLayout(widgets.hbox(self.apply_button, self.continue_button, None))
        self.set_autotuning_shown(False)
        self.banner.hide()

    def set_autotuning_shown(self, shown: bool) -> None:
        self.continue_button.setText(HIDE if shown else CONTINUE)
        self.details.setVisible(not shown)

    def set_run_settings(self, place: str, threads: str, repetitions: int) -> None:
        """The settings of the autotuning used by the measurement: they are hidden, but decide where programs run."""
        count = "CPU count / 2" if threads == widgets.THREAD_AUTO else threads
        runs = max(repetitions, service.MIN_REPETITIONS)
        self.settings_label.setText(
            f"Measured {place}, threads: {count}, {runs} runs per program. "
            "To change this, continue with the autotuning."
        )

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
        label = self.predict_label if step == 1 else self.measure_label
        label.setText(text)
        widgets.set_label_color(label, widgets.STATUS_BUSY)

    def refresh(self, configuration: Optional[str], error: str = "") -> None:
        """Show what is on the disk; ``error``: why the last run ended early."""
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
            self.banner.set_message("No good selection found", problem)
        self.apply_button.setEnabled(self._can_be_applied() and not outdated)
        # what to do next is the primary action
        self._set_primary(self.apply_button, self.verdict == GOOD)
        self._set_primary(self.continue_button, self.verdict == BAD)

    def _show_prediction(self, outdated: bool) -> None:
        if self.selection is None:
            text, color = NOT_PREDICTED, widgets.STATUS_IDLE
        elif outdated:
            text, color = OUTDATED, widgets.STATUS_STOP
        else:
            selected = sum(loop.selected for loop in self.selection.loops)
            text, color = f"{selected} of {len(self.selection.loops)} rated loops selected", widgets.STATUS_OK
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

    def _can_be_applied(self) -> bool:
        return (
            self.selection is not None
            and bool(self.selection.suggestions)
            and all(m.status == service.VALID for m in self.measurements)
        )

    def _fill_table(self) -> None:
        loops = self.selection.loops if self.selection is not None else ()
        self.loops.setVisible(bool(loops))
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
    def _set_primary(button: QWidget, primary: bool) -> None:
        button.setObjectName(widgets.VARIANT_PRIMARY if primary else widgets.VARIANT_DEFAULT)
        button.style().unpolish(button)
        button.style().polish(button)

    def chip(self) -> Optional[Tuple[str, str]]:
        """Level and text for the header of the panel; None: nothing was measured."""
        if self.verdict == BAD:
            return widgets.CHIP_WARN, "No good selection found"
        if self.verdict == GOOD:
            speedups = [f"{m.speedup:.2f}x" for m in self.measurements]
            return widgets.CHIP_OK, "Selection measured: " + ", ".join(speedups)
        return None
