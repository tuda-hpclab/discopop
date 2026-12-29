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

import logging
import os
import shutil
import sys
import time
from abc import ABC, abstractmethod
from collections import Counter, deque
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Deque, Dict, List, Optional, Sequence, Set, Tuple

from tqdm import tqdm  # type: ignore

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import (
    CodeConfiguration,
    kept_build_key,
    project_manager_arguments,
    uses_kept_build_trees,
)
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.output.bars import search_bar
from discopop_library.EmpiricalAutotuning.output.progress import DebugStatEntry, get_active_reporter
from discopop_library.EmpiricalAutotuning.Types import SUGGESTION_ID
from discopop_library.ProjectManager.configurations.builds import BuildInUseError, BuildKey, delete_kept_tree
from discopop_library.ProjectManager.configurations.copying import project_copy_path_of
from discopop_library.StatusReporting.console import supports_redrawing

if TYPE_CHECKING:
    from discopop_library.EmpiricalAutotuning.build_workers import BuildWorkers

logger = logging.getLogger("Autotuner")

SETTINGS_NAME = "par_settings.json"


class JobKind(str, Enum):
    # build only
    COMPILE = "compile"
    # build, run and validate; only the outcome counts, not the time
    CHECK = "check"
    # as CHECK, but the run is timed: nothing else may run on the machine meanwhile
    MEASURE = "measure"


@dataclass(frozen=True)
class Job:
    """One candidate."""

    suggestions: Tuple[SUGGESTION_ID, ...]
    kind: JobKind
    # seconds for each execution (never for the build); None: no limit
    timeout: Optional[float] = None
    # stops an execution after this many seconds as too slow, which is no failure (JobResult.stopped_slow)
    slow_cap: Optional[float] = None
    # the configuration and the number of executions; None: those of the tuner's arguments
    configuration: Optional[str] = None
    repetitions: Optional[int] = None
    settings: str = SETTINGS_NAME
    # leave the copy of the project to the caller, who reads its results and deletes it (delete_tree)
    keep_tree: bool = False


@dataclass(frozen=True)
class JobResult:
    job: Job
    execution: ExecutionResult
    # where the candidate was built: a copy of the project (deleted after the job unless --skip-cleanup is given) or
    # the kept build tree
    root_path: str
    in_kept_tree: bool = False
    # stopped by the deadline of the stage or by the slow cap of the job: no verdict about the candidate, whatever
    # ``execution`` says
    budget_exhausted: bool = False
    stopped_slow: bool = False
    # the Slurm job that should have executed it ended without a result: no verdict either
    lost: bool = False
    # the kept build tree it was built in
    slot: int = 0
    # the computer that executed it, if it was another one
    host: Optional[str] = None

    @property
    def valid(self) -> bool:
        """Whether the candidate was built and run (as far as asked for) and is correct."""
        return self.execution.return_code == 0 and self.execution.result_valid and self.execution.thread_sanitizer

    @property
    def state(self) -> str:
        """The outcome in one word, for the progress events and the console."""
        if self.lost:
            return "lost"
        if self.budget_exhausted:
            return "budget"
        if self.stopped_slow:
            return "slow"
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

    # the consecutive stages of one search with a single job each have the same name: they are shown as one chain
    name: str
    jobs: Sequence[Job]
    # absolute (time.time()): stops the build or run that exceeds it (JobResult.budget_exhausted)
    deadline: Optional[float] = None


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
    deadline: Optional[float] = None,
    slot: int = 0,
    built_copy: Optional[str] = None,
) -> JobResult:
    """Execute one job in this process. Not thread safe: applying the patches changes the working directory.

    ``slot`` is the kept build tree to use (``BuildKey.slot``): jobs running at the same time need different ones.
    ``built_copy`` is the copy of the project in which the candidate was built already: it is only run.
    """
    arguments = replace(
        arguments,
        compile_only=job.kind == JobKind.COMPILE,
        configuration=arguments.configuration if job.configuration is None else job.configuration,
        execution_repetitions=arguments.execution_repetitions if job.repetitions is None else job.repetitions,
    )
    on_state("preparing")
    if built_copy is None:
        project = CodeConfiguration(arguments.project_path, arguments.dot_dp_path, job.settings)
        candidate = project.create_copy(arguments, job.settings, get_unique_configuration_id, slot)
    else:
        candidate = CodeConfiguration(built_copy, os.path.join(built_copy, ".discopop"), job.settings)
    candidate.on_state = on_state
    keep = False
    try:
        if job.suggestions and built_copy is None:
            candidate.apply_suggestions(arguments, list(job.suggestions))
        (candidate.execute if built_copy is None else candidate.execute_only)(
            arguments,
            timeout=job.timeout,
            thread_count=arguments.thread_count,
            deadline=deadline,
            slow_cap=job.slow_cap,
        )
        keep = job.keep_tree
    finally:
        if not (keep or arguments.skip_cleanup):
            candidate.deleteFolder()
    assert candidate.execution_result is not None
    return JobResult(
        job,
        candidate.execution_result,
        candidate.root_path,
        candidate.kept_key is not None,
        candidate.budget_exhausted,
        candidate.stopped_slow,
        slot=slot,
    )


