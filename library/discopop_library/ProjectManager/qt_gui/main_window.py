# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The main window: the workflow sidebar on the left, the panel of the selected stage on the right with the output
pane below it, the status line at the bottom. The configuration selector is at the top of the stages that work on the
selected configuration (``tabs.CONFIG_STAGES``), the color theme in a menu at the bottom of the sidebar. The menu bar
has "View", "Settings" (the update check) and "Help" (versions, check for updates); an available update shows as a
button in the status line (``updates.py``).

The window assembles the panels and wires them: which panel reacts to which :class:`ProjectState` event, and the
few callbacks one panel offers another. The panels do not know each other. The window is their :class:`TabHost`:
the "tabs" of the panels are the stages of the sidebar.
"""

import os
import time
from functools import partial
from typing import Dict, List, Optional, Sequence, Set, Tuple

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QIcon, QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QMainWindow,
    QMenu,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui import dialogs, llm_dialogs, llm_logic, preferences, theme, widgets
from discopop_library.ProjectManager.qt_gui.output_pane import OutputPane
from discopop_library.ProjectManager.qt_gui.panel import Panel
from discopop_library.ProjectManager.qt_gui.clusters_dialog import ClustersDialog
from discopop_library.ProjectManager.qt_gui.mode_settings_dialog import ModeSettingsDialog
from discopop_library.ProjectManager.qt_gui.prompt_settings_dialog import PromptSettingsDialog
from discopop_library.ProjectManager.qt_gui.panels.autotuning_panel import AutotuningPanel
from discopop_library.ProjectManager.qt_gui.panels.config_list_panel import ConfigListPanel
from discopop_library.ProjectManager.qt_gui.panels.editor_panel import EditorPanel
from discopop_library.ProjectManager.qt_gui.panels.execute_panel import ExecutePanel
from discopop_library.ProjectManager.qt_gui.panels.hotspot_panel import HotspotPanel
from discopop_library.ProjectManager.qt_gui.panels.apply_panel import ApplyPanel
from discopop_library.ProjectManager.qt_gui.panels.patch_repair_panel import PatchRepairPanel
from discopop_library.ProjectManager.qt_gui.panels.pattern_detection_panel import PatternDetectionPanel
from discopop_library.ProjectManager.qt_gui.panels.build_panel import BuildPanel
from discopop_library.ProjectManager.qt_gui.panels.profiling_panel import ProfilingPanel
from discopop_library.ProjectManager.qt_gui.panels.report_panel import ReportPanel
from discopop_library.ProjectManager.qt_gui.panels.setup_panel import SetupPanel
from discopop_library.ProjectManager.qt_gui.panels.blocker_resolution_panel import BlockerResolutionPanel
from discopop_library.ProjectManager.qt_gui.status import StatusLine
from discopop_library.ProjectManager.qt_gui.updates import UpdateController, show_versions

# re-exported: the names were defined here first
from discopop_library.ProjectManager.qt_gui.tabs import (
    CONFIG_STAGES,
    NAV_SECTIONS,
    TAB_AUTOTUNING as TAB_AUTOTUNING,
    TAB_EDITOR as TAB_EDITOR,
    TAB_EXECUTE as TAB_EXECUTE,
    TAB_HOTSPOT as TAB_HOTSPOT,
    TAB_ORDER as TAB_ORDER,
    TAB_PATCH_REPAIR as TAB_PATCH_REPAIR,
    TAB_PATTERN_DETECTION as TAB_PATTERN_DETECTION,
    TAB_BUILD as TAB_BUILD,
    TAB_PROFILING as TAB_PROFILING,
    TAB_REPORT as TAB_REPORT,
    TAB_APPLY as TAB_APPLY,
    TAB_SETUP as TAB_SETUP,
    TAB_BLOCKER_RESOLUTION as TAB_BLOCKER_RESOLUTION,
)
from discopop_library.ProjectManager.qt_gui.workflow_nav import WorkflowNav
from discopop_library.ProjectManager.services.project_state import (
    AutotuningChanged,
    AutotuningFinished,
    ConfigChanged,
    ConfigurationsChanged,
    HotspotsChanged,
    LlmConfigChanged,
    PatternsChanged,
    CallpathPruningChanged,
    ProjectDirectoriesChanged,
    SourcesChanged,
    ProjectState,
    ResultsChanged,
)
from discopop_library.BlockerResolution.prompt_store import custom_prompt_dir
from discopop_library.ProjectManager.services.suggestions import suggestions_fingerprint
from discopop_library.ProjectManager.services.workflow_status import (
    EXPERT_STAGES,
    StageStatus,
    STAGE_BLOCKER_RESOLUTION,
    StageState,
    count_blocked_loops,
    expert_stages_to_show,
    forget_build_states,
    recommended_next_stage,
    stage_statuses,
)

ICON_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "icon.png")

# the statuses of the stages are recomputed this long after the last event (a job publishes several in a row)
STATUS_DEBOUNCE_MS = 150
# and at most this often when the window is activated (the sources may have changed outside the GUI)
STATUS_ON_ACTIVATE_MIN_S = 2.0


_DEFAULT_OUTPUT_HEIGHT = 260


class ElidedPathLabel(QLabel):
    """Shows a path, cut in the middle with an ellipsis when it does not fit; the full path is the tooltip."""

    def __init__(self, path: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._path = path
        self.setToolTip(path)
        widgets.set_label_color(self, widgets.STATUS_IDLE)
        self._elide()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 (Qt's name)
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        width = self.width() if self.width() > 1 else 10_000
        # in the middle: the start (where the project lives) and the end (its name) are the informative parts
        self.setText(self.fontMetrics().elidedText(self._path, Qt.TextElideMode.ElideMiddle, width))


# the widest the path of the .discopop directory is shown in the status line (shortened in the middle beyond)
_PATH_MAX_WIDTH = 520


class MainWindow(QMainWindow):
    """The window; it is the :class:`TabHost` of the panels."""

    def __init__(self, arguments: ProjectManagerArguments, was_initialized: bool = False) -> None:
        super().__init__()
        self.setWindowTitle("DiscoPoP Project Manager")
        self.setWindowIcon(QIcon(ICON_PATH))
        self.resize(1600, 1000)
        self.setMinimumSize(1100, 700)
        self.arguments = arguments
        self.was_initialized = was_initialized
        self.project_state = ProjectState()
        self.panels: List[Panel] = []

        self.status = StatusLine()
        self.statusBar().addWidget(self.status, 1)
        # set by "Restart now" after an update: run_qt_gui starts the GUI again once the window is closed
        self.restart_requested = False
        self.updates = UpdateController(self, self.busy_reason, self.restart)
        self.statusBar().addPermanentWidget(self.updates.button)
        # the project's path at the right end of the status line: there when needed, without taking the eye
        self.dot_dp_label = ElidedPathLabel(arguments.dot_dp)
        self.dot_dp_label.setMinimumWidth(80)
        self.dot_dp_label.setMaximumWidth(_PATH_MAX_WIDTH)
        self.statusBar().addPermanentWidget(self.dot_dp_label)

        self.nav = WorkflowNav([(heading, list(stages)) for heading, stages in NAV_SECTIONS])
        self.nav.stage_selected.connect(self._on_stage_selected)
        self.stack = QStackedWidget()
        self.output_pane = OutputPane()
        # the panel above, the output below; the pane collapses to its header
        self.content_splitter = QSplitter(Qt.Orientation.Vertical)
        self.content_splitter.setChildrenCollapsible(False)
        self._expanded_output_height = _DEFAULT_OUTPUT_HEIGHT
        self.output_pane.expanded_changed.connect(self._on_output_expanded)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self._tab_widgets: Dict[str, QWidget] = {}
        self._pending_tab_state: Dict[str, Tuple[bool, str]] = {}
        self._pending_tab_titles: Dict[str, str] = {}
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(STATUS_DEBOUNCE_MS)
        self._status_timer.timeout.connect(self.refresh_stage_statuses)
        self._statuses_computed_at = 0.0
        # set on close: a job ending afterwards publishes events, the sidebar must not be refreshed any more
        self._closing = False
        # the expert stages (blocker resolution, patch repair) shown on request: the saved switch of the View menu, and
        # the ones a ``show_tab`` revealed during this session
        self._show_expert_stages = preferences.show_expert_stages()
        self._revealed_stages: Set[str] = set()
        # the stages whose panel offers "Next: ..." after a successful run
        self._offered: Set[str] = set()

        self._build_panels()
        self._build_frame()
        self._build_menu_bar()
        self.refresh_stage_statuses()
        self.show_tab(TAB_EDITOR)

    # --- assembly ---

    def _build_panels(self) -> None:
        """Create the panels and wire them: the events each one reacts to beyond its own, and the callbacks."""
        args, state, status = self.arguments, self.project_state, self.status
        # Execute and Profiling run the configuration (Profiling in place): one at a time; the Report holds its PDF
        # report back while either runs
        self.execute_panel = ExecutePanel(
            args,
            state,
            status,
            self,
            run_state_changed=lambda running: self._run_state_changed(self.profiling_panel, running),
        )
        self.profiling_panel = ProfilingPanel(
            args,
            state,
            status,
            self,
            run_state_changed=lambda running: self._run_state_changed(self.execute_panel, running),
        )
        self.build_panel = BuildPanel(args, state, status, self, run_state_changed=self._build_state_changed)
        self.setup_panel = SetupPanel(args, state, status, self)
        self.editor_panel = EditorPanel(args, state, status, self)
        self.report_panel = ReportPanel(args, state, status, self.execute_panel.console.append_text)
        self.hotspot_panel = HotspotPanel(args, state, status, self.execute_panel.timeouts)
        self.pattern_detection_panel = PatternDetectionPanel(args, state, status, self)
        self.blocker_resolution_panel = BlockerResolutionPanel(args, state, status)
        self.patch_repair_panel = PatchRepairPanel(args, state, status)
        self.autotuning_panel = AutotuningPanel(
            args,
            state,
            status,
            self,
            open_clusters=lambda: self.open_clusters(),
            apply_selection=self._apply_selection,
        )
        self.apply_panel = ApplyPanel(args, state, status, self)
        self.config_list = ConfigListPanel(
            args,
            state,
            status,
            confirm_leave_config=self.editor_panel.confirm_leave,
            tabs=self,
        )
        self.panels.append(self.config_list)
        self._add_theme_menu()
        panels: Dict[str, Panel] = {
            TAB_SETUP: self.setup_panel,
            TAB_EDITOR: self.editor_panel,
            TAB_BUILD: self.build_panel,
            TAB_PROFILING: self.profiling_panel,
            TAB_HOTSPOT: self.hotspot_panel,
            TAB_PATTERN_DETECTION: self.pattern_detection_panel,
            TAB_BLOCKER_RESOLUTION: self.blocker_resolution_panel,
            TAB_PATCH_REPAIR: self.patch_repair_panel,
            TAB_AUTOTUNING: self.autotuning_panel,
            TAB_EXECUTE: self.execute_panel,
            TAB_REPORT: self.report_panel,
            TAB_APPLY: self.apply_panel,
        }
        # in the order of the sidebar
        for name in TAB_ORDER:
            self.add_tab(name, panels[name])
        self.apply_panel.busy_changed.connect(self._apply_state_changed)

        # the autotuner records its measurements as execution results
        state.subscribe(AutotuningFinished, lambda _event: self.report_panel.update_display())
        # a profiling run (results) or a new configuration can make the Autotuning tab usable
        state.subscribe(ResultsChanged, lambda _event: self.autotuning_panel.update_tab_state())
        state.subscribe(ConfigurationsChanged, lambda _event: self.autotuning_panel.update_tab_state())
        self.autotuning_panel.update_tab_state()
        self.pattern_detection_panel.refresh()
        # every change of the project can change what the stages have done
        for event_type in (
            ConfigChanged,
            ConfigurationsChanged,
            ResultsChanged,
            PatternsChanged,
            HotspotsChanged,
            AutotuningChanged,
            AutotuningFinished,
            ProjectDirectoriesChanged,
            CallpathPruningChanged,
            SourcesChanged,
        ):
            state.subscribe(event_type, lambda _event: self._status_timer.start())
        # a measurement or a run can rebuild what the hotspot stage compares with the sources
        state.subscribe(HotspotsChanged, lambda _event: forget_build_states())
        state.subscribe(SourcesChanged, lambda _event: forget_build_states())
        # what the suggestion lists showed when they were last told: a change made outside the GUI is noticed when the
        # window is activated again (_check_suggestions_changed)
        self._remember_suggestions_fingerprint()
        state.subscribe(PatternsChanged, lambda _event: self._remember_suggestions_fingerprint())
        state.subscribe(ResultsChanged, lambda _event: forget_build_states())
        # another configuration: the offers of the last run no longer apply
        state.subscribe(ConfigChanged, lambda _event: self._withdraw_all_offers())
        state.subscribe(ConfigurationsChanged, lambda _event: self._withdraw_all_offers())
        # the connections saved under Settings > LLM connections (or edited by hand and reloaded) are offered at once
        state.subscribe(LlmConfigChanged, lambda _event: self.blocker_resolution_panel.reload_connections())
        state.subscribe(LlmConfigChanged, lambda _event: self.patch_repair_panel.reload_connections())
        QShortcut(QKeySequence.StandardKey.Save, self, self.save_shortcut)

    def _build_menu_bar(self) -> None:
        """The menu bar: "View" with "Reset" (the layout as at the start), "Settings" with the LLM configuration
        (connections, backends, reload), the prompts and the default modes of the blocker resolution and "Updates"
        (whether to check at the start, the release channel), "Help" with "Version" and "Check for updates"."""
        # in the window, at its top (not in the global menu bar of the desktop)
        self.menuBar().setNativeMenuBar(False)
        self.view_menu = self.menuBar().addMenu("&View")
        self.reset_view_action = self.view_menu.addAction("&Reset")
        self.reset_view_action.setToolTip("Undo manual changes of the layout: box heights, splitters, the output pane")
        self.reset_view_action.triggered.connect(lambda _checked=False: self.reset_view())
        self.expert_stages_action = self.view_menu.addAction("Show &expert stages")
        self.expert_stages_action.setCheckable(True)
        self.expert_stages_action.setChecked(self._show_expert_stages)
        self.expert_stages_action.setToolTip(
            "Always show Blocker Resolution and Patch Repair in the sidebar. Otherwise they appear when there are "
            "blocked loops to check or they have results."
        )
        self.expert_stages_action.toggled.connect(self.set_show_expert_stages)
        self.settings_menu = self.menuBar().addMenu("&Settings")
        self.llm_connections_action = self.settings_menu.addAction("LLM connections\u2026")
        self.llm_connections_action.setToolTip(
            "Edit the LLM connections (agent, model and their settings) of patch repair and the blocker resolution"
        )
        self.llm_connections_action.triggered.connect(lambda _checked=False: self.open_llm_dialog("connections"))
        self.llm_backends_action = self.settings_menu.addAction("LLM backends\u2026")
        self.llm_backends_action.setToolTip(
            "Where each coding agent is installed on this machine, and what every connection through it defaults to"
        )
        self.llm_backends_action.triggered.connect(lambda _checked=False: self.open_llm_dialog("backends"))
        self.reload_llm_action = self.settings_menu.addAction("Reload LLM configuration from disk")
        self.reload_llm_action.setToolTip("Read the LLM configuration again after it was edited outside the GUI")
        self.reload_llm_action.triggered.connect(lambda _checked=False: self.reload_llm_configuration())
        self.llm_dialogs: Dict[str, llm_dialogs.LlmDialog] = {}
        self.settings_menu.addSeparator()
        self.prompt_settings_action = self.settings_menu.addAction("Blocker resolution prompts\u2026")
        self.prompt_settings_action.setToolTip("Edit the prompts the blocker resolution sends to the LLM agent")
        self.prompt_settings_action.triggered.connect(lambda _checked=False: self.open_prompt_settings())
        self.prompt_settings_dialog: Optional[PromptSettingsDialog] = None
        self.mode_settings_action = self.settings_menu.addAction("Blocker resolution modes\u2026")
        self.mode_settings_action.setToolTip("Choose the modes the blocker resolution checks in by default")
        self.mode_settings_action.triggered.connect(lambda _checked=False: self.open_mode_settings())
        self.mode_settings_dialog: Optional[ModeSettingsDialog] = None
        self.settings_menu.addSeparator()
        self.clusters_action = self.settings_menu.addAction("Clusters\u2026")
        self.clusters_action.setToolTip("The clusters the autotuner can use via SSH")
        self.clusters_action.triggered.connect(lambda _checked=False: self.open_clusters())
        self.clusters_dialog: Optional[ClustersDialog] = None
        self.settings_menu.addSeparator()
        self.updates_menu = self.updates.build_settings_menu(self.settings_menu)
        self.help_menu = self.menuBar().addMenu("&Help")
        self.version_action = self.help_menu.addAction("&Version")
        self.version_action.setToolTip("The installed DiscoPoP packages and their versions")
        self.version_action.triggered.connect(lambda _checked=False: show_versions(self))
        self.check_updates_action = self.help_menu.addAction("&Check for updates")
        self.check_updates_action.setToolTip("Ask PyPI for newer versions of the installed DiscoPoP packages")
        self.check_updates_action.triggered.connect(lambda _checked=False: self.updates.check(manual=True))

    def open_mode_settings(self) -> ModeSettingsDialog:
        """Open (or raise) the dialog choosing the default modes of the blocker resolution of this project; a save
        selects them in the Blocker Resolution stage."""
        dialog = self.mode_settings_dialog
        if dialog is None:
            dialog = ModeSettingsDialog(self.arguments.dot_dp, self)
            self.mode_settings_dialog = dialog
            dialog.saved.connect(self.blocker_resolution_panel.reload_default_modes)
            dialog.finished.connect(lambda _result=0: setattr(self, "mode_settings_dialog", None))
            dialog.finished.connect(dialog.deleteLater)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def _apply_selection(self, suggestions: Sequence[str]) -> None:
        """Open the stage Apply Suggestions with these suggestions selected."""
        self.apply_panel.selector.set_selected_ids(list(suggestions))
        self.show_tab(TAB_APPLY)

    def open_clusters(self) -> ClustersDialog:
        """Open (or raise) the settings of the clusters; a change shows in the Autotuning stage at once."""
        dialog = self.clusters_dialog
        if dialog is None:
            panel = self.autotuning_panel
            dialog = ClustersDialog(self.arguments.project_dir, lambda: panel.cluster_in_use, self)
            self.clusters_dialog = dialog
            dialog.saved.connect(panel.execution_section.reload_clusters)
            dialog.finished.connect(lambda _result=0: setattr(self, "clusters_dialog", None))
            dialog.finished.connect(dialog.deleteLater)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def open_prompt_settings(self) -> PromptSettingsDialog:
        """Open (or raise) the dialog editing the prompt templates of the blocker resolution of this project."""
        dialog = self.prompt_settings_dialog
        if dialog is None:
            dialog = PromptSettingsDialog(custom_prompt_dir(self.arguments.dot_dp), self)
            self.prompt_settings_dialog = dialog
            dialog.finished.connect(lambda _result=0: setattr(self, "prompt_settings_dialog", None))
            dialog.finished.connect(dialog.deleteLater)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def open_llm_dialog(self, kind: str) -> Optional[llm_dialogs.LlmDialog]:
        """Open (or raise) the editor ``kind`` ("connections" / "backends") of the project's LLM configuration; None
        if the file cannot be read (the reason is shown). A save tells the panels (``LlmConfigChanged``)."""
        dialog = self.llm_dialogs.get(kind)
        if dialog is None:
            dialog = llm_dialogs.open_llm_dialog(self, kind, llm_logic.config_path(self.arguments.dot_dp))
            if dialog is None:
                return None
            self.llm_dialogs[kind] = dialog
            dialog.saved.connect(lambda: self.project_state.publish(LlmConfigChanged()))
            dialog.finished.connect(lambda _result=0: self.llm_dialogs.pop(kind, None))
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def reload_llm_configuration(self) -> None:
        """Read the LLM configuration again (edited outside the GUI) and say what it holds."""
        self.project_state.publish(LlmConfigChanged())
        names, error = llm_logic.read_connection_names(self.arguments.dot_dp)
        if error is not None:
            self.status.set(error, widgets.STATUS_FAIL)
        else:
            self.status.set(f"Reloaded the LLM configuration: {len(names)} connection(s)", reset_ms=5000)

    def busy_reason(self) -> str:
        """Why the packages cannot be replaced now ("" if they can): a job of a panel runs."""
        busy = [panel.output_title or type(panel).__name__ for panel in self.panels if panel.is_busy()]
        return f"A job is running ({', '.join(busy)})." if busy else ""

    def restart(self) -> None:
        """Close the window and start the GUI again (after an update; see ``app.run_qt_gui``)."""
        self.restart_requested = True
        self.close()

    def reset_view(self) -> None:
        """Undo the manual changes of the layout: resized boxes, splitter positions, the height of the output pane."""
        for handle in self.findChildren(widgets.ResizeHandle):
            handle.reset()
        for panel in self.panels:
            reset = getattr(panel, "reset_view", None)
            if callable(reset):
                reset()
        for settings_splitter in self.findChildren(widgets.SettingsSplitter):
            settings_splitter.reset_width()
        self.splitter.setSizes([220, 1380])
        self._expanded_output_height = _DEFAULT_OUTPUT_HEIGHT
        if self.output_pane.is_expanded():
            total = sum(self.content_splitter.sizes())
            output = min(self._expanded_output_height, total // 2)
            self.content_splitter.setSizes([total - output, output])

    def _add_theme_menu(self) -> None:
        """The menu "Theme" (System / Light / Dark) of the button at the bottom of the sidebar."""
        self.theme_menu = QMenu("Theme", self)
        self.theme_actions: Dict[str, QAction] = {}
        group = QActionGroup(self.theme_menu)
        group.setExclusive(True)
        for key in theme.THEMES:
            action = self.theme_menu.addAction(theme.THEME_TITLES[key])
            action.setCheckable(True)
            action.setChecked(key == theme.current_theme())
            action.triggered.connect(lambda _checked=False, key=key: self.set_theme(key))
            group.addAction(action)
            self.theme_actions[key] = action

    def set_theme(self, key: str) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            theme.set_theme(app, key)
        self.theme_actions[theme.current_theme()].setChecked(True)

    def _build_state_changed(self, running: bool) -> None:
        """A build runs: the stages that run the configuration wait."""
        self.execute_panel.set_blocked(running)
        self.profiling_panel.set_blocked(running)
        self.report_panel.set_execution_running(running)
        self.setup_panel.set_blocked(running)

    def _apply_state_changed(self, running: bool) -> None:
        """The Apply Suggestions stage writes the sources: the stages that build or run them wait."""
        self.build_panel.set_blocked(running)
        self._build_state_changed(running)
        # the others read, copy or regenerate the sources and the patches: the whole page waits
        for panel in (
            self.hotspot_panel,
            self.pattern_detection_panel,
            self.blocker_resolution_panel,
            self.patch_repair_panel,
            self.autotuning_panel,
        ):
            panel.setEnabled(not running)

    def _update_apply_blocked(self) -> None:
        """The sources must not change while a job of another stage runs."""
        apply_panel = getattr(self, "apply_panel", None)
        if apply_panel is None:
            return
        busy = [p.output_title or type(p).__name__ for p in self.panels if p is not apply_panel and p.is_busy()]
        apply_panel.set_blocked(bool(busy), f"A job is running ({', '.join(busy)})." if busy else "")

    def _run_state_changed(self, other: "ExecutePanel | ProfilingPanel", running: bool) -> None:
        other.set_blocked(running)
        # Execute and Profiling run the configuration: not while it is built
        self.build_panel.set_blocked(running)
        self.report_panel.set_execution_running(running)
        self.setup_panel.set_blocked(running)

    def save_shortcut(self) -> None:
        """Ctrl+S: saves the files of the stage in front (Project Setup or Configuration Setup)."""
        current = self.current_tab()
        if current == TAB_SETUP:
            self.setup_panel.save()
        elif current == TAB_EDITOR:
            self.editor_panel.save()

    def _build_frame(self) -> None:
        """Sidebar | (panel over output pane), the whole height of the window (no header bar: the title is the
        window's, the configuration selector is on the stages that use it)."""
        # the sidebar and the status line are the frame of the window, in a color of their own (widgets.chrome_color)
        # and separated from the page by a line
        self.sidebar = QFrame()
        self.sidebar.setObjectName(widgets.SIDEBAR_NAME)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(0, 8, 0, 8)
        sidebar_layout.addWidget(self.nav, 1)
        # the settings of the application (the color theme) at the bottom of the sidebar, on every stage
        self.theme_button = QToolButton()
        self.theme_button.setObjectName(widgets.FLAT_NAME)
        self.theme_button.setText("◐ Theme")
        self.theme_button.setToolTip("The color theme: System, Light or Dark")
        self.theme_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.theme_button.setMenu(self.theme_menu)
        footer = widgets.hbox(self.theme_button, None, margins=0)
        # in line with the stages above it (their tiles are 6 px in from the edges)
        footer.setContentsMargins(6, 4, 6, 0)
        sidebar_layout.addLayout(footer)
        self.statusBar().setObjectName(widgets.STATUS_BAR_NAME)

        self.content_splitter.addWidget(self.stack)
        self.content_splitter.addWidget(self.output_pane)
        self.content_splitter.setStretchFactor(0, 1)
        self.content_splitter.setStretchFactor(1, 0)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(self.content_splitter)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([220, 1380])

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.splitter, 1)
        self.setCentralWidget(central)
        self.stack.currentChanged.connect(lambda _index: self._place_config_selector())
        self._place_config_selector()

    def after_show(self) -> None:
        """Called once the window is visible: the wizard of a fresh project opens on top of it. The check for
        updates starts afterwards (once the wizard is closed), so the wizard's opt-out comes first."""
        # the first stage in the sidebar has the keyboard focus, not the first widget of the page
        self.nav.setFocus()
        self.config_list.maybe_open_wizard(self.was_initialized, then=self.updates.check_at_start)

    # --- the stages ---

    def add_tab(self, name: str, widget: QWidget) -> None:
        """Put ``widget`` at the place of stage ``name`` (replacing what is there) and register it if it is a panel.

        A state set before the stage existed (enabled, tooltip, title) is applied to it.
        """
        if name in self._tab_widgets:
            old = self._tab_widgets[name]
            if isinstance(old, Panel):
                self.panels.remove(old)
                old_console = old.output_console()
                if old_console is not None:
                    self.output_pane.remove_console(old_console)
            if self.config_list.parentWidget() is old:
                # the selector outlives the page it was on
                old_layout = old.layout()
                if old_layout is not None:
                    old_layout.removeWidget(self.config_list)
                self.config_list.setParent(self)
                self.config_list.setVisible(False)
            index = self.stack.indexOf(old)
            was_current = self.stack.currentWidget() is old
            self.stack.removeWidget(old)
            self.stack.insertWidget(index, widget)
            if was_current:
                self.stack.setCurrentWidget(widget)
        else:
            self.stack.addWidget(widget)
        self._tab_widgets[name] = widget
        if isinstance(widget, Panel):
            self.panels.append(widget)
            if widget is not getattr(self, "apply_panel", None):
                widget.busy_changed.connect(lambda _busy: self._update_apply_blocked())
            self._add_output_of(name, widget)
            if name in self.nav.stages():
                widget.busy_changed.connect(lambda busy, key=name: self._on_panel_busy(key, busy))
                widget.run_succeeded.connect(lambda key=name: self._on_run_succeeded(key))
                self.nav.set_running(name, widget.is_busy())
            # every stage gets the same page margins, whatever its own layout set
            layout = widget.layout()
            if layout is not None:
                layout.setContentsMargins(*widgets.PAGE_MARGINS)
        if name in self._pending_tab_state:
            self.set_tab_enabled(name, *self._pending_tab_state.pop(name))
        if name in self._pending_tab_titles:
            self.set_tab_title(name, self._pending_tab_titles.pop(name))

    def _place_config_selector(self) -> None:
        """Put the configuration selector first into the content of the stage in front (below its header, so the
        titles of all stages are at the same height) if it works on the selected configuration (``CONFIG_STAGES``),
        else hide it. Every way to another page (the sidebar, ``show_tab``, a
        replaced page) changes the current widget of the stack, which calls this."""
        selector = self.config_list
        current = self.current_tab()
        page = self._tab_widgets.get(current)
        layout = page.layout() if page is not None and current in CONFIG_STAGES else None
        if not isinstance(layout, QVBoxLayout):
            # on the other stages it stays where it was, hidden (and parented: it is the parent of its dialogs)
            selector.setVisible(False)
            return
        if selector.parentWidget() is not page:
            old_parent = selector.parentWidget()
            old_layout = old_parent.layout() if old_parent is not None else None
            if old_layout is not None:
                old_layout.removeWidget(selector)
            # the first content of the page: right below its header (a page without one: at the top)
            header = getattr(page, "header", None)
            index = layout.indexOf(header) + 1 if isinstance(header, QWidget) else 0
            layout.insertWidget(max(index, 0), selector, 0, Qt.AlignmentFlag.AlignLeft)
        selector.setVisible(True)

    def config_selector_stage(self) -> str:
        """The stage showing the configuration selector ("" if none does)."""
        if not self.config_list.isVisibleTo(self):
            return ""
        return next(
            (name for name, widget in self._tab_widgets.items() if widget is self.config_list.parentWidget()), ""
        )

    def tab(self, name: str) -> QWidget:
        return self._tab_widgets[name]

    def tab_names(self) -> List[str]:
        """The stages in the order of the sidebar."""
        return self.nav.stages()

    def show_tab(self, name: str) -> None:
        if name not in self._tab_widgets:
            return
        if name in EXPERT_STAGES and self.nav.is_stage_hidden(name):
            # a link to a hidden expert stage shows it (until the window closes)
            self._revealed_stages.add(name)
            self.nav.set_stage_hidden(name, False)
        self.stack.setCurrentWidget(self._tab_widgets[name])
        if self.nav.current_stage() != name:
            self.nav.select_stage(name)

    def current_tab(self) -> str:
        current = self.stack.currentWidget()
        return next((name for name, widget in self._tab_widgets.items() if widget is current), "")

    def set_tab_title(self, name: str, title: str) -> None:
        """Show ``title`` for stage ``name``; the key in it (e.g. "Editor *") is replaced by the stage's title."""
        if name not in self._tab_widgets:
            self._pending_tab_titles[name] = title
            return
        default = self.nav.default_title(name)
        self.nav.set_title(name, default + title[len(name) :] if title.startswith(name) else title)

    def tab_title(self, name: str) -> str:
        return self.nav.title(name)

    def set_tab_enabled(self, name: str, enabled: bool, tooltip: str = "") -> None:
        if name not in self._tab_widgets:
            # a panel decides about its stage in its constructor, before the window added it
            self._pending_tab_state[name] = (enabled, tooltip)
            return
        self.nav.set_stage_enabled(name, enabled, tooltip)
        if enabled:
            self._status_timer.start()
        elif self.current_tab() == name:
            self.show_tab(TAB_EDITOR)

    def is_tab_enabled(self, name: str) -> bool:
        return self.nav.is_stage_enabled(name)

    def tab_tooltip(self, name: str) -> str:
        return self.nav.item_tooltip(name)

    def _on_stage_selected(self, name: str) -> None:
        if name in self._tab_widgets:
            self.stack.setCurrentWidget(self._tab_widgets[name])

    def refresh_stage_statuses(self) -> None:
        """Ask the services what each stage has done and show it in the sidebar."""
        if self._closing:
            return
        self._statuses_computed_at = time.monotonic()
        statuses = stage_statuses(self.arguments, self.project_state.current_config)
        for name, status in statuses.items():
            if name in self._tab_widgets:
                self.nav.set_status(name, status)
        self._update_guidance(statuses)

    # --- guidance: the recommended stage, the expert stages ---

    def set_show_expert_stages(self, show: bool) -> None:
        """The switch "View > Show expert stages" (saved for the next start)."""
        self._show_expert_stages = show
        preferences.set_show_expert_stages(show)
        if self.expert_stages_action.isChecked() != show:
            self.expert_stages_action.setChecked(show)
        if not show:
            self._revealed_stages.clear()
        self.refresh_stage_statuses()

    def _update_guidance(self, statuses: Dict[str, StageStatus]) -> None:
        """Hide / show the expert stages, mark the recommended stage and blocked loops, update the "Next" buttons."""
        shown = expert_stages_to_show(statuses, self._show_expert_stages) | self._revealed_stages
        current = self.current_tab()
        if current in EXPERT_STAGES:
            shown.add(current)  # never hide the page in front
        for stage in EXPERT_STAGES:
            if stage in self._tab_widgets:
                self.nav.set_stage_hidden(stage, stage not in shown)
        recommended = recommended_next_stage(statuses)
        self.nav.set_recommended(recommended if recommended in self._tab_widgets else None)
        blocker = statuses.get(STAGE_BLOCKER_RESOLUTION)
        blocked = count_blocked_loops(self.arguments.dot_dp)
        hint = ""
        if blocker is not None and blocker.state in (StageState.NOT_RUN, StageState.STALE) and blocked:
            hint = (
                f"The pattern detection rejected {blocked} loop(s) for a few dependencies between iterations. "
                "The blocker resolution can check them with an LLM agent."
            )
        self.nav.set_attention(STAGE_BLOCKER_RESOLUTION, hint)
        self._update_next_buttons(statuses, self.nav.recommended_stage())

    def _update_next_buttons(self, statuses: Dict[str, StageStatus], recommended: Optional[str]) -> None:
        """After a successful run of a stage the panel offers "Next: <stage> →". The offer is re-checked at every
        refresh: it stays while its own stage is done and some other stage is recommended, and leads to that stage."""
        for name in sorted(self._offered):
            panel = self._tab_widgets.get(name)
            status = statuses.get(name)
            if (
                not isinstance(panel, Panel)
                or status is None
                or status.state != StageState.DONE
                or recommended in (None, name)
            ):
                self._withdraw_offer(name)
                continue
            assert recommended is not None
            panel.set_next_action(f"Next: {self.nav.default_title(recommended)} \u2192", partial(self._go_next, name))

    def _withdraw_offer(self, name: str) -> None:
        self._offered.discard(name)
        panel = self._tab_widgets.get(name)
        if isinstance(panel, Panel):
            panel.clear_next_action()

    def _on_run_succeeded(self, name: str) -> None:
        self._offered.add(name)
        self._status_timer.start()

    def _withdraw_all_offers(self) -> None:
        for name in list(self._offered):
            self._withdraw_offer(name)

    def _go_next(self, name: str) -> None:
        target = self.nav.recommended_stage()
        if target is not None and target != name:
            self.show_tab(target)

    def _on_panel_busy(self, name: str, busy: bool) -> None:
        self.nav.set_running(name, busy)
        if busy:
            self._offered.discard(name)  # the panel clears its own button
        else:
            self._status_timer.start()

    def event(self, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.WindowActivate
            and time.monotonic() - self._statuses_computed_at > STATUS_ON_ACTIVATE_MIN_S
        ):
            # the sources may have been edited in another program
            forget_build_states()
            self._status_timer.start()
        if event.type() == QEvent.Type.WindowActivate:
            self._check_suggestions_changed()
        return super().event(event)

    def _check_suggestions_changed(self) -> None:
        """Tell the stages if the suggestions changed outside the GUI (e.g. approvals published or withdrawn by
        ``discopop_blocker_resolution`` in a terminal): their lists refresh on ``PatternsChanged`` only."""
        if self._closing:
            return
        fingerprint = suggestions_fingerprint(self.arguments.dot_dp)
        if fingerprint != self._suggestions_fingerprint:
            self.project_state.publish(PatternsChanged())  # also updates the fingerprint

    def _remember_suggestions_fingerprint(self) -> None:
        self._suggestions_fingerprint = suggestions_fingerprint(self.arguments.dot_dp)

    # --- the output pane ---

    def _add_output_of(self, name: str, panel: Panel) -> None:
        """Put the console of ``panel`` into the output pane; its jobs bring it to the front."""
        console = panel.output_console()
        if console is None or console in self.output_pane.consoles():
            return
        self.output_pane.add_console(panel.output_title or name, console)
        panel.output_requested.connect(lambda c=console: self.output_pane.show_console(c))

    def _on_output_expanded(self, expanded: bool) -> None:
        sizes = self.content_splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        if expanded:
            output = min(self._expanded_output_height, total // 2)
        else:
            if len(sizes) == 2 and sizes[1] > self.output_pane.maximumHeight():
                self._expanded_output_height = sizes[1]
            output = self.output_pane.maximumHeight()
        self.content_splitter.setSizes([total - output, output])

    # --- lifecycle ---

    def cancel_running_jobs(self) -> None:
        """Stop the jobs the panels started.

        Several of them run in a session of their own, which neither the closed window nor a Ctrl+C in the terminal
        reaches.
        """
        for panel in self.panels:
            panel.cancel_jobs()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        # an open prompt editor asks about its unsaved edits first; Cancel there keeps the window open
        if self.prompt_settings_dialog is not None and not self.prompt_settings_dialog.close():
            event.ignore()
            return
        for dialog in list(self.llm_dialogs.values()):
            if not dialog.close():
                event.ignore()
                return
        if self.apply_panel.is_writing() and dialogs.ask_yes_no(
            self,
            "Apply Suggestions",
            "The sources are being changed. Closing now may leave them half-changed (restorable at the next start). "
            "Wait for it to finish?",
        ):
            event.ignore()
            return
        if not self.autotuning_panel.confirm_close():
            event.ignore()
            return
        self._closing = True
        self._status_timer.stop()
        self.cancel_running_jobs()
        super().closeEvent(event)
