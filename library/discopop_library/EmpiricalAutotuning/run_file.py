# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The record of a search, from which it can be resumed (design/autotuner_resume.md).

``.discopop/auto_tuner/run.jsonl`` holds one JSON object per line, appended when it happens:

- ``run``: the arguments and what the search depends on (:func:`inputs_of`)
- ``stage``: a stage was entered; ``result``: one of its jobs ended; ``interrupt``: the user stopped it
- ``copy``: an id for a copy of the project was used
- ``exchange``: the name of the directory for the exchange with Slurm jobs; ``copies``: the ids of a stage's copies;
  ``phase`` / ``submitted`` / ``stored``: a job array is going to be submitted, was, its records are in the project
- ``renew``: what is missing of a stage is submitted anew, as the files of its job arrays are gone
- ``redo``: a stage and all after it are not valid any more
- ``end``: the search ended; without it, it is unfinished

To resume, the search runs again from its start and :meth:`Executor.run` answers with the recorded results.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Dict, List, Optional, Set, Tuple

from filelock import FileLock, Timeout

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import kept_build_key, project_manager_arguments
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.executor import SETTINGS_NAME, Job, JobResult, Stage
from discopop_library.EmpiricalAutotuning.package import job_of
from discopop_library.ProjectManager.configurations.builds import compute_fingerprint_parts
from discopop_library.ProjectManager.configurations.compile_script import resolve_compile_script_path

FORMAT_VERSION = 1

# what a message calls the entries of inputs_of
_INPUT_NAMES = {
    "sources": "the source files",
    "included_sources": "the source files outside the project",
    "patches": "the patches of the suggestions",
    "toolchain": "the compiler or the profiler",
    "detection_result": "the result of the pattern detection",
    "hotspots": "the hotspot detection results",
}


class ResumeError(Exception):
    """The search cannot be started or resumed; the message says why."""


@dataclass
class RecordedStage:
    name: str
    jobs: List[Dict[str, Any]]
    time: float
    # index of the job, result, time: in the order in which the jobs ended
    results: List[Tuple[int, JobResult, float]] = field(default_factory=list)
    interrupted: Optional[float] = None
    # of its Slurm jobs; a new generation has other names than the ones before
    generation: int = 0
    # the jobs this generation comprises: those without a result when it began. The copies are theirs.
    covered: List[int] = field(default_factory=list)
    copies: List[int] = field(default_factory=list)
    phases: List[str] = field(default_factory=list)

    def copied_jobs(self) -> List[Tuple[Job, int]]:
        """The jobs of this generation with the ids of their copies."""
        jobs = [job_of(self.jobs[index]) for index in self.covered]
        return list(zip(jobs, self.copies, strict=True)) if self.copies else []


