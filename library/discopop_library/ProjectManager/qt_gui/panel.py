# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The base class of the panels (the tabs of the main window).

A panel owns its widgets. It gets what it shares with the others in its constructor -- the arguments, the
:class:`ProjectState` and the status line -- and talks to other panels only through ``ProjectState`` events or
callbacks the main window passes in, never through attributes of the main window.
"""

from typing import Callable, Optional, Protocol

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QPushButton, QWidget

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.qt_gui.widgets import OutputConsole
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.services.project_state import ProjectState


class TabHost(Protocol):
    """What a panel may do with the tabs of the main window; tabs are named by the ``TAB_*`` constants."""

    def show_tab(self, name: str) -> None:
        """Bring tab ``name`` to the front."""

    def current_tab(self) -> str:
        """The name of the tab in front."""
        ...

    def set_tab_enabled(self, name: str, enabled: bool, tooltip: str = "") -> None:
        """Enable or disable tab ``name``; ``tooltip`` explains a disabled tab."""

    def set_tab_title(self, name: str, title: str) -> None:
        """Show ``title`` on tab ``name`` (e.g. "Editor *" for unsaved changes)."""


class Panel(QWidget):
    """A panel of the main window.

    A panel with output creates its :class:`OutputConsole` with :meth:`make_console` (a hidden child it does not lay
    out) and returns it from :meth:`output_console`; the main window shows it in the output dock below the panels (under
    :attr:`output_title`). A panel emits :attr:`output_requested` when it starts a job, so the dock opens on its
    console.
    """

    output_title = ""
    output_requested = Signal()
    #: True when the panel starts a job, False when it ended (any way); the sidebar shows a spinner meanwhile
    busy_changed = Signal(bool)
    #: a run of the panel ended successfully (not stopped, not failed); the main window then offers the next stage
    run_succeeded = Signal()

    def __init__(
        self,
        arguments: ProjectManagerArguments,
        project_state: ProjectState,
        status: StatusLine,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.arguments = arguments
        self.project_state = project_state
        self.status = status
        self._busy = False
        self._next_action: Optional[QPushButton] = None

    def set_next_action(self, title: str, callback: Callable[[], None]) -> None:
        """Offer an action in the header (e.g. "Next: Profiling →"), replacing an earlier one; a panel without a
        :class:`widgets.PanelHeader` ignores it. It goes away when the panel runs again (or :meth:`clear_next_action`).
        """
        header = getattr(self, "header", None)
        if not isinstance(header, widgets.PanelHeader):
            return
        if self._next_action is None:
            self._next_action = widgets.create_button("")
            self._next_action.setObjectName(widgets.FLAT_NAME)
            header.add_action(self._next_action, 0)
        else:
            self._next_action.clicked.disconnect()
        self._next_action.clicked.connect(lambda _checked=False: callback())
        self._next_action.setText(title)
        self._next_action.setToolTip("Open the recommended next step")
        self._next_action.setVisible(True)

    def clear_next_action(self) -> None:
        if self._next_action is not None:
            self._next_action.setVisible(False)

    def next_action_title(self) -> str:
        """The text of the visible next action ("" if none)."""
        button = self._next_action
        return button.text() if button is not None and not button.isHidden() else ""

    def click_next_action(self) -> None:
        """Trigger the visible next action (for tests and shortcuts)."""
        if self._next_action is not None and not self._next_action.isHidden():
            self._next_action.click()

    def set_busy(self, busy: bool) -> None:
        """Tell the main window that a job of this panel runs / ended (emits :attr:`busy_changed` on a change)."""
        if busy:
            self.clear_next_action()
        if busy != self._busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    def is_busy(self) -> bool:
        return self._busy

    def make_console(self) -> OutputConsole:
        """A console for the output pane: a hidden child until the main window moves it into the pane.

        Hidden, so that it is not drawn over the panel's widgets when there is no main window (unit tests).
        """
        console = OutputConsole(self)
        console.hide()
        return console

    def output_console(self) -> Optional[OutputConsole]:
        """The console of this panel for the output dock, or None if it has none."""
        return None

    def cancel_jobs(self) -> None:
        """Stop the background jobs of this panel; called when the window closes."""
