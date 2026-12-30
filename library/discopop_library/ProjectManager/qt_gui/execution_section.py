# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Where the autotuner executes its candidates: on this computer, as jobs of its Slurm (``--executor slurm``), or on a
cluster that is reached via SSH (``--executor cluster``).

*Slurm* can only be selected once it was found to be accessible, which is checked in the background; a cluster always,
as logging in may take a second factor. The selection is remembered between starts, as it belongs to the computer and
not to a project. The header of the job files is in files of its own (``slurm_header.py``), which the command line uses
as well.
"""

import os
from typing import Any, Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QCheckBox, QComboBox, QLabel, QRadioButton, QSpinBox, QWidget

from discopop_library.Cluster.settings import ClusterError, cluster_directory, cluster_names, load_cluster
from discopop_library.EmpiricalAutotuning.ArgumentClasses import DEFAULT_MAX_PACKAGES, DEFAULT_MAX_PARALLEL
from discopop_library.EmpiricalAutotuning.slurm import SlurmStatus, slurm_status
from discopop_library.EmpiricalAutotuning.slurm_header import SlurmHeader, load_header, read_header, summary
from discopop_library.ProjectManager.qt_gui import dialogs, preferences, widgets
from discopop_library.ProjectManager.qt_gui.cluster_connection import ClusterConnection
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.qt_gui.slurm_header_dialog import SlurmHeaderDialog
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished
from discopop_library.ProjectManager.services.requests import SlurmRequest

LOCAL, SLURM, CLUSTER = "local", "slurm", "cluster"

FOUND_HINT = "Slurm was found: the candidates can run as jobs of the cluster, several at a time."
CHAIN_HINT = (
    "This search tries one candidate after the other, and each waits in the queue. Algorithms 0 and 3 profit from the "
    "cluster; for the others, submit the whole tuner as one Slurm job (discopop_auto_tuner in a batch script)."
)
CLUSTER_CHAIN_HINT = (
    "This search tries one candidate after the other, and each waits in the queue. Algorithms 0 and 3 profit from the "
    "cluster."
)
CLUSTER_HINT = "The project is copied to the cluster, which builds and runs the candidates. Set the number of threads."
NO_CLUSTER_HINT = "No cluster is set up yet."
FALLBACK_HINT = "Slurm was selected, but is not accessible, so the candidates run on this computer. "
CHECKING = "Looking for Slurm..."


class ExecutionSection(widgets.FormSection):
    # another place was selected
    changed = Signal()

    def __init__(
        self,
        project_dir: str,
        parent: Optional[QWidget] = None,
        open_clusters: Callable[[], object] = lambda: None,
    ) -> None:
        """``open_clusters`` shows the settings of the clusters, see :meth:`reload_clusters`."""
        super().__init__("Execution", parent)
        self._project_dir = project_dir
        self._open_clusters = open_clusters
        self.header_dialog: Optional[SlurmHeaderDialog] = None
        stored = preferences.autotuning_execution()
        # the place the user chose: Slurm is selected again as soon as it is known to be accessible
        self._wanted = str(stored.get("place") or (SLURM if stored.get("selected") else LOCAL))
        self._status: Optional[SlurmStatus] = None
        self._independent = True
        self._search = True

        self.local_radio = QRadioButton("This computer")
        self.slurm_radio = QRadioButton("Slurm")
        self.cluster_radio = QRadioButton("Cluster (SSH)")
        self.cluster_radio.setToolTip("A Slurm cluster this computer reaches via SSH.")
        (self.cluster_radio if self._wanted == CLUSTER else self.local_radio).setChecked(True)
        self.slurm_radio.setEnabled(False)
        self.slurm_radio.setToolTip(CHECKING)
        place = QButtonGroup(self)
        place.addButton(self.local_radio)
        place.addButton(self.slurm_radio)
        place.addButton(self.cluster_radio)
        self.add_row("Run on:", widgets.hbox(self.local_radio, self.slurm_radio, self.cluster_radio, None, spacing=20))
        self.cluster_combo = QComboBox()
        self.cluster_combo.setMinimumWidth(110)
        self.clusters_button = widgets.create_button("Edit\u2026", lambda: self._show_clusters())
        self.cluster_row = widgets.hbox(self.cluster_combo, self.clusters_button, None, spacing=10)
        self.add_row("Cluster:", self.cluster_row)
        self.connection = ClusterConnection()
        self.add_row("Connection:", self.connection)
        self.hint: QLabel = widgets.caption_label("")
        self.add_widget(self.hint)

        self.local_workers = self._number(stored.get("local_workers"), 1, 1, max(os.cpu_count() or 1, 1))
        self.local_workers.setToolTip(
            "Needs a build tree per parallel build (deleted at the end) and the memory of that many compilations. "
            "Little gain if compile.sh already uses all cores."
        )
        self.add_row(
            "Parallel builds:",
            self.local_workers,
            "Candidates built at the same time, for algorithms 0 and 3.",
        )

        self.jobs_radio = QRadioButton("at most")
        self.candidates_radio = QRadioButton("candidates per job:")
        division = QButtonGroup(self)
        division.addButton(self.jobs_radio)
        division.addButton(self.candidates_radio)
        self.max_jobs = self._number(stored.get("max_packages"), DEFAULT_MAX_PACKAGES, 1)
        self.candidates = self._number(stored.get("jobs_per_package"), 4, 1)
        self.max_parallel = self._number(stored.get("max_parallel"), DEFAULT_MAX_PARALLEL, 0)
        self.max_parallel.setSpecialValueText("all")
        (self.candidates_radio if stored.get("by_candidates") else self.jobs_radio).setChecked(True)
        self.jobs_row = widgets.hbox(self.jobs_radio, self.max_jobs, QLabel("per stage"), None)
        self.add_row("Slurm jobs:", self.jobs_row)
        self.candidates_row = widgets.hbox(self.candidates_radio, self.candidates, None)
        self.add_row("", self.candidates_row, "The candidates of a job run one after the other, alone on its node.")
        self.add_row("Running at once:", self.max_parallel)
        self.header_label = QLabel()
        # a long name of a partition must not widen the settings
        self.header_label.setWordWrap(True)
        self.header_label.setMinimumWidth(1)
        self.header_button = widgets.create_button("Edit\u2026", self.edit_header)
        self.header_row = widgets.hbox(self.header_label, self.header_button, spacing=10)
        self.header_row.setStretch(0, 1)
        self.add_row(
            "Job file header:", self.header_row, "What the cluster asks for: account, partition, time limit, modules."
        )
        self.shared_builds = QCheckBox("Build on shared nodes")
        self.shared_builds.setChecked(bool(stored.get("shared_builds", True)))
        self.add_row(
            "Builds:",
            self.shared_builds,
            "In Slurm jobs of their own, so that only the runs reserve whole nodes. Off: right before the run, in a "
            "reused build tree.",
        )

        for radio in (self.local_radio, self.slurm_radio, self.cluster_radio):
            radio.toggled.connect(lambda checked: self._selection_changed() if checked else None)
            radio.clicked.connect(lambda _checked: self._place_chosen())
        self.jobs_radio.toggled.connect(lambda _checked: self._update())
        self._chosen_cluster = str(stored.get("cluster") or "")
        self.cluster_combo.currentTextChanged.connect(lambda _name: self._cluster_changed())
        self.cluster_combo.activated.connect(lambda _index: self._cluster_chosen())
        self.reload_clusters()
        self._update()
        start_work(self, lambda _context: slurm_status(), self._on_status)

    @staticmethod
    def _number(stored: Any, default: int, minimum: int, maximum: int = 999) -> QSpinBox:
        number = QSpinBox()
        number.setRange(minimum, maximum)
        number.setValue(stored if isinstance(stored, int) else default)
        return number

    @property
    def place(self) -> str:
        if self.cluster_radio.isChecked():
            return CLUSTER
        return SLURM if self.slurm_radio.isChecked() else LOCAL

    @property
    def selected(self) -> bool:
        """Whether the candidates run as Slurm jobs, here or on a cluster."""
        return self.place != LOCAL

    @property
    def cluster(self) -> str:
        """The cluster the next run uses; empty: none."""
        return self.cluster_combo.currentText() if self.place == CLUSTER else ""

    def reload_clusters(self) -> None:
        """The clusters or their settings changed."""
        names = cluster_names()
        self.cluster_combo.blockSignals(True)
        self.cluster_combo.clear()
        self.cluster_combo.addItems(names)
        if self._chosen_cluster in names:
            self.cluster_combo.setCurrentText(self._chosen_cluster)
        self.cluster_combo.blockSignals(False)
        self._cluster_changed()

    def _show_clusters(self) -> None:
        self._open_clusters()

    def _cluster_chosen(self) -> None:
        self._chosen_cluster = self.cluster_combo.currentText()
        self._store()

    def _cluster_changed(self) -> None:
        self.connection.set_cluster(self.cluster_combo.currentText())
        self._show_header()
        self._update()

    def _on_status(self, event: WorkEvent) -> None:
        if isinstance(event, WorkFinished):
            self.show_status(event.result if event.error is None else SlurmStatus(False, event.error))

    def show_status(self, status: SlurmStatus) -> None:
        self._status = status
        self.slurm_radio.setEnabled(status.available)
        self.slurm_radio.setToolTip(status.text)
        if status.available and self._wanted == SLURM:
            self.slurm_radio.setChecked(True)
        self._update()

    def set_independent_candidates(self, independent: bool) -> None:
        """Whether the selected search tries candidates that do not depend on each other."""
        self._independent = independent
        self._update()

    def set_search(self, search: bool) -> None:
        """Whether a search is set up: a single combination has no candidates to be built or run in parallel."""
        self._search = search
        self._update()

    def edit_header(self) -> None:
        try:
            cluster = load_cluster(self.cluster) if self.cluster else None
        except ClusterError as error:
            dialogs.show_error(self, "Job file header", str(error))
            return
        dialog = SlurmHeaderDialog(self._project_dir, self.shared_builds.isChecked(), self, cluster)
        dialog.saved.connect(self._show_header)
        dialog.finished.connect(lambda _result: dialog.deleteLater())
        self.header_dialog = dialog
        dialog.open()

    def _show_header(self) -> None:
        try:
            if self.place == CLUSTER:
                header, source = read_header(cluster_directory(self.cluster)) or SlurmHeader(), self.cluster
                source = "" if header.empty else source
            else:
                header, source = load_header(self._project_dir)
            text = summary(header) + " (" + source + ")" if source else "none"
        except (OSError, ValueError) as error:
            text = "cannot be read: " + str(error)
        self.header_label.setText(text)
        self.header_label.setToolTip(text)

    def _selection_changed(self) -> None:
        self._show_header()
        self._update()
        self.changed.emit()

    def _place_chosen(self) -> None:
        self._wanted = self.place
        self._store()
        self._update()

    def _update(self) -> None:
        self.set_row_visible(self.local_workers, self._search and not self.selected)
        self.local_workers.setEnabled(self._independent)
        for row in (self.jobs_row, self.candidates_row):
            self.set_row_visible(row, self._search and self.selected)
        self.set_row_visible(self.header_row, self.selected)
        self.set_row_visible(self.shared_builds, self.selected)
        remote = self.place == CLUSTER
        self.set_row_visible(self.cluster_row, remote)
        self.set_row_visible(self.connection, remote and bool(self.cluster))
        self.header_button.setEnabled(not remote or bool(self.cluster))
        self.clusters_button.setText("Edit\u2026" if self.cluster_combo.count() else "Set up a cluster\u2026")
        self.cluster_combo.setVisible(remote and self.cluster_combo.count() > 0)
        by_jobs = self.jobs_radio.isChecked()
        self.set_row_visible(self.max_parallel, self._search and self.selected and not by_jobs)
        self.max_jobs.setEnabled(by_jobs)
        self.candidates.setEnabled(not by_jobs)

        text = ""
        if remote:
            text = CLUSTER_HINT if self._independent or not self._search else CLUSTER_CHAIN_HINT
            text = text if self.cluster else NO_CLUSTER_HINT
        elif self.selected:
            text = "" if self._independent or not self._search else CHAIN_HINT
        elif self._status is not None and self._status.available:
            text = FOUND_HINT
        elif self._status is not None and self._wanted == SLURM:
            text = FALLBACK_HINT + self._status.text
        elif self._status is not None and self._status.installed:
            text = self._status.text
        self.hint.setText(text)
        self.hint.setVisible(bool(text))

    def _store(self) -> None:
        preferences.set_autotuning_execution(
            {
                "place": self._wanted,
                "cluster": self._chosen_cluster or self.cluster_combo.currentText(),
                "local_workers": self.local_workers.value(),
                "by_candidates": self.candidates_radio.isChecked(),
                "max_packages": self.max_jobs.value(),
                "jobs_per_package": self.candidates.value(),
                "max_parallel": self.max_parallel.value(),
                "shared_builds": self.shared_builds.isChecked(),
            }
        )

    def parallel_builds(self) -> int:
        """How many candidates the next run builds at the same time on this computer."""
        return self.local_workers.value() if not self.selected and self._independent else 1

    def request(self) -> Optional[SlurmRequest]:
        """The options of the next run, which are remembered; None: on this computer. For a cluster, one has to be
        selected."""
        self._store()
        if not self.selected:
            return None
        by_candidates = self.candidates_radio.isChecked()
        return SlurmRequest(
            max_packages=self.max_jobs.value(),
            jobs_per_package=self.candidates.value() if by_candidates else None,
            max_parallel=self.max_parallel.value(),
            shared_builds=self.shared_builds.isChecked(),
            cluster=self.cluster,
        )
