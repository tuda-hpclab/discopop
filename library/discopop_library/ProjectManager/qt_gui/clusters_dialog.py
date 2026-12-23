# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Settings > Clusters: the clusters DiscoPoP can use via SSH (``discopop_library.Cluster``), as ``discopop_cluster``
describes, checks and forgets them. They belong to the user, not to a project."""

import os
import queue
import sys
from typing import Callable, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QLineEdit, QListWidget, QSpinBox, QWidget

from discopop_library.Cluster.connection import change_cluster
from discopop_library.Cluster.settings import (
    CLEANUPS,
    DELETE_ALL,
    KEEP,
    KEEP_PROJECT,
    Cluster,
    ClusterError,
    cluster_names,
    delete_cluster,
    load_cluster,
    save_cluster,
)
from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.cluster_connection import ClusterConnection, log_in
from discopop_library.ProjectManager.qt_gui.job_adapter import QtJobAdapter
from discopop_library.ProjectManager.qt_gui.slurm_header_dialog import SlurmHeaderDialog
from discopop_library.ProjectManager.services import cluster_access
from discopop_library.ProjectManager.services.jobs import (
    CancelPolicy,
    JobEvent,
    JobFailedToStart,
    JobFinished,
    JobOutput,
    JobRunner,
    JobSpec,
)

NOTE = (
    "The project, the search and all LLM agents stay on this computer; a cluster only builds and runs the candidates "
    "of the autotuner. One login serves all requests; ssh asks for passwords and codes in a terminal, so DiscoPoP does "
    "not see them."
)
CLEANUP_TEXTS = {
    KEEP: "nothing (the next search is faster)",
    KEEP_PROJECT: "the build trees",
    DELETE_ALL: "everything",
}


class ClustersDialog(QDialog):
    # a cluster was added, changed or removed
    saved = Signal()

    def __init__(
        self, project_dir: str, in_use: Callable[[], str] = lambda: "", parent: Optional[QWidget] = None
    ) -> None:
        """``in_use`` names the cluster a search is running on, which is not changed meanwhile."""
        super().__init__(parent)
        self._project_dir = project_dir
        self._in_use = in_use
        self._job: Optional[JobRunner] = None
        # what is shown: a name in the list, or empty for a new cluster; and its settings, unless they are unreadable
        self._name = ""
        self._stored: Optional[Cluster] = None
        self.setWindowTitle("Clusters")
        self.setWindowFlag(Qt.WindowType.Window)
        self.resize(980, 760)

        self.listbox = QListWidget()
        self.listbox.setFixedWidth(190)
        self.new_button = widgets.create_button("New cluster", self._new)

        self.name = QLineEdit()
        self.name.setPlaceholderText("lab")
        self.host = QLineEdit()
        self.host.setPlaceholderText("user@login.example.org")
        self.directory = QLineEdit()
        self.directory.setPlaceholderText("/work/user/discopop")
        self.python = QLineEdit()
        self.setup = QLineEdit()
        self.setup.setPlaceholderText("module load python/3.12")
        self.ssh_options = QLineEdit()
        self.ssh_options.setPlaceholderText("-p 2222")
        self.cleanup = QComboBox()
        for key in CLEANUPS:
            self.cleanup.addItem(CLEANUP_TEXTS[key], key)
        self.idle_minutes = QSpinBox()
        self.idle_minutes.setRange(1, 24 * 60)
        self.idle_minutes.setSuffix(" min")
        self.form = widgets.FormSection("Settings")
        self.form.add_row("Name:", self.name, stretch_field=True)
        self.form.add_row("Login node:", self.host, "As for ssh, or a name of ~/.ssh/config.", stretch_field=True)
        self.form.add_row(
            "Directory:",
            self.directory,
            "For DiscoPoP's files. The nodes have to see it, which is not always so for the home directory.",
            stretch_field=True,
        )
        self.form.add_row("Python:", self.python, "3.11 or newer, on the cluster.", stretch_field=True)
        self.form.add_row("Setup:", self.setup, "Commands that make this Python available.", stretch_field=True)
        self.form.add_row("Options of ssh:", self.ssh_options, stretch_field=True)
        self.form.add_row("Delete after a search:", self.cleanup)
        self.form.add_row("Log out when unused for:", self.idle_minutes)

        self.save_button = widgets.primary_button("Save", self._save_clicked)
        self.header_button = widgets.create_button("Job file header\u2026", self.edit_header)
        self.menu_button = widgets.overflow_button(
            [
                ("Delete this project on the cluster\u2026", self.clean),
                ("Remove the cluster\u2026", self.remove),
            ]
        )
        self.message = widgets.error_label("")

        self.connection = ClusterConnection(log_out=True)
        self.check_button = widgets.RunStopButton("Check", self.check, self._stop)
        self.submit_check = QCheckBox("with a small Slurm job, to check the nodes as well")
        self.submit_check.setChecked(True)
        self.console = widgets.OutputConsole()
        self.close_button = widgets.create_button("Close", self.reject)
        buttons = [self.new_button, self.save_button, self.header_button, self.check_button, self.connection.button]
        for button in buttons:
            button.setAutoDefault(False)

        left = widgets.vbox(self.listbox, self.new_button)
        right = widgets.vbox(
            self.form,
            self.message,
            widgets.hbox(self.save_button, self.header_button, self.menu_button, None),
            widgets.divider(),
            widgets.hbox(self.check_button, self.submit_check, None, self.connection, spacing=10),
            self.console,
            spacing=10,
        )
        right.setStretchFactor(self.console, 1)
        content = widgets.hbox(left, right, spacing=14)
        content.setStretch(1, 1)
        layout = widgets.vbox(
            widgets.caption_label(NOTE), content, widgets.hbox(None, self.close_button), margins=12, spacing=10
        )
        layout.setStretch(1, 1)
        self.setLayout(layout)

        for edit in (self.name, self.host, self.directory, self.python, self.setup, self.ssh_options):
            edit.textChanged.connect(lambda _text: self._update())
        self.cleanup.currentIndexChanged.connect(lambda _index: self._update())
        self.idle_minutes.valueChanged.connect(lambda _value: self._update())
        self.listbox.currentTextChanged.connect(self._select)
        self._fill_list(cluster_names()[0] if cluster_names() else "")

    # ── what is shown ────────────────────────────────────────────────────────

    def cluster(self) -> Cluster:
        """As in the form."""
        return Cluster(
            name=self.name.text().strip(),
            host=self.host.text().strip(),
            directory=self.directory.text().strip().rstrip("/"),
            python=self.python.text().strip() or "python3",
            setup=self.setup.text().strip(),
            ssh_options=self.ssh_options.text().strip(),
            cleanup=self.cleanup.currentData(),
            idle_minutes=self.idle_minutes.value(),
        )

    @property
    def changed(self) -> bool:
        return self.cluster() != (self._stored or Cluster(self._name, "", ""))

    def _fill_list(self, name: str) -> None:
        self.listbox.blockSignals(True)
        self.listbox.clear()
        self.listbox.addItems(cluster_names())
        for item in self.listbox.findItems(name, Qt.MatchFlag.MatchExactly) if name else []:
            self.listbox.setCurrentItem(item)
        self.listbox.blockSignals(False)
        self._show(name)

    def _show(self, name: str) -> None:
        self._name, self._stored = name, None
        problem = ""
        if name:
            try:
                self._stored = load_cluster(name)
            except ClusterError as error:
                problem = str(error)
        cluster = self._stored or Cluster(name, "", "")
        for edit, text in (
            (self.name, cluster.name),
            (self.host, cluster.host),
            (self.directory, cluster.directory),
            (self.python, cluster.python),
            (self.setup, cluster.setup),
            (self.ssh_options, cluster.ssh_options),
        ):
            edit.setText(text)
        self.cleanup.setCurrentIndex(CLEANUPS.index(cluster.cleanup))
        self.idle_minutes.setValue(cluster.idle_minutes)
        # its header and its times are stored under this name
        self.name.setReadOnly(bool(name))
        self.connection.set_cluster(name if self._stored is not None else "")
        self.console.set_text("")
        self._update()
        if problem:
            self._say(problem)

    def _say(self, text: str) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def _update(self) -> None:
        idle = self._job is None
        used = bool(self._name) and self._name == self._in_use()
        self.form.setEnabled(idle and not used)
        self.listbox.setEnabled(idle)
        self.new_button.setEnabled(idle)
        self.save_button.setEnabled(idle and not used and self.changed)
        self.header_button.setEnabled(idle and self._stored is not None)
        self.menu_button.setEnabled(idle and not used and bool(self._name))
        self.check_button.setEnabled(self._stored is not None)
        self.connection.setEnabled(idle and not self.changed)
        self._say("A search is running on this cluster, so its settings cannot be changed." if used else "")

    # ── actions ──────────────────────────────────────────────────────────────

    def _select(self, name: str) -> None:
        if name == self._name:
            return
        if not self._keep_changes():
            self.listbox.blockSignals(True)
            for item in self.listbox.findItems(self._name, Qt.MatchFlag.MatchExactly):
                self.listbox.setCurrentItem(item)
            if not self._name:
                self.listbox.setCurrentRow(-1)
            self.listbox.blockSignals(False)
            return
        self._fill_list(name)

    def _new(self) -> None:
        if self._keep_changes():
            self._fill_list("")
            self.name.setFocus()

    def _keep_changes(self) -> bool:
        """Ask about unsaved changes; False: stay with them."""
        if not self.changed:
            return True
        answer = dialogs.ask_save_discard(self, "Unsaved changes", "The settings of the cluster have unsaved changes.")
        return answer == dialogs.DISCARD or (answer == dialogs.SAVE and self.save())

    def _save_clicked(self) -> None:
        self.save()

    def save(self) -> bool:
        cluster = self.cluster()
        try:
            if self._name and self._name == self._in_use():
                raise ClusterError("A search is running on this cluster.")
            if not self._name and cluster.name in cluster_names():
                raise ClusterError("There is a cluster " + cluster.name + " already.")
            if self._stored is None:
                save_cluster(cluster)
            else:
                change_cluster(self._stored, cluster)
        except (ClusterError, OSError) as error:
            self._say(str(error))
            return False
        self._fill_list(cluster.name)
        self.saved.emit()
        return True

    def edit_header(self) -> None:
        dialog = SlurmHeaderDialog(self._project_dir, True, self, self._stored)
        dialog.saved.connect(self.saved)
        dialog.finished.connect(lambda _result: dialog.deleteLater())
        dialog.open()

    def remove(self) -> None:
        name, readable = self._name, self._stored is not None
        # a search may have started since the dialog was opened
        if name == self._in_use():
            self._update()
            return
        text = "Its settings and the header of its job files are deleted here. Nothing on the cluster is deleted."
        if not dialogs.ask_yes_no(self, "Remove " + name + "?", text):
            return
        try:
            if readable:
                # before its settings are gone
                cluster_access.log_out(name)
            delete_cluster(name)
        except (ClusterError, OSError) as error:
            dialogs.show_error(self, "Remove " + name, str(error))
        names = cluster_names()
        self._fill_list(names[0] if names else "")
        self.saved.emit()

    def check(self) -> None:
        self._run(["check", self._name, *(["--submit"] if self.submit_check.isChecked() else [])])

    def clean(self) -> None:
        project = os.path.dirname(os.path.dirname(os.path.abspath(self._project_dir)))
        text = "The copy of " + project + " and its build trees on " + self._name + " are deleted. This project stays."
        if dialogs.ask_yes_no(self, "Delete the project on " + self._name + "?", text):
            self._run(["clean", self._name, "--project", project])

    def _run(self, arguments: List[str]) -> None:
        """Start ``discopop_cluster`` with ``arguments``, logged in."""
        if self.changed and not self.save():
            return
        self.console.set_text("")
        self.check_button.setEnabled(False)

        def start(connected: bool) -> None:
            self.connection.refresh()
            if not connected or not self.isVisible():
                self._update()
                return
            events: "queue.Queue[JobEvent]" = queue.Queue()
            command = [sys.executable, "-m", "discopop_library.Cluster", *arguments]
            # a test job is cancelled on the cluster then
            spec = JobSpec(command, os.getcwd(), CancelPolicy.SIGINT, new_session=True)
            self._job = JobRunner(spec, events)
            QtJobAdapter(self, events, self._on_event).start()
            self._job.start()
            self.check_button.set_running(True)
            self._update()

        log_in(self, self._name, start)

    def _on_event(self, event: JobEvent) -> None:
        if isinstance(event, JobOutput):
            self.console.append_text(event.line + "\n")
            return
        self._job = None
        if isinstance(event, JobFailedToStart):
            self.console.append_text(event.error + "\n")
        elif isinstance(event, JobFinished) and event.cancelled:
            self.console.append_text("Stopped.\n")
        elif isinstance(event, JobFinished):
            self.console.append_text("Done.\n" if event.returncode == 0 else "There is a problem, see above.\n")
        self.check_button.set_running(False)
        self._update()
        self.connection.refresh()

    def _stop(self) -> None:
        if self._job is not None:
            self._job.cancel()
            self.check_button.set_stopping()

    def reject(self) -> None:
        """Esc, Close and closing the window end here."""
        if not self._keep_changes():
            return
        self._stop()
        super().reject()