def delete_tree(result: JobResult) -> None:
    """Delete the copy a job with ``keep_tree`` left behind (a kept build tree stays)."""
    if not (result.in_kept_tree or result.lost):
        shutil.rmtree(result.root_path)


def configuration_of(arguments: AutotunerArguments, result: JobResult) -> CodeConfiguration:
    """The configuration ``result`` belongs to, for the code that does not work with jobs yet: the
    reference the searches compare with, and the report of the best candidate."""
    configuration = CodeConfiguration(result.root_path, os.path.join(result.root_path, ".discopop"), SETTINGS_NAME)
    configuration.execution_result = result.execution
    if result.in_kept_tree:
        configuration.kept_key = replace(
            kept_build_key(arguments, SETTINGS_NAME, result.slot),
            suggestions=tuple(str(s) for s in result.job.suggestions),
        )
    return configuration


class Executor(ABC):
    """Runs stages. The backends only differ in how they run the jobs of a stage (:meth:`_run_jobs`)."""

    def __init__(self, arguments: AutotunerArguments) -> None:
        self._arguments = arguments
        self._stage_count = 0
        # the build trees besides the kept one of the project manager
        self._extra_trees: Set[BuildKey] = set()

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

        # a search can have hundreds of stages with one job: these get one line, when the job has ended
        single = total == 1

        if not single:
            print_line("Stage " + str(number) + ": " + stage.name + " (" + str(total) + " jobs)")
        if reporter is not None:
            reporter.stage_started(number, stage.name, [self._event_entry(job) for job in stage.jobs])

        def job_state(index: int, state: str) -> None:
            if reporter is not None:
                reporter.job_state(number, index, state)

        def job_ended(index: int, result: JobResult) -> None:
            results[index] = result
            outcomes[result.state] += 1
            if reporter is not None:
                reporter.job_state(
                    number, index, result.state, result.execution, self._comparable(result.job), result.host
                )
            if list_jobs and not single:
                print_line("  [" + str(sum(outcomes.values())) + "/" + str(total) + "] " + _describe(result))
            bar.update(1)
            on_result(result)

        cancelled = True
        # the bar of a single job only says what is running
        bar = search_bar(
            total=total, desc=stage.name + (" (" + _title(stage.jobs[0]) + ")" if single else ""), leave=not single
        )
        try:
            self._run_jobs(stage, job_state, job_ended)
            cancelled = False
        finally:
            bar.close()
            if reporter is not None:
                reporter.stage_finished(number, cancelled)
            duration = " (" + str(round(time.time() - started, 1)) + " s)"
            if single:
                ended = "stopped" if results[0] is None else _describe(results[0])
                print_line("Stage " + str(number) + ": " + stage.name + ": " + ended + duration)
            else:
                summary = ", ".join(str(count) + " " + state.replace("_", " ") for state, count in outcomes.items())
                print_line(
                    "Stage "
                    + str(number)
                    + (" stopped" if cancelled else " finished")
                    + (": " + summary if summary else "")
                    + duration
                )
        return [result for result in results if result is not None]

    def _comparable(self, job: Job) -> bool:
        """Whether the runtime of ``job`` can be compared with the one of the reference."""
        return (
            job.kind == JobKind.MEASURE
            and job.settings == SETTINGS_NAME
            and job.configuration in (None, self._arguments.configuration)
        )

    def _event_entry(self, job: Job) -> Dict[str, Any]:
        """The job in the event ``stage_started``; what differs from the tuner's own settings is named."""
        entry: Dict[str, Any] = {"kind": job.kind.value, "suggestions": [int(s) for s in job.suggestions]}
        if job.configuration not in (None, self._arguments.configuration):
            entry["configuration"] = job.configuration
        if job.settings != SETTINGS_NAME:
            entry["settings"] = job.settings
        return entry

    @abstractmethod
    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        """Run all jobs; report the states they enter and exactly one result for each."""

    def _uses_tree(self, job: Job, slot: int) -> None:
        """Note that ``job`` may build in the tree ``slot``, to be deleted at the end."""
        if slot > 0 and uses_kept_build_trees(self._arguments, job.settings):
            self._extra_trees.add(tree_of(self._arguments, job, slot))

    def _discard(self, build: Optional[JobResult]) -> None:
        """Delete the copy a build left behind."""
        if build is not None and not self._arguments.skip_cleanup and os.path.isdir(build.root_path):
            delete_tree(build)

    def _delete_copy(self, job: Job, copy_id: int) -> None:
        """Delete the copy of the project that ``job`` left behind if the process executing it was ended."""
        arguments = self._arguments
        if not arguments.skip_cleanup:
            configuration = job.configuration or arguments.configuration
            path = project_copy_path_of(arguments.project_path, configuration, job.settings, copy_id)
            shutil.rmtree(path, ignore_errors=True)

    def close(self) -> None:
        """Release what the executor kept for further stages."""
        for key in self._extra_trees:
            delete_extra_tree(self._arguments, key)
        self._extra_trees.clear()


