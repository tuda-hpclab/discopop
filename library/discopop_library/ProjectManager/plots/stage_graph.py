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
do not exist before, as the search decides on them from the results. A search that tries one candidate after the other
enters a stage with a single job for each; such a chain is one :class:`StageBox`. Free of any GUI toolkit; drawn by
``qt_gui/stage_graph_view.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from discopop_library.ProjectManager.plots import mode_style

STAGE_EVENTS = ("stage_started", "job_state", "packages", "stage_finished")

QUEUED = "queued"
# a job that had not ended when its stage was stopped
CANCELLED = "cancelled"
# "waiting": built, until nothing else is built or run
ACTIVE_STATES = ("preparing", "building", "waiting", "running", "validating")

ACTIVE_COLOR = "#2563eb"
WAITING_COLOR = "#8b919b"

# color and symbol of each state; the symbol tells the states apart without the color
_STATE_STYLES: Dict[str, Tuple[str, str]] = {
    QUEUED: (WAITING_COLOR, "…"),
    **{state: (ACTIVE_COLOR, "▶") for state in ACTIVE_STATES},
    "waiting": (ACTIVE_COLOR, "…"),
    "valid": (mode_style.STATUS_COLORS["valid"], "✓"),
    "built": (mode_style.STATUS_COLORS["valid"], "✓"),
    "invalid": (mode_style.STATUS_COLORS["invalid"], "!"),
    "failed": (mode_style.STATUS_COLORS["failed"], "✗"),
    "not_applied": (mode_style.STATUS_COLORS["not_applied"], "○"),
    # ended by a limit of the search, which says nothing about the candidate
    "slow": (WAITING_COLOR, "▾"),
    "budget": (WAITING_COLOR, "■"),
    "lost": (WAITING_COLOR, "?"),
    CANCELLED: (WAITING_COLOR, "■"),
}
_STATE_LABELS: Dict[str, str] = {
    "invalid": "invalid result",
    "not_applied": "not applied",
    "slow": "too slow",
    "budget": "out of time",
    "waiting": "built, waiting",
    "lost": "no result",
}


def state_color(state: str) -> str:
    return _STATE_STYLES.get(state, (WAITING_COLOR, "?"))[0]


def state_symbol(state: str) -> str:
    return _STATE_STYLES.get(state, (WAITING_COLOR, "?"))[1]


@dataclass
class StageJob:
    kind: str
    suggestions: List[int]
    # what the job uses instead of the configuration and the settings file of the search
    configuration: Optional[str] = None
    settings: Optional[str] = None
    state: str = QUEUED
    return_code: Optional[int] = None
    compilation_failed: bool = False
    runtime: Optional[float] = None
    speedup: Optional[float] = None
    # seconds since the start of the tuner
    started: Optional[float] = None
    ended: Optional[float] = None
    # the computer that executed it, if it was another one
    host: Optional[str] = None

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
        if self.kind == "check":
            return self.state_label()
        if self.state == "valid" and self.speedup is not None:
            return f"{self.speedup:.2f}x"
        if self.state == "valid" and self.runtime is not None:
            return f"{self.runtime:.3g} s"
        return self.state_label()

    def state_label(self) -> str:
        if self.state == "failed":
            return "build failed" if self.compilation_failed else "run failed"
        if self.state == "valid" and self.kind == "check":
            return "correct"
        return _STATE_LABELS.get(self.state, self.state)

    def details(self) -> str:
        """One line with everything known about the job."""
        parts = ["Suggestions " + self.title() if self.suggestions else "Reference (no suggestions)"]
        parts.append(self.state_label())
        if self.configuration is not None:
            parts.append("configuration " + self.configuration)
        if self.settings is not None:
            parts.append("built with " + self.settings)
        if self.runtime is not None:
            # a run that was stopped would have taken longer
            stopped = "more than " if self.state in ("slow", "budget") else ""
            parts.append(f"runtime {stopped}{self.runtime:.4g} s")
        if self.speedup is not None and self.state == "valid":
            parts.append(f"speedup {self.speedup:.2f}x")
        if self.return_code and self.state == "failed" and not self.compilation_failed:
            parts.append(f"return code {self.return_code}")
        if self.host is not None:
            parts.append("on " + self.host)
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
    # what Slurm does with its packages
    queue: str = ""

    def continues(self, other: SearchStage) -> bool:
        """Whether this stage is the next step of the chain ``other`` belongs to."""
        return len(self.jobs) == len(other.jobs) == 1 and self.name == other.name


