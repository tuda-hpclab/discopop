# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The fields and the patch of one suggestion, below a table of suggestions."""

from typing import Optional, Sequence, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QLabel,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.qt_gui.suggestion_browser import read_suggestion_patches
from discopop_library.ProjectManager.services.patches import discover_patches
from discopop_library.ProjectManager.services.suggestions import SuggestionInfo, suggestion_detail_fields


class SuggestionDetails(QWidget):
    """``hint``: shown while nothing is selected; ``actions``: at the right of the title."""

    def __init__(self, dot_dp: str, hint: str, actions: Sequence[QWidget] = ()) -> None:
        super().__init__()
        self._dot_dp = dot_dp
        self.title = widgets.heading_label("")
        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        self.form.setContentsMargins(0, 0, 8, 0)
        fields = QWidget()
        fields_layout = QVBoxLayout(fields)
        fields_layout.setContentsMargins(0, 0, 0, 0)
        fields_layout.addLayout(self.form)
        fields_layout.addStretch(1)
        fields_area = QScrollArea()
        fields_area.setWidgetResizable(True)
        fields_area.setFrameShape(QFrame.Shape.NoFrame)
        fields_area.setWidget(fields)
        fields_area.setMinimumWidth(240)
        self.patch_view = widgets.CodeView()
        self.patch_view.setPlaceholderText("The patch of the suggestion appears here.")
        # a panel can add something to show instead of the patch
        self.patch_stack = QStackedWidget()
        self.patch_stack.addWidget(self.patch_view)
        self.body = QSplitter(Qt.Orientation.Horizontal)
        self.body.addWidget(fields_area)
        self.body.addWidget(self.patch_stack)
        self.body.setStretchFactor(1, 1)
        self.body.setSizes([300, 700])
        self.placeholder = widgets.empty_state_label(hint)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.placeholder)
        self.stack.addWidget(self.body)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.addLayout(widgets.hbox(self.title, None, *actions))
        layout.addWidget(self.stack, 1)

    def show_suggestion(self, info: Optional[SuggestionInfo], more_fields: Sequence[Tuple[str, str]] = ()) -> None:
        self.patch_stack.setCurrentWidget(self.patch_view)
        if info is None:
            self.title.setText("")
            self.stack.setCurrentWidget(self.placeholder)
            return
        fields = [(label, value) for label, value in suggestion_detail_fields(info) if label != "Suggestion"]
        self.show_fields(f"Suggestion {info.id}", [*more_fields, *fields])
        filenames = discover_patches(self._dot_dp).get(info.id, [])
        self.patch_view.set_diff(read_suggestion_patches(self._dot_dp, info.id, filenames))

    def show_fields(self, title: str, fields: Sequence[Tuple[str, str]]) -> None:
        self.title.setText(title)
        while self.form.rowCount():
            self.form.removeRow(0)
        for label, value in fields:
            value_label = QLabel(value)
            value_label.setWordWrap(True)
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.form.addRow(label + ":", value_label)
        self.stack.setCurrentWidget(self.body)
