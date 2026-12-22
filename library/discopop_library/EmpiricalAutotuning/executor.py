# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Stages and jobs: what the autotuner measures, separated from how it is executed (design/autotuner_executor.md).

A :class:`Job` is one candidate: apply its suggestions, build, run and validate it. A :class:`Stage` is a list of jobs
that do not depend on each other; it ends when its last job has ended. A search is ordinary code that creates its next
stage from the results of the last one, and hands every stage to an :class:`Executor`.

Jobs and results are plain data. The :class:`CodeConfiguration` of a candidate exists only while its job runs
(:func:`run_job`), so that a job can be executed in another process or on another machine.
"""

from __future__ import annotations

import os
import sys
import time
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable, List, Optional, Sequence, Tuple

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import CodeConfiguration, kept_build_key
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.output.bars import search_bar
from discopop_library.EmpiricalAutotuning.output.progress import DebugStatEntry, get_active_reporter
from discopop_library.EmpiricalAutotuning.Types import SUGGESTION_ID
from discopop_library.StatusReporting.console import supports_redrawing

SETTINGS_NAME = "par_settings.json"


class JobKind(str, Enum):
    # build only
    COMPILE = "compile"
    # build, run and validate; the run is timed, so nothing else may run on the machine meanwhile
    MEASURE = "measure"


@dataclass(frozen=True)
class Job:
    """One candidate."""

    suggestions: Tuple[SUGGESTION_ID, ...]
    kind: JobKind
    # seconds for each execution (never for the build); None: no limit
    timeout: Optional[float] = None


@dataclass(frozen=True)
class JobResult:
    job: Job
    execution: ExecutionResult
    # where the candidate was built: a copy of the project (deleted after the job unless --skip-cleanup is given) or
    # the kept build tree
    root_path: str
    in_kept_tree: bool = False

    @property
    def valid(self) -> bool:
        """Whether the candidate was built and run (as far as asked for) and is correct."""
        return self.execution.return_code == 0 and self.execution.result_valid and self.execution.thread_sanitizer

    @property
    def state(self) -> str:
        """The outcome in one word, for the progress events and the console."""
        if self.execution.application_failed:
            return "not_applied"
        if self.execution.return_code != 0:
            return "failed"
        if not self.valid:
            return "invalid"
        return "built" if self.execution.compiled_only else "valid"

    def stat_entry(self) -> DebugStatEntry:
        return (
            list(self.job.suggestions),
            self.execution.runtime,
            self.execution.return_code,
            self.execution.result_valid,
            self.execution.thread_sanitizer,
            self.root_path,
            self.execution.failed_suggestions,
        )


@dataclass(frozen=True)
class Stage:
    """Jobs that do not depend on each other."""

    name: str
    jobs: Sequence[Job]


# called with the index of a job in its stage and the state the job entered
StateCallback = Callable[[int, str], None]
# called with the index of a job in its stage and its result
ResultCallback = Callable[[int, JobResult], None]


def candidate_job(arguments: AutotunerArguments, suggestions: Sequence[SUGGESTION_ID], timeout: Optional[float]) -> Job:
    """The job that evaluates ``suggestions``: a measurement, or with ``--compile-only`` a build."""
    return Job(tuple(suggestions), JobKind.COMPILE if arguments.compile_only else JobKind.MEASURE, timeout)


def run_job(
    arguments: AutotunerArguments,
    job: Job,
    get_unique_configuration_id: Callable[[], int],
    on_state: Callable[[str], None] = lambda _state: None,
) -> JobResult:
    """Execute one job in this process. Not thread safe: applying the patches changes the working directory."""
    arguments = replace(arguments, compile_only=job.kind == JobKind.COMPILE)
    on_state("preparing")
    project = CodeConfiguration(arguments.project_path, arguments.dot_dp_path, SETTINGS_NAME)
    candidate = project.create_copy(arguments, SETTINGS_NAME, get_unique_configuration_id)
    candidate.on_state = on_state
    try:
        if job.suggestions:
            candidate.apply_suggestions(arguments, list(job.suggestions))
        candidate.execute(arguments, timeout=job.timeout, thread_count=arguments.thread_count)
    finally:
        if not arguments.skip_cleanup:
            candidate.deleteFolder()
    assert candidate.execution_result is not None
    return JobResult(job, candidate.execution_result, candidate.root_path, candidate.kept_key is not None)


def configuration_of(arguments: AutotunerArguments, result: JobResult) -> CodeConfiguration:
    """The configuration ``result`` belongs to, for the code that does not work with jobs yet: the searches besides
    ``-A 0`` (they create their candidates from the reference configuration) and the report of the best candidate."""
    configuration = CodeConfiguration(result.root_path, os.path.join(result.root_path, ".discopop"), SETTINGS_NAME)
    configuration.execution_result = result.execution
    if result.in_kept_tree:
        configuration.kept_key = replace(
            kept_build_key(arguments, SETTINGS_NAME), suggestions=tuple(str(s) for s in result.job.suggestions)
        )
    return configuration


class Executor(ABC):
    """Runs stages. The backends only differ in how they run the jobs of a stage (:meth:`_run_jobs`)."""

    def __init__(self) -> None:
        self._stage_count = 0

    def run(self, stage: Stage, on_result: Callable[[JobResult], None] = lambda _result: None) -> List[JobResult]:
        """Run all jobs of ``stage`` and return when the last one has ended; the results are in the order of the jobs.

        ``on_result`` is called for each job when it has ended, in the order in which they end. An interrupt
        (Ctrl-C) ends the stage and is raised again: what had ended until then has been given to ``on_result``.
        """
        if not stage.jobs:
            return []
        self._stage_count += 1
        number = self._stage_count
        total = len(stage.jobs)
        reporter = get_active_reporter()
        results: List[Optional[JobResult]] = [None] * total
        outcomes: Counter[str] = Counter()
        started = time.time()
        # the lines of the finished jobs replace the progress bar where it cannot be drawn (log files, the GUI)
        list_jobs = not supports_redrawing(sys.stderr)

        print("Stage " + str(number) + ": " + stage.name + " (" + _count(total, "job") + ")", flush=True)
        if reporter is not None:
            reporter.stage_started(number, stage.name, [(job.kind.value, job.suggestions) for job in stage.jobs])

        def job_state(index: int, state: str) -> None:
            if reporter is not None:
                reporter.job_state(number, index, state)

        def job_ended(index: int, result: JobResult) -> None:
            results[index] = result
            outcomes[result.state] += 1
            if reporter is not None:
                reporter.job_state(number, index, result.state, result.execution)
            if list_jobs:
                print("  [" + str(sum(outcomes.values())) + "/" + str(total) + "] " + _describe(result), flush=True)
            bar.update(1)
            on_result(result)

        cancelled = True
        bar = search_bar(total=total, desc=stage.name)
        try:
            self._run_jobs(stage, job_state, job_ended)
            cancelled = False
        finally:
            bar.close()
            if reporter is not None:
                reporter.stage_finished(number, cancelled)
            summary = ", ".join(str(count) + " " + state.replace("_", " ") for state, count in outcomes.items())
            print(
                "Stage "
                + str(number)
                + (" stopped" if cancelled else " finished")
                + (": " + summary if summary else "")
                + " ("
                + str(round(time.time() - started, 1))
                + " s)",
                flush=True,
            )
        return [result for result in results if result is not None]

    @abstractmethod
    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        """Run all jobs; report the states they enter and exactly one result for each."""


class LocalExecutor(Executor):
    """Runs the jobs one after the other in this process."""

    def __init__(self, arguments: AutotunerArguments, get_unique_configuration_id: Callable[[], int]) -> None:
        super().__init__()
        self._arguments = arguments
        self._get_unique_configuration_id = get_unique_configuration_id

    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        for index, job in enumerate(stage.jobs):

            def state_of_this_job(state: str, index: int = index) -> None:
                on_state(index, state)

            on_result(index, run_job(self._arguments, job, self._get_unique_configuration_id, state_of_this_job))


def _count(number: int, noun: str) -> str:
    return str(number) + " " + noun + ("" if number == 1 else "s")


def _describe(result: JobResult) -> str:
    text = ", ".join(str(s) for s in result.job.suggestions) or "no suggestions"
    text += ": " + result.state.replace("_", " ")
    if result.state in ("valid", "invalid"):
        text += ", " + str(round(result.execution.runtime, 4)) + " s"
    elif result.execution.compilation_failed:
        text += " to build"
    elif result.state == "failed":
        text += " with return code " + str(result.execution.return_code)
    return text
