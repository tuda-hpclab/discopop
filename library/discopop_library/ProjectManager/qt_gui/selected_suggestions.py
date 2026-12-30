# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The suggestions the prediction and the search of the Autotuning stage selected, next to each other."""

from typing import Callable, Dict, List, Optional, Sequence, Tuple, cast

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QRadioButton, QScrollArea, QSplitter, QWidget

from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.qt_gui.suggestion_details import SuggestionDetails
from discopop_library.ProjectManager.qt_gui.suggestion_table import COLUMNS, ExtraCell, SuggestionTable
from discopop_library.ProjectManager.services import autotuner_results
from discopop_library.ProjectManager.services.optimizer_selection import (
    VALID,
    RatedLoop,
    Selection,
    SelectionMeasurement,
)
from discopop_library.ProjectManager.services.suggestions import SuggestionInfo, load_suggestions

RESULT_COLUMNS = ("Prediction", "Autotuning", "Predicted saving")
_RESULT_WIDTHS = (220, 90, 120)
_MIN_HEIGHT_PX = 480
NO_RESULT = "Predict a selection to see the selected suggestions."
NOTHING_SELECTED = "No suggestion was selected."
SELECT_HINT = "Select a suggestion to see its patch."
OUTDATED = "Out of date: predict again."
SEARCH_OUTDATED = "Out of date: the suggestions changed since."
COVERAGE = (
    "Rated are do-all and reduction loops of hot functions with hotspot measurements. Tasks, agent-approved "
    "suggestions and all other loops are only tried by the autotuning."
)
_SELECTED = "✓"
_MISSING = "–"


def _count(number: int) -> str:
    return f"{number} suggestion" + ("" if number == 1 else "s")


def _to_info(loop: RatedLoop) -> SuggestionInfo:
    """A rated loop without a patch, from its name, e.g. "lulesh.cc:1004 do_all"."""
    location, _, pattern_type = loop.loop.partition(" ")
    file_name, _, line = location.rpartition(":")
    return SuggestionInfo(
        loop.suggestion, pattern_type, file_name=file_name, start_line=int(line) if line.isdecimal() else 0
    )


