# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Where the autotuner executes its candidates: on this computer or as jobs of a Slurm cluster (``--executor slurm``).

*Slurm cluster* can only be selected once Slurm was found to be accessible, which is checked in the background. The
selection is remembered between starts, as it belongs to the computer and not to a project. The header of the job files
is in files of its own (``slurm_header.py``), which the command line uses as well.
"""

import os
from typing import Any, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QCheckBox, QLabel, QRadioButton, QSpinBox, QWidget

from discopop_library.EmpiricalAutotuning.ArgumentClasses import DEFAULT_MAX_PACKAGES, DEFAULT_MAX_PARALLEL
from discopop_library.EmpiricalAutotuning.slurm import SlurmStatus, slurm_status
from discopop_library.EmpiricalAutotuning.slurm_header import load_header, summary
from discopop_library.ProjectManager.qt_gui import preferences, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.qt_gui.slurm_header_dialog import SlurmHeaderDialog
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished
from discopop_library.ProjectManager.services.requests import SlurmRequest

FOUND_HINT = "Slurm was found: the candidates can run as jobs of the cluster, several at a time."
CHAIN_HINT = (
    "This search tries one candidate after the other, and each waits in the queue. Algorithms 0 and 3 profit from the "
    "cluster; for the others, submit the whole tuner as one Slurm job (discopop_auto_tuner in a batch script)."
)
FALLBACK_HINT = "Slurm was selected, but is not accessible, so the candidates run on this computer. "
CHECKING = "Looking for Slurm..."


class ExecutionSection(widgets.FormSection):
    # another place was selected
    changed = Signal()

    def __init__(self, project_dir: str, parent: Optional[QWidget] = None) -> None:
        super().__init__("Execution", parent)
        self._project_dir = project_dir
        self.header_dialog: Optional[SlurmHeaderDialog] = None
        stored = preferences.autotuning_execution()
        # select Slurm again as soon as it is known to be accessible
        self._wanted = bool(stored.get("selected"))
        self._status: Optional[SlurmStatus] = None
        self._independent = True

        self.local_radio = QRadioButton("This computer")
        self.slurm_radio = QRadioButton("Slurm cluster")
        self.local_radio.setChecked(True)
        self.slurm_radio.setEnabled(False)
        self.slurm_radio.setToolTip(CHECKING)
        place = QButtonGroup(self)
        place.addButton(self.local_radio)
        place.addButton(self.slurm_radio)
        self.add_row("Run on:", widgets.hbox(self.local_radio, self.slurm_radio, None, spacing=20))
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

        self.slurm_radio.toggled.connect(lambda _checked: self._selection_changed())
        self.slurm_radio.clicked.connect(lambda _checked: self._place_chosen())
        self.local_radio.clicked.connect(lambda _checked: self._place_chosen())
        self.jobs_radio.toggled.connect(lambda _checked: self._update())
        self._show_header()
        self._update()
        start_work(self, lambda _context: slurm_status(), self._on_status)

    @staticmethod
    def _number(stored: Any, default: int, minimum: int, maximum: int = 999) -> QSpinBox:
        number = QSpinBox()
        number.setRange(minimum, maximum)
        number.setValue(stored if isinstance(stored, int) else default)
        return number

    @property
    def selected(self) -> bool:
        return self.slurm_radio.isChecked()

    def _on_status(self, event: WorkEvent) -> None:
        if isinstance(event, WorkFinished):
            self.show_status(event.result if event.error is None else SlurmStatus(False, event.error))

    def show_status(self, status: SlurmStatus) -> None:
        self._status = status
        self.slurm_radio.setEnabled(status.available)
        self.slurm_radio.setToolTip(status.text)
        if status.available and self._wanted:
            self.slurm_radio.setChecked(True)
        self._update()

    def set_independent_candidates(self, independent: bool) -> None:
        """Whether the selected search tries candidates that do not depend on each other."""
        self._independent = independent
        self._update()

    def edit_header(self) -> None:
        dialog = SlurmHeaderDialog(self._project_dir, self.shared_builds.isChecked(), self)
        dialog.saved.connect(self._show_header)
        dialog.finished.connect(lambda _result: dialog.deleteLater())
        self.header_dialog = dialog
        dialog.open()

    def _show_header(self) -> None:
        try:
            header, source = load_header(self._project_dir)
            text = summary(header) + " (" + source + ")" if source else "none"
        except (OSError, ValueError) as error:
            text = "cannot be read: " + str(error)
        self.header_label.setText(text)
        self.header_label.setToolTip(text)

    def _selection_changed(self) -> None:
        self._update()
        self.changed.emit()

    def _place_chosen(self) -> None:
        self._wanted = self.selected
        self._store()
        self._update()

    def _update(self) -> None:
        self.set_row_visible(self.local_workers, not self.selected)
        self.local_workers.setEnabled(self._independent)
        for row in (
            self.jobs_row,
            self.candidates_row,
            self.header_row,
            self.shared_builds,
        ):
            self.set_row_visible(row, self.selected)
        by_jobs = self.jobs_radio.isChecked()
        self.set_row_visible(self.max_parallel, self.selected and not by_jobs)
        self.max_jobs.setEnabled(by_jobs)
        self.candidates.setEnabled(not by_jobs)

        text = ""
        if self.selected:
            text = "" if self._independent else CHAIN_HINT
        elif self._status is not None and self._status.available:
            text = FOUND_HINT
        elif self._status is not None and self._wanted:
            text = FALLBACK_HINT + self._status.text
        elif self._status is not None and self._status.installed:
            text = self._status.text
        self.hint.setText(text)
        self.hint.setVisible(bool(text))

    def _store(self) -> None:
        preferences.set_autotuning_execution(
            {
                "selected": self._wanted,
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
        """The options of the next run, which are remembered; None: on this computer."""
        self._store()
        if not self.selected:
            return None
        by_candidates = self.candidates_radio.isChecked()
        return SlurmRequest(
            max_packages=self.max_jobs.value(),
            jobs_per_package=self.candidates.value() if by_candidates else None,
            max_parallel=self.max_parallel.value(),
            shared_builds=self.shared_builds.isChecked(),
        )
