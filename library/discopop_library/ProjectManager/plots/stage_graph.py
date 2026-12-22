# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The stages of an autotuner run and the states of their jobs, built from its progress events.

The autotuner reports ``stage_started`` when it enters a stage, ``job_state`` whenever a job of it changes its state and
``stage_finished`` (``EmpiricalAutotuning/output/progress.py``). A stage appears here when it is entered: the later ones
do not exist before, as the search decides on them from the results. Free of any GUI toolkit; drawn by
``qt_gui/stage_graph_view.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from discopop_library.ProjectManager.plots import mode_style

STAGE_EVENTS = ("stage_started", "job_state", "stage_finished")

QUEUED = "queued"
# a job that had not ended when its stage was stopped
CANCELLED = "cancelled"
ACTIVE_STATES = ("preparing", "building", "running", "validating")

ACTIVE_COLOR = "#2563eb"
WAITING_COLOR = "#8b919b"

# color and symbol of each state; the symbol tells the states apart without the color
_STATE_STYLES: Dict[str, Tuple[str, str]] = {
    QUEUED: (WAITING_COLOR, "…"),
    **{state: (ACTIVE_COLOR, "▶") for state in ACTIVE_STATES},
    "valid": (mode_style.STATUS_COLORS["valid"], "✓"),
    "built": (mode_style.STATUS_COLORS["valid"], "✓"),
    "invalid": (mode_style.STATUS_COLORS["invalid"], "!"),
    "failed": (mode_style.STATUS_COLORS["failed"], "✗"),
    "not_applied": (mode_style.STATUS_COLORS["not_applied"], "○"),
    CANCELLED: (WAITING_COLOR, "■"),
}
_STATE_LABELS: Dict[str, str] = {
    "invalid": "invalid result",
    "not_applied": "not applied",
}


def state_color(state: str) -> str:
    return _STATE_STYLES.get(state, (WAITING_COLOR, "?"))[0]


def state_symbol(state: str) -> str:
    return _STATE_STYLES.get(state, (WAITING_COLOR, "?"))[1]


@dataclass
class StageJob:
    kind: str
    suggestions: List[int]
    state: str = QUEUED
    return_code: Optional[int] = None
    compilation_failed: bool = False
    runtime: Optional[float] = None
    speedup: Optional[float] = None
    # seconds since the start of the tuner
    started: Optional[float] = None
    ended: Optional[float] = None

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def finished(self) -> bool:
        return self.state != QUEUED and not self.active

    def title(self) -> str:
        return ", ".join(str(s) for s in self.suggestions) or "reference"

    def outcome(self) -> str:
        """The second line of the job's tile: its speedup or runtime if it has a valid one, else its state."""
        if self.state == "valid" and self.speedup is not None:
            return f"{self.speedup:.2f}x"
        if self.state == "valid" and self.runtime is not None:
            return f"{self.runtime:.3g} s"
        return self.state_label()

    def state_label(self) -> str:
        if self.state == "failed":
            return "build failed" if self.compilation_failed else "run failed"
        return _STATE_LABELS.get(self.state, self.state)

    def details(self) -> str:
        """One line with everything known about the job."""
        parts = ["Suggestions " + self.title() if self.suggestions else "Reference (no suggestions)"]
        parts.append(self.state_label())
        if self.runtime is not None:
            parts.append(f"runtime {self.runtime:.4g} s")
        if self.speedup is not None:
            parts.append(f"speedup {self.speedup:.2f}x")
        if self.return_code and not self.compilation_failed:
            parts.append(f"return code {self.return_code}")
        if self.started is not None and self.ended is not None:
            parts.append(f"took {format_duration(self.ended - self.started)} in total")
        return " • ".join(parts)


@dataclass
class SearchStage:
    number: int
    name: str
    jobs: List[StageJob]
    started: float = 0.0
    ended: Optional[float] = None
    cancelled: bool = False

    def title(self) -> str:
        return f"{self.number}  {self.name}"

    def summary(self) -> str:
        text = f"{sum(job.finished and job.state != CANCELLED for job in self.jobs)} / {len(self.jobs)}"
        if self.ended is not None:
            text += " • " + format_duration(self.ended - self.started)
        if self.cancelled:
            text += " • stopped"
        return text


@dataclass
class StageGraphModel:
    """The stages of one autotuner run in the order in which they were entered: each depends on the one before."""

    stages: List[SearchStage] = field(default_factory=list)
    # the suggestions of the final result, once it is known
    result: Optional[List[int]] = None

    @classmethod
    def from_events(cls, events: Sequence[Dict[str, Any]]) -> StageGraphModel:
        """The graph of a run that has ended."""
        model = cls()
        for event in events:
            model.ingest(event)
        model.finish()
        return model

    def ingest(self, event: Dict[str, Any]) -> None:
        """Take one progress event; those that do not concern the stages are skipped."""
        kind = event.get("event")
        if kind == "stage_started":
            jobs = [
                StageJob(str(job.get("kind", "")), [int(s) for s in job.get("suggestions") or []])
                for job in event.get("jobs") or []
            ]
            self.stages.append(
                SearchStage(int(event["stage"]), str(event.get("name", "")), jobs, float(event.get("t", 0.0)))
            )
        elif kind == "job_state":
            stage = self.stage(event.get("stage"))
            index = int(event.get("job", -1))
            if stage is not None and 0 <= index < len(stage.jobs):
                self._job_state(stage.jobs[index], event)
        elif kind == "stage_finished":
            stage = self.stage(event.get("stage"))
            if stage is not None:
                self._end(stage, float(event.get("t", stage.started)), bool(event.get("cancelled")))
        elif kind == "result":
            self.result = [int(s) for s in event.get("suggestions") or []]

    @staticmethod
    def _job_state(job: StageJob, event: Dict[str, Any]) -> None:
        job.state = str(event.get("state", job.state))
        if job.started is None:
            job.started = event.get("t")
        if job.finished:
            job.ended = event.get("t")
            job.return_code = event.get("return_code")
            job.compilation_failed = bool(event.get("compilation_failed"))
            job.runtime = event.get("runtime")
            job.speedup = event.get("speedup")

    @staticmethod
    def _end(stage: SearchStage, time: Optional[float], cancelled: bool) -> None:
        stage.ended = time
        stage.cancelled = cancelled
        for job in stage.jobs:
            if not job.finished:
                job.state = CANCELLED

    def finish(self) -> None:
        """The tuner has ended: a stage it did not finish (it was killed) counts as stopped."""
        for stage in self.stages:
            if stage.ended is None and not stage.cancelled:
                self._end(stage, None, True)

    def stage(self, number: Any) -> Optional[SearchStage]:
        return next((stage for stage in self.stages if stage.number == number), None)

    def is_result(self, job: StageJob) -> bool:
        """Whether ``job`` measured the combination the search ended with."""
        return bool(self.result) and job.state == "valid" and sorted(job.suggestions) == sorted(self.result or [])


def grid_columns(jobs: int, rows: int, maximum: int = 10) -> int:
    """How many columns the tiles of a stage need to fit into ``rows`` rows; at most ``maximum`` (then the stage gets
    more rows)."""
    return min(maximum, max(1, -(-jobs // max(1, rows))))


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{rest:02d} h" if hours else f"{minutes}:{rest:02d} min"