def _queue_text(event: Dict[str, Any]) -> str:
    """The event ``packages`` in words, e.g. "Slurm builds: 2 running, 1 waiting"."""
    counts = [f"{event[key]} {key}" for key in ("running", "waiting") if event.get(key)]
    phase = "builds" if event.get("phase") == "build" else "runs"
    return f"Slurm {phase}: " + ", ".join(counts) if counts else ""


@dataclass
class StageBox:
    """What is drawn as one box: a stage, whose jobs are independent of each other, or a chain of stages with one job
    each, which run one after the other."""

    stages: List[SearchStage]

    @property
    def chain(self) -> bool:
        return len(self.stages) > 1

    @property
    def running(self) -> bool:
        return self.stages[-1].ended is None and not self.stages[-1].cancelled

    def title(self) -> str:
        first, last = self.stages[0].number, self.stages[-1].number
        return (f"{first} - {last}" if self.chain else str(first)) + "  " + self.stages[0].name

    def summary(self) -> str:
        last = self.stages[-1]
        jobs = [job for stage in self.stages for job in stage.jobs]
        if self.chain:
            text = f"{len(jobs)} steps"
        else:
            text = f"{sum(job.finished and job.state != CANCELLED for job in jobs)} / {len(jobs)}"
        if last.ended is not None:
            text += " • " + format_duration(last.ended - self.stages[0].started)
        if last.cancelled:
            text += " • stopped"
        if self.running and last.queue:
            text += " • " + last.queue
        return text


@dataclass
class StageGraphModel:
    """The stages of one autotuner run in the order in which they were entered: each depends on the one before."""

    stages: List[SearchStage] = field(default_factory=list)
    # the same stages, as they are drawn
    boxes: List[StageBox] = field(default_factory=list)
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
                StageJob(
                    str(job.get("kind", "")),
                    [int(s) for s in job.get("suggestions") or []],
                    job.get("configuration"),
                    job.get("settings"),
                )
                for job in event.get("jobs") or []
            ]
            stage = SearchStage(int(event["stage"]), str(event.get("name", "")), jobs, float(event.get("t", 0.0)))
            if self.stages and stage.continues(self.stages[-1]):
                self.boxes[-1].stages.append(stage)
            else:
                self.boxes.append(StageBox([stage]))
            self.stages.append(stage)
        elif kind == "job_state":
            entered = self.stage(event.get("stage"))
            index = int(event.get("job", -1))
            if entered is not None and 0 <= index < len(entered.jobs):
                self._job_state(entered.jobs[index], event)
        elif kind == "packages":
            entered = self.stage(event.get("stage"))
            if entered is not None:
                entered.queue = _queue_text(event)
        elif kind == "stage_finished":
            entered = self.stage(event.get("stage"))
            if entered is not None:
                self._end(entered, float(event.get("t", entered.started)), bool(event.get("cancelled")))
        elif kind == "result":
            self.result = [int(s) for s in event.get("suggestions") or []]

    @staticmethod
    def _job_state(job: StageJob, event: Dict[str, Any]) -> None:
        job.state = str(event.get("state", job.state))
        if job.started is None:
            job.started = event.get("t")
        if job.finished:
            job.ended = event.get("t")
            job.host = event.get("host")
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
        measured = job.kind == "measure" and job.configuration is None and job.settings is None
        return (
            bool(self.result)
            and measured
            and job.state == "valid"
            and sorted(job.suggestions) == sorted(self.result or [])
        )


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
