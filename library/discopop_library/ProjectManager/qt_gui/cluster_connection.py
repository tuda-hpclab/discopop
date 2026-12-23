# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The connection to a cluster in the GUI: logging in, and whether there is a connection."""

from typing import Callable, Optional

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QWidget

from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.services import cluster_access
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished

# the connection is not used to find out
REFRESH_MS = 5000


def log_in(parent: QWidget, name: str, done: Callable[[bool], None]) -> None:
    """Connect to the cluster, unless there is a connection. ``ssh`` asks in a terminal of the desktop, not
    here; ``done`` is told whether there is a connection, after an error was shown."""

    def finished(event: WorkEvent) -> None:
        if isinstance(event, WorkFinished):
            if event.error is not None:
                dialogs.show_error(parent, "Login on " + name, event.error)
            done(event.error is None)

    start_work(parent, lambda _context: cluster_access.log_in(name), finished)


class ClusterConnection(QWidget):
    """Whether there is a connection to a cluster, with a button to log in (``log_out``: or out)."""

    # what was found out about the cluster: connected or not
    known = Signal(bool)

    def __init__(self, log_out: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._log_out = log_out
        self._name = ""
        self._busy = False
        self._connected: Optional[bool] = None
        self.chip = widgets.StatusChip()
        self.button = widgets.create_button("Log in", self._clicked)
        self.setLayout(widgets.hbox(self.chip, self.button, None))
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._refresh_if_visible)
        self._timer.start()
        self.show_state(None)

    def set_cluster(self, name: str) -> None:
        """Empty: none."""
        self._name = name
        self.show_state(None)
        self.refresh()

    def _refresh_if_visible(self) -> None:
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        name = self._name
        if not name or self._busy:
            return

        def show(event: WorkEvent) -> None:
            # the answer about a cluster that was shown before says nothing about this one
            if isinstance(event, WorkFinished) and name == self._name and not self._busy:
                self.show_state(bool(event.result), event.error or "")

        start_work(self, lambda _context: cluster_access.is_connected(name), show)

    def show_state(self, connected: Optional[bool], error: str = "") -> None:
        """None: not known yet."""
        self._connected = connected
        if error:
            self.chip.set_status(widgets.CHIP_ERROR, "not usable", error)
        elif self._busy:
            self.chip.set_status(widgets.CHIP_BUSY, "see the terminal\u2026")
        elif connected:
            self.chip.set_status(widgets.CHIP_OK, "connected")
        else:
            self.chip.set_status(widgets.CHIP_IDLE, "" if connected is None else "not connected")
        self.button.setText("Log out" if connected else "Log in")
        self.button.setVisible(not error and connected is not None and (self._log_out or not connected))
        self.button.setEnabled(not self._busy)
        if connected is not None:
            self.known.emit(connected)

    def _clicked(self) -> None:
        name = self._name
        self._busy = True

        def done(connected: bool) -> None:
            self._busy = False
            if name == self._name:
                self.show_state(connected)
            else:
                self.refresh()

        if self._connected:
            start_work(self, lambda _context: cluster_access.log_out(name), lambda _event: done(False))
        else:
            self.show_state(False)
            log_in(self, name, done)