class SelectedSuggestions(QWidget):
    def __init__(
        self, dot_dp: str, apply_prediction: Callable[[], None], apply_search: Callable[[Sequence[str]], object]
    ) -> None:
        super().__init__()
        self._dot_dp = dot_dp
        self._apply = apply_search
        self._configuration = ""
        self._loops: Dict[str, RatedLoop] = {}
        # what the search selected for the configuration, as far as it still exists
        self.search_ids: List[str] = []

        self.prediction_label = QLabel()
        self.search_title = QLabel("Autotuning:")
        self.search_label = QLabel()
        self.apply_button = widgets.create_button("Apply", apply_prediction)
        self.apply_button.setToolTip("Open Apply Suggestions with the predicted selection")
        self.apply_search_button = widgets.create_button("Apply", self._apply_search)
        self.apply_search_button.setToolTip("Open Apply Suggestions with the combination the autotuning found")
        results = QGridLayout()
        results.setHorizontalSpacing(12)
        results.setColumnStretch(3, 1)
        for row, line in enumerate(
            (
                (QLabel("Prediction:"), self.prediction_label, self.apply_button),
                (self.search_title, self.search_label, self.apply_search_button),
            )
        ):
            for column, widget in enumerate(line):
                results.addWidget(widget, row, column)

        self.selected_radio = QRadioButton("Selected")
        self.all_radio = QRadioButton("All rated loops")
        self.selected_radio.setChecked(True)
        self.choice = QWidget()
        self.choice.setLayout(widgets.hbox(QLabel("Show:"), self.selected_radio, self.all_radio, margins=0))
        self.all_radio.setToolTip(COVERAGE)

        self.table = SuggestionTable(empty_text=NO_RESULT, extra_columns=RESULT_COLUMNS)
        cast(QHBoxLayout, self.table.filter_bar.layout()).insertWidget(0, self.choice)
        for name in ("Function", "Pragma"):  # the details show them
            self.table.view.setColumnHidden(COLUMNS.index(name), True)
        for index, width in enumerate(_RESULT_WIDTHS):
            self.table.view.horizontalHeader().resizeSection(len(COLUMNS) + index, width)
        self.table.view.sortByColumn(len(COLUMNS) + len(RESULT_COLUMNS) - 1, Qt.SortOrder.DescendingOrder)
        self.details = SuggestionDetails(dot_dp, SELECT_HINT)
        body = QSplitter(Qt.Orientation.Vertical)
        body.addWidget(self.table)
        body.addWidget(self.details)
        body.setStretchFactor(0, 3)
        body.setStretchFactor(1, 2)
        body.setChildrenCollapsible(False)
        content = QWidget()
        content.setMinimumHeight(_MIN_HEIGHT_PX)
        layout = widgets.vbox(results, body, margins=8)
        layout.setStretchFactor(body, 1)
        content.setLayout(layout)
        # small windows scroll
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(content)
        for widget in (area.viewport(), content):  # the background of the tab
            widget.setAutoFillBackground(False)
        self.setLayout(widgets.vbox(area, margins=0))

        self.table.current_changed.connect(self._show_details)
        self.all_radio.toggled.connect(lambda _checked: self._fill_table())

    def refresh(
        self,
        selection: Optional[Selection],
        measurements: Sequence[SelectionMeasurement],
        outdated: bool,
        configuration: Optional[str],
    ) -> None:
        self._configuration = configuration or ""
        self._loops = {loop.suggestion: loop for loop in selection.loops} if selection is not None else {}
        self.choice.setVisible(selection is not None)
        if selection is None:
            text = "not run yet"
        elif outdated:
            text = OUTDATED
        else:
            speedups = [
                m.configuration + " " + (f"{m.speedup:.2f}x" if m.status == VALID else m.describe())
                for m in measurements
            ]
            count = _count(sum(loop.selected for loop in selection.loops))
            text = " · ".join([count, *(speedups or ["not measured"])])
        self.prediction_label.setText(text)
        self._refresh_search()
        self._fill_table()

    def _refresh_search(self) -> None:
        speedup = autotuner_results.read_autotuner_speedup(self._dot_dp, self._configuration)
        stored = autotuner_results.read_autotuner_applied_suggestions(self._dot_dp, self._configuration)
        outdated = autotuner_results.are_autotuner_results_outdated(self._dot_dp)
        existing = {info.id for info in load_suggestions(self._dot_dp)}
        # after a new pattern detection, an id can belong to another loop
        self.search_ids = [] if outdated else [suggestion for suggestion in stored if suggestion in existing]
        if outdated:
            text = SEARCH_OUTDATED
        else:
            text = _count(len(self.search_ids))
            if speedup is not None:
                text += f" · {self._configuration} {speedup:.2f}x"
            machine = autotuner_results.read_autotuner_machine(self._dot_dp, self._configuration)
            if machine:
                text += " on " + machine
        self.search_label.setText(text)
        self.apply_search_button.setEnabled(bool(self.search_ids))
        for widget in (self.search_title, self.search_label, self.apply_search_button):
            widget.setVisible(speedup is not None or bool(stored))

    def _fill_table(self) -> None:
        shown = {loop.suggestion for loop in self._loops.values() if loop.selected or self.all_radio.isChecked()}
        shown.update(self.search_ids)
        infos = {info.id: info for info in load_suggestions(self._dot_dp)}
        self.table.set_empty_text(NOTHING_SELECTED if self._loops else NO_RESULT)
        self.table.set_suggestions(
            [infos[suggestion] if suggestion in infos else _to_info(self._loops[suggestion]) for suggestion in shown],
            extra={suggestion: self._get_cells(suggestion) for suggestion in shown},
        )
        # it holds the choice, which is needed as well if nothing was selected
        self.table.filter_bar.setVisible(bool(self._loops or shown))

    def _get_cells(self, suggestion: str) -> Tuple[ExtraCell, ...]:
        loop = self._loops.get(suggestion)
        searched = suggestion in self.search_ids
        prediction: ExtraCell
        if loop is None:
            prediction = ("not rated" if self._loops else _MISSING, (2,))
        else:
            prediction = (_SELECTED if loop.selected else loop.reason, (0 if loop.selected else 1, loop.reason))
        return (
            prediction,
            (_SELECTED if searched else _MISSING, (not searched,)),
            (f"{loop.saved_share:.1%}", (1, loop.saved_share)) if loop is not None else (_MISSING, (0,)),
        )

    def _apply_search(self) -> None:
        self._apply(self.search_ids)

    def _show_details(self, info: Optional[SuggestionInfo]) -> None:
        fields = []
        if info is not None:
            loop = self._loops.get(info.id)
            if loop is not None:
                fields.append(("Prediction", f"{loop.reason}, saves {loop.saved_share:.1%}"))
            if info.id in self.search_ids:
                fields.append(("Autotuning", "selected for " + self._configuration))
        self.details.show_suggestion(info, fields)
