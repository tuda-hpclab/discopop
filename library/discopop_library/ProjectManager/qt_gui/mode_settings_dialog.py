# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Settings > Blocker resolution modes: the modes the blocker resolution checks in by default, kept in the project.

The storage is ``discopop_library.BlockerResolution.mode_settings``: the check boxes of the Blocker Resolution stage
start from these modes, and a run from the command line without --modes uses them, too.
"""

from typing import Dict, List, Optional, Tuple, Union

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QLayout, QWidget

from discopop_library.BlockerResolution import mode_settings
from discopop_library.BlockerResolution.modes import DEFAULT_MODES, MODE_DESCRIPTIONS, MODES
from discopop_library.ProjectManager.qt_gui import dialogs, widgets

OPTIMISTIC_HINT = "optimistic may enable additional speedups; validate its results."

_NOTE = (
    "The modes the blocker resolution checks in by default, for this project: the Blocker Resolution stage starts "
    "with them selected (a run can still change them), and so does a run from the command line without --modes. "
    "Every loop is checked in the widest selected mode; the hot loops climb through the selected ones."
)


class ModeSettingsDialog(QDialog):
    """One check box per mode; Save keeps the selection in the project."""

    # the stored default modes changed
    saved = Signal()

    def __init__(self, dot_dp_path: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.dot_dp_path = dot_dp_path
        self.setWindowTitle("Blocker resolution modes")
        self.setMinimumWidth(560)
        stored = mode_settings.default_modes(dot_dp_path)
        self.mode_checks: Dict[str, QCheckBox] = {}
        rows: List[Union[QWidget, QLayout]] = []
        for mode in MODES:
            check = QCheckBox(mode)
            check.setChecked(mode in stored)
            check.toggled.connect(lambda _checked: self._update())
            self.mode_checks[mode] = check
            description = widgets.caption_label(MODE_DESCRIPTIONS[mode])
            rows.append(widgets.vbox(check, description, spacing=0))
        self.optimistic_hint = widgets.caption_label(OPTIMISTIC_HINT)
        rows.append(self.optimistic_hint)
        self.problem_label = QLabel("")
        self.restore_button = widgets.create_button("Restore default", self.restore_default)
        self.restore_button.setToolTip(
            "Select DiscoPoP's defaults: " + ", ".join(DEFAULT_MODES) + "; Save stores them."
        )
        self.save_button = widgets.primary_button("Save", self._save_clicked)
        self.close_button = widgets.create_button("Close", self.reject)
        layout = widgets.vbox(
            widgets.caption_label(_NOTE),
            *rows,
            self.problem_label,
            None,
            widgets.hbox(self.restore_button, None, self.save_button, self.close_button),
            margins=12,
            spacing=8,
        )
        self.setLayout(layout)
        self.setWindowFlag(Qt.WindowType.Window)
        self._update()

    def selected(self) -> Tuple[str, ...]:
        return tuple(mode for mode, check in self.mode_checks.items() if check.isChecked())

    def _update(self) -> None:
        self.problem_label.setText("" if self.selected() else "Select at least one mode.")
        self.save_button.setEnabled(bool(self.selected()))

    def restore_default(self) -> None:
        for mode, check in self.mode_checks.items():
            check.setChecked(mode in DEFAULT_MODES)

    def _save_clicked(self) -> None:
        self.save()

    def save(self) -> bool:
        try:
            mode_settings.save_default_modes(self.dot_dp_path, self.selected())
        except (OSError, ValueError) as error:
            dialogs.show_error(self, "Blocker Resolution Modes", "The modes could not be saved: " + str(error))
            return False
        self.saved.emit()
        return True
