# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Where the autotuner executes its candidates: on this computer or as jobs of a Slurm cluster (``--executor slurm``).

*Slurm cluster* can only be selected once Slurm was found to be accessible, which is checked in the background. The
selection and the options are remembered between starts, as they belong to the computer and not to a project.
"""

from typing import Any, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QCheckBox, QLabel, QLineEdit, QRadioButton, QSpinBox, QWidget

from discopop_library.EmpiricalAutotuning.ArgumentClasses import DEFAULT_MAX_PACKAGES, DEFAULT_MAX_PARALLEL
from discopop_library.EmpiricalAutotuning.slurm import DEFAULT_BUILD_CPUS, SlurmStatus, slurm_status
from discopop_library.ProjectManager.qt_gui import preferences, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.services.jobs import WorkEvent, WorkFinished
from discopop_library.ProjectManager.services.requests import SlurmRequest

FOUND_HINT = "Slurm was found: the candidates can run as jobs of the cluster, several at a time."
CHAIN_HINT = (
    "This search tries one candidate after the other, and each waits in the queue. Algorithms 0 and 3 profit from the "
    "cluster; for the others, submit the whole tuner as one Slurm job (discopop_auto_tuner in a batch script)."
)
FALLBACK_HINT = "Slurm was selected, but is not accessible, so the candidates run on this computer. "
CHECKING = "Looking for Slurm..."


class SlurmSection(widgets.FormSection):
    # another place was selected
    changed = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__("Execution", parent)
        stored = preferences.autotuning_slurm()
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
        self.options = QLineEdit(str(stored.get("options", "")))
        self.options.setPlaceholderText("-p partition -t 1:00:00")
        self.add_row(
            "Options:",
            self.options,
            "Passed to sbatch. The time limit is for all candidates of a job.",
            stretch_field=True,
        )
        self.shared_builds = QCheckBox("Build on shared nodes")
        self.shared_builds.setChecked(bool(stored.get("shared_builds", True)))
        self.add_row(
            "Builds:",
            self.shared_builds,
            "In Slurm jobs of their own, so that only the runs reserve whole nodes. Off: right before the run, in a "
            "reused build tree.",
        )
        self.build_options = QLineEdit(str(stored.get("build_options", "")))
        self.build_options.setPlaceholderText("--cpus-per-task=" + str(DEFAULT_BUILD_CPUS))
        self.add_row(
            "Build options:", self.build_options, "Further options for the jobs that build.", stretch_field=True
        )

        self.slurm_radio.toggled.connect(lambda _checked: self._selection_changed())
        self.slurm_radio.clicked.connect(lambda _checked: self._store())
        self.local_radio.clicked.connect(lambda _checked: self._store())
        self.jobs_radio.toggled.connect(lambda _checked: self._update())
        self.shared_builds.toggled.connect(lambda _checked: self._update())
        self._update()
        start_work(self, lambda _context: slurm_status(), self._on_status)

    @staticmethod
    def _number(stored: Any, default: int, minimum: int) -> QSpinBox:
        number = QSpinBox()
        number.setRange(minimum, 999)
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

    def _selection_changed(self) -> None:
        self._update()
        self.changed.emit()

    def _update(self) -> None:
        for row in (
            self.jobs_row,
            self.candidates_row,
            self.options,
            self.shared_builds,
            self.build_options,
        ):
            self.set_row_visible(row, self.selected)
        by_jobs = self.jobs_radio.isChecked()
        self.set_row_visible(self.max_parallel, self.selected and not by_jobs)
        self.max_jobs.setEnabled(by_jobs)
        self.candidates.setEnabled(not by_jobs)
        self.build_options.setEnabled(self.shared_builds.isChecked())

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
        self._wanted = self.selected
        preferences.set_autotuning_slurm(
            {
                "selected": self.selected,
                "by_candidates": self.candidates_radio.isChecked(),
                "max_packages": self.max_jobs.value(),
                "jobs_per_package": self.candidates.value(),
                "max_parallel": self.max_parallel.value(),
                "options": self.options.text().strip(),
                "shared_builds": self.shared_builds.isChecked(),
                "build_options": self.build_options.text().strip(),
            }
        )
        self._update()

    def request(self) -> Optional[SlurmRequest]:
        """The options of the next run, which are remembered; None: on this computer."""
        if not self.selected:
            return None
        self._store()
        by_candidates = self.candidates_radio.isChecked()
        return SlurmRequest(
            max_packages=self.max_jobs.value(),
            jobs_per_package=self.candidates.value() if by_candidates else None,
            max_parallel=self.max_parallel.value(),
            options=self.options.text().strip(),
            shared_builds=self.shared_builds.isChecked(),
            build_options=self.build_options.text().strip() if self.shared_builds.isChecked() else "",
        )