class RunFile:
    """The record of the search in ``dot_dp_path``. It is locked until :meth:`close`, or the end of the process."""

    def __init__(self, dot_dp_path: str) -> None:
        directory = os.path.join(dot_dp_path, "auto_tuner")
        os.makedirs(directory, exist_ok=True)
        self._path = os.path.join(directory, "run.jsonl")
        self._lock = FileLock(self._path + ".lock")
        self.arguments: Dict[str, Any] = {}
        self.inputs: Dict[str, str] = {}
        self.stages: Dict[int, RecordedStage] = {}
        self.copy_ids: Set[int] = set()
        self.exchange = ""
        self.submitted: Set[str] = set()
        # the stages that were repeated, whose copies may still be there
        self.dropped: List[RecordedStage] = []
        self.stored: Set[str] = set()
        self._generation = 0
        self.ended = True
        try:
            self._lock.acquire(timeout=0)
        except Timeout:
            raise ResumeError("another search of this project is running")
        try:
            self._load()
        except BaseException:
            self.close()
            raise

    @property
    def unfinished(self) -> bool:
        return not self.ended

    @property
    def result_count(self) -> int:
        return sum(len(stage.results) for stage in self.stages.values())

    @property
    def worth_resuming(self) -> bool:
        """Whether something is lost if this search is given up."""
        return self.unfinished and (self.result_count > 0 or bool(self.submitted))

    @property
    def interrupted(self) -> bool:
        return any(stage.interrupted is not None for stage in self.stages.values())

    def close(self) -> None:
        self._lock.release()

    # -- reading -----------------------------------------------------------------

    def _load(self) -> None:
        try:
            with open(self._path, "rb") as f:
                content = f.read()
        except FileNotFoundError:
            return
        complete = content.rfind(b"\n") + 1
        if complete < len(content):
            # the last line was cut off by a crash
            os.truncate(self._path, complete)
        try:
            for line in content[:complete].splitlines():
                self._apply(json.loads(line))
        except (KeyError, TypeError, ValueError) as error:
            raise ResumeError(self._path + " cannot be read (" + str(error) + "); delete it to start a new search")

    def _apply(self, entry: Dict[str, Any]) -> None:
        kind = entry["entry"]
        if kind == "run":
            if entry["version"] != FORMAT_VERSION:
                raise ValueError("it was written by another version of DiscoPoP")
            self.arguments, self.inputs = entry["arguments"], entry["inputs"]
            self.stages, self.copy_ids, self.ended = {}, set(), False
            self.exchange, self.submitted, self.stored, self._generation = "", set(), set(), 0
            self.dropped = []
        elif kind == "stage":
            stage = RecordedStage(entry["name"], entry["jobs"], entry["t"], generation=self._generation)
            stage.covered = list(range(len(stage.jobs)))
            self.stages[entry["stage"]] = stage
        elif kind == "result":
            result = result_of(entry["result"])
            self.stages[entry["stage"]].results.append((entry["job"], result, entry["t"]))
        elif kind == "interrupt":
            self.stages[entry["stage"]].interrupted = entry["t"]
        elif kind == "copy":
            self.copy_ids.add(entry["id"])
        elif kind == "exchange":
            self.exchange = entry["name"]
        elif kind == "copies":
            self.stages[entry["stage"]].copies = entry["ids"]
            self.copy_ids.update(entry["ids"])
        elif kind == "phase":
            self.stages[entry["stage"]].phases.append(entry["name"])
        elif kind == "submitted":
            self.submitted.add(entry["name"])
        elif kind == "stored":
            self.stored.add(entry["name"])
        elif kind == "renew":
            self._generation += 1
            stage = self.stages[entry["stage"]]
            stage.generation, stage.copies, stage.phases = self._generation, [], []
            done = {index for index, _, _ in stage.results}
            stage.covered = [index for index in range(len(stage.jobs)) if index not in done]
        elif kind == "redo":
            self._generation += 1
            self.dropped += [stage for number, stage in self.stages.items() if number >= entry["stage"]]
            self.stages = {number: stage for number, stage in self.stages.items() if number < entry["stage"]}
        elif kind == "end":
            self.ended = True
        else:
            raise ValueError("unknown entry " + str(kind))

    # -- writing -----------------------------------------------------------------

    def _append(self, **entry: Any) -> None:
        line = (json.dumps(entry) + "\n").encode()
        # an interrupt must not leave a part of a line in the middle of the file
        blocked = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
        try:
            with open(self._path, "wb" if entry["entry"] == "run" else "ab") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            self._apply(json.loads(line))
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, blocked)

    def start(self, arguments: AutotunerArguments) -> None:
        self._append(entry="run", version=FORMAT_VERSION, arguments=asdict(arguments), inputs=inputs_of(arguments))

    def enter_stage(self, number: int, stage: Stage, time: float) -> Optional[RecordedStage]:
        """What is recorded about the stage, None if it is new."""
        jobs = json.loads(json.dumps([asdict(job) for job in stage.jobs]))
        recorded = self.stages.get(number)
        if recorded is None:
            self._append(entry="stage", stage=number, name=stage.name, jobs=jobs, t=time)
        elif (recorded.name, recorded.jobs) != (stage.name, jobs):
            raise ResumeError(
                "the search takes another way than before in stage "
                + str(number)
                + " ("
                + stage.name
                + " instead of "
                + recorded.name
                + "), so its results cannot be used"
            )
        return recorded

    def result(self, number: int, index: int, result: JobResult, time: float) -> None:
        data = {**asdict(result), "execution": vars(result.execution)}
        self._append(entry="result", stage=number, job=index, result=data, t=time)

    def interrupt(self, number: int, time: float) -> None:
        self._append(entry="interrupt", stage=number, t=time)

    def copy(self, copy_id: int) -> None:
        self._append(entry="copy", id=copy_id)

    def use_exchange(self, name: str) -> None:
        self._append(entry="exchange", name=name)

    def use_copies(self, number: int, ids: List[int]) -> None:
        self._append(entry="copies", stage=number, ids=ids)

    def submitting(self, number: int, phase: str) -> None:
        if phase not in self.stages[number].phases:
            self._append(entry="phase", stage=number, name=phase)

    def was_submitted(self, phase: str) -> None:
        if phase not in self.submitted:
            self._append(entry="submitted", name=phase)

    def records_stored(self, phase: str) -> None:
        self._append(entry="stored", name=phase)

    def renew(self, number: int) -> None:
        self._append(entry="renew", stage=number)

    def end(self, reason: str) -> None:
        self._append(entry="end", reason=reason)

    # -- resuming ----------------------------------------------------------------

    def resumed_arguments(self, dot_dp_path: str) -> AutotunerArguments:
        return AutotunerArguments(**{**self.arguments, "dot_dp_path": dot_dp_path})

    def check_inputs(self, arguments: AutotunerArguments) -> None:
        inputs = inputs_of(arguments)
        changed = [name for name in sorted({*inputs, *self.inputs}) if inputs.get(name) != self.inputs.get(name)]
        if changed:
            names = [_INPUT_NAMES.get(name, name.replace("_", " ")) for name in changed]
            raise ResumeError(
                "the search cannot be resumed, as its measurements could not be compared with new ones. Changed since "
                "it was started: " + ", ".join(names)
            )

    def drop_lost_copies(self) -> None:
        """Repeat the first stage whose results the search reads from copies that are gone, and what follows."""
        for number, stage in sorted(self.stages.items()):
            if any(r.job.keep_tree and not r.lost and not os.path.isdir(r.root_path) for _, r, _ in stage.results):
                self._append(entry="redo", stage=number)
                return

    def kept_copies(self) -> Set[str]:
        """The copies a resumed search still reads."""
        return {r.root_path for stage in self.stages.values() for _, r, _ in stage.results if r.job.keep_tree}

    def jobs(self) -> List[Job]:
        return [job_of(job) for stage in [*self.stages.values(), *self.dropped] for job in stage.jobs]