def tree_of(arguments: AutotunerArguments, job: Job, slot: int) -> BuildKey:
    configuration = job.configuration or arguments.configuration
    return kept_build_key(replace(arguments, configuration=configuration), job.settings, slot)


def delete_extra_tree(arguments: AutotunerArguments, key: BuildKey) -> None:
    try:
        delete_kept_tree(project_manager_arguments(arguments, None), key)
    except BuildInUseError:
        logger.warning("The build tree " + key.build_id + " is in use and was not deleted.")


def packages_of(jobs: int, packages: int) -> List[List[int]]:
    """Divide the indices of ``jobs`` jobs evenly into at most ``packages`` packages of consecutive ones (a search may
    have put similar candidates next to each other, which makes incremental builds in the same tree cheap)."""
    packages = min(packages, jobs)
    bounds = [jobs * i // packages for i in range(packages + 1)]
    return [list(range(first, last)) for first, last in zip(bounds, bounds[1:])]


class LocalExecutor(Executor):
    """Runs the jobs on this machine: one after the other in this process or, with ``--local-workers N``, built by N
    processes at a time. Runs are never parallel: the candidates built are run one after the other in this process,
    and only then are the next ones built. Every process builds in a tree of its own, which it keeps for the next job.
    """

    def __init__(self, arguments: AutotunerArguments, get_unique_configuration_id: Callable[[], int]) -> None:
        super().__init__(arguments)
        self._get_unique_configuration_id = get_unique_configuration_id
        self._workers: Optional[BuildWorkers] = None

    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        if self._arguments.local_workers > 1 and len(stage.jobs) > 1:
            self._run_with_workers(stage, on_state, on_result)
            return
        for index, job in enumerate(stage.jobs):
            on_result(
                index,
                run_job(
                    self._arguments,
                    job,
                    self._get_unique_configuration_id,
                    lambda state, index=index: on_state(index, state),  # type: ignore[misc]
                    stage.deadline,
                ),
            )

    def _run_with_workers(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        copy_ids = [self._get_unique_configuration_id() for _ in stage.jobs]
        packages = [deque(package) for package in packages_of(len(stage.jobs), self._arguments.local_workers)]
        # index of a job -> its slot and the result of its build
        built: Dict[int, Tuple[int, Optional[JobResult]]] = {}
        unfinished = set(range(len(stage.jobs)))

        def ended(index: int, result: JobResult) -> None:
            unfinished.remove(index)
            on_result(index, result)

        try:
            while any(packages):
                self._build(stage, packages, copy_ids, built, on_state, ended)
                for index in sorted(built):
                    slot, build = built[index]
                    # a kept tree is found to be current, a copy is used as it is; without a build (its worker died)
                    # the whole job is run here
                    result = run_job(
                        self._arguments,
                        stage.jobs[index],
                        lambda index=index: copy_ids[index],  # type: ignore[misc]
                        lambda state, index=index, build=build: (  # type: ignore[misc]
                            None if build is not None and state in ("preparing", "building") else on_state(index, state)
                        ),
                        stage.deadline,
                        slot,
                        None if build is None or build.in_kept_tree else build.root_path,
                    )
                    del built[index]
                    ended(index, result)
        finally:
            for index in unfinished:
                self._delete_copy(stage.jobs[index], copy_ids[index])

    def _build(
        self,
        stage: Stage,
        packages: Sequence[Deque[int]],
        copy_ids: Sequence[int],
        built: Dict[int, Tuple[int, Optional[JobResult]]],
        on_state: StateCallback,
        on_result: ResultCallback,
    ) -> None:
        """Let every worker go through its package until it holds a candidate to be run (added to ``built``)."""
        from discopop_library.EmpiricalAutotuning.build_workers import BuildWorkers

        if self._workers is None:
            self._workers = BuildWorkers(self._arguments, self._arguments.local_workers)
        workers = self._workers
        pending: Dict[Future[JobResult], Tuple[int, int]] = {}
        broken = False

        def start_next(slot: int) -> None:
            if broken or not packages[slot]:
                return
            index = packages[slot].popleft()
            job = stage.jobs[index]
            self._uses_tree(job, slot)
            build = job if job.kind == JobKind.COMPILE else replace(job, kind=JobKind.COMPILE, keep_tree=True)
            pending[workers.submit(index, build, copy_ids[index], slot, stage.deadline)] = (index, slot)

        try:
            for slot in range(len(packages)):
                start_next(slot)
            while pending:
                for future in workers.wait(pending, on_state):
                    index, slot = pending[future]
                    job = stage.jobs[index]
                    try:
                        result = future.result()
                    except BrokenProcessPool:
                        broken = True
                        del pending[future]
                        built[index] = (slot, None)
                        continue
                    del pending[future]
                    if job.kind != JobKind.COMPILE and result.valid:
                        built[index] = (slot, result)
                        on_state(index, "waiting")
                        continue
                    if job.kind != JobKind.COMPILE and not job.keep_tree:
                        self._discard(result)
                    on_result(index, replace(result, job=job))
                    start_next(slot)
        except BaseException:
            self._workers = None
            workers.cancel()
            workers.close()
            raise
        if broken:
            self._workers = None
            workers.close()
            logger.warning(
                "A process building candidates ended unexpectedly (out of memory?). Its candidates are built one after "
                "the other; consider a smaller --local-workers."
            )

    def close(self) -> None:
        if self._workers is not None:
            self._workers.close()
            self._workers = None
        super().close()


def print_line(text: str) -> None:
    """Print a line above the progress bars of the searches, if there are any."""
    tqdm.write(text)
    sys.stdout.flush()


def print_at_end(text: str) -> None:
    """Like :func:`print_line`, but without an error if nobody reads the output any more, e.g. as the GUI was closed:
    a search that ends then still has to tidy up."""
    try:
        print_line(text)
    except BrokenPipeError:
        with open(os.devnull, "w") as nowhere:
            os.dup2(nowhere.fileno(), 1)
            os.dup2(nowhere.fileno(), 2)


def _title(job: Job) -> str:
    return ", ".join(str(s) for s in job.suggestions) or "no suggestions"


def _describe(result: JobResult) -> str:
    text = _title(result.job)
    if result.job.kind == JobKind.CHECK and result.valid:
        return text + ": correct"
    text += ": " + result.state.replace("_", " ")
    if result.state in ("valid", "invalid") and result.job.kind == JobKind.MEASURE:
        text += ", " + str(round(result.execution.runtime, 4)) + " s"
    elif result.state == "slow":
        text += ", stopped after " + str(round(result.execution.wall_clock_runtime, 4)) + " s"
    elif result.state == "budget":
        text = text[: -len("budget")] + "stopped by the time budget"
    elif result.state == "lost":
        text += ", its Slurm job ended without a result"
    elif result.execution.compilation_failed:
        text += " to build"
    elif result.state == "failed":
        text += " with return code " + str(result.execution.return_code)
    return text
