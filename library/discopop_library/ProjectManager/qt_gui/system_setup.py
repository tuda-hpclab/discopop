# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The window "Set Up System": the devices of the computer the prediction assumes, drawn as cards, and the values of
the host CPU. The file is read and written by ``services/system_setup.py``."""

import math
from dataclasses import fields
from typing import Callable, Dict, Optional

import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLineEdit, QPushButton, QVBoxLayout, QWidget

from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.services import system_setup as service

_TITLE = "Set Up System"
_CARD_WIDTH = 190
_CARD_STYLE = (
    "QPushButton { border: 1px solid palette(mid); border-radius: 10px; background-color: palette(base);"
    " color: palette(text); padding: 10px; }"
    f"QPushButton:checked {{ border: 2px solid {widgets.ACCENT}; }}"
    "QPushButton:disabled { border: 1px dashed palette(mid); background-color: transparent;"
    f" color: {widgets.HINT_COLOR}; }}"
)
_HINTS = {
    "speedup": "How much faster a compute-bound loop runs in parallel; at most the number of threads.",
    "doall_delay": "µs to start and end a parallel loop.",
    "reduction_delay": "µs to start and end a parallel loop with a reduction.",
    "hotspot_slowdown": "How much longer a run with the hotspot instrumentation takes than the optimized program.",
}


def _format(value: float) -> str:
    """Without losing digits: an unchanged text has to give the stored value."""
    return str(int(value)) if value.is_integer() else repr(value)


def _parse(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return math.nan


def _card(text: str) -> QPushButton:
    card = QPushButton(text)
    card.setStyleSheet(_CARD_STYLE)
    card.setFixedWidth(_CARD_WIDTH)
    card.setAutoDefault(False)  # Enter saves
    return card


class SystemSetupDialog(QDialog):
    """A non-modal window for one system configuration file; it is deleted when closed."""

    def __init__(self, setup: service.SystemSetup, on_saved: Callable[[], object], parent: QWidget) -> None:
        super().__init__(parent)
        self.setup = setup
        self._on_saved = on_saved
        self.setWindowTitle(_TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowFlag(Qt.WindowType.Window)
        self.resize(640, 620)

        # the drawing: the host, connected to the accelerators beside it
        self.host_card = _card("")
        self.host_card.setCheckable(True)
        self.host_card.setAutoExclusive(True)
        self.host_card.setChecked(True)
        self.other_cards = [
            _card(f"{device.kind} {device.device_id}\n(not used)")
            for device in setup.devices
            if device.device_id != setup.host_id
        ]
        for card in self.other_cards:
            card.setEnabled(False)
            card.setToolTip("Only CPUs are supported at the moment.")
        drawing = widgets.hbox(self.host_card, spacing=0)
        if self.other_cards:
            bus = widgets.divider()
            bus.setFixedWidth(48)
            drawing.addWidget(bus, 0, Qt.AlignmentFlag.AlignVCenter)
            drawing.addLayout(widgets.vbox(*self.other_cards, spacing=8))
        drawing.addStretch(1)

        self.properties = widgets.FormSection("Host CPU")
        self.threads_label = widgets.heading_label(str(setup.threads))
        self.properties.add_row(
            "Threads:",
            self.threads_label,
            "Follows the Threads setting; every other number of threads has a description of its own.",
        )
        self.edits: Dict[str, QLineEdit] = {}
        for field in fields(service.HostValues):
            edit = QLineEdit()
            edit.setMaximumWidth(140)
            edit.textChanged.connect(lambda _text: self._update())
            self.edits[field.name] = edit
            self.properties.add_row(service.LABELS[field.name] + ":", edit, _HINTS[field.name])

        self.origin_label = widgets.caption_label("")
        self.error_label = widgets.error_label("")
        self.save_button = widgets.primary_button("Save", self._save)
        self.save_button.setDefault(True)
        self.close_button = widgets.create_button("Close", self._close)
        self.close_button.setAutoDefault(False)

        layout = QVBoxLayout(self)
        layout.setSpacing(widgets.CARD_SPACING)
        layout.addLayout(drawing)
        layout.addWidget(self.properties)
        layout.addWidget(self.origin_label)
        path = widgets.caption_label("File: " + setup.path)
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(path)
        layout.addWidget(self.error_label)
        layout.addStretch(1)
        layout.addLayout(widgets.hbox(None, self.save_button, self.close_button))
        self._show_setup()

    def values(self) -> service.HostValues:
        """As entered; a text which is no number gives NaN."""
        return service.HostValues(**{name: _parse(edit.text()) for name, edit in self.edits.items()})

    def is_modified(self) -> bool:
        return any(edit.text() != _format(getattr(self.setup.values, name)) for name, edit in self.edits.items())

    def _show_setup(self) -> None:
        for name, edit in self.edits.items():
            edit.setText(_format(getattr(self.setup.values, name)))
        self.host_card.setText(f"Host CPU\n{self.setup.threads} threads")
        if self.setup.measured_with is None:
            self.origin_label.setText("Not measured: the values are defaults or were edited by hand.")
        else:
            compiler = f" ({self.setup.measured_with})" if self.setup.measured_with else ""
            self.origin_label.setText(f"Speedup and start-up delays were measured on this computer{compiler}.")
        self._update()

    def _update(self) -> None:
        if len(self.edits) < len(fields(service.HostValues)):
            return  # being built
        values = self.values()
        errors = service.validate(self.setup, values)
        self.error_label.setText("\n".join(errors))
        self.error_label.setVisible(bool(errors))
        self.save_button.setEnabled(not errors and values != self.setup.values)

    def _save(self) -> None:
        try:
            self.setup = service.save(self.setup, self.values())
        except (service.SystemSetupError, OSError) as error:
            dialogs.show_error(self, _TITLE, str(error))
            return
        self._show_setup()
        self._on_saved()

    def _close(self) -> None:
        self.close()


def open_system_setup(
    parent: QWidget, path: str, on_saved: Callable[[], object], window: Optional[SystemSetupDialog]
) -> Optional[SystemSetupDialog]:
    """Shows the file ``path``. ``window``, the one opened before, is raised instead if it shows that file or holds
    changes which would get lost; otherwise it is replaced."""
    if window is not None and shiboken6.isValid(window) and window.isVisible():
        if window.setup.path == path or window.is_modified():
            window.raise_()
            window.activateWindow()
            return window
        window.close()
    try:
        setup = service.load(path)
    except service.SystemSetupError as error:
        dialogs.show_error(parent, _TITLE, str(error))
        return None
    window = SystemSetupDialog(setup, on_saved, parent)
    window.show()
    return window