def result_of(data: Dict[str, Any]) -> JobResult:
    return JobResult(**{**data, "job": job_of(data["job"]), "execution": ExecutionResult(**data["execution"])})


def inputs_of(arguments: AutotunerArguments) -> Dict[str, str]:
    """What the measurements and decisions of a search depend on besides its arguments."""
    configs = os.path.join(arguments.dot_dp_path, "project", "configs")
    inputs: Dict[str, str] = {}
    for configuration in dict.fromkeys((arguments.configuration, arguments.correctness_config)):
        if configuration is None:
            continue
        name = "" if configuration == arguments.configuration else " of " + configuration
        own = replace(arguments, configuration=configuration, correctness_config=None)
        # with a suggestion, so that the patches count
        key = replace(kept_build_key(own, SETTINGS_NAME), suggestions=("1",))
        script = resolve_compile_script_path(configs, configuration)
        parts = compute_fingerprint_parts(
            project_manager_arguments(own, None), key, script, os.path.join(configs, SETTINGS_NAME)
        )
        if arguments.executor == "cluster":
            # the compilers of this computer are not used
            del parts["toolchain"]
        inputs.update({part if part in _INPUT_NAMES else part + name: value for part, value in parts.items()})
        for file in ("execute.sh", "validate.sh", "execution_time.json"):
            inputs[file + name] = _content(os.path.join(configs, configuration, file))
    inputs["hd_settings.json"] = _content(os.path.join(configs, "hd_settings.json"))
    # can have many GB
    inputs["detection_result"] = _size_and_time(
        os.path.join(arguments.dot_dp_path, "explorer", "detection_result_dump.json")
    )
    inputs["hotspots"] = _content(os.path.join(arguments.dot_dp_path, "hotspot_detection", "Hotspots.json"))
    return inputs


def _content(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except FileNotFoundError:
        return "missing"


def _size_and_time(path: str) -> str:
    try:
        status = os.stat(path)
    except FileNotFoundError:
        return "missing"
    return str(status.st_size) + " " + str(status.st_mtime_ns)
