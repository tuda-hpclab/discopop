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
from abc import ABC, abstractmethod
from collections import Counter, deque
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Deque, Dict, List, Optional, Sequence, Set, Tuple

from tqdm import tqdm  # type: ignore

from discopop_library.EmpiricalAutotuning import search_clock
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import (
    CodeConfiguration,
    kept_build_key,
    project_manager_arguments,
    uses_kept_build_trees,
)
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.leaving import (
    SearchLeft,
    drop_output,
    is_leaving,
    raise_held,
    running,
    stop_unwatched,
)
from discopop_library.EmpiricalAutotuning.output.bars import search_bar
from discopop_library.EmpiricalAutotuning.output.progress import DebugStatEntry, get_active_reporter
from discopop_library.EmpiricalAutotuning.Types import SUGGESTION_ID
from discopop_library.ProjectManager.configurations.builds import BuildInUseError, BuildKey, delete_kept_tree
from discopop_library.ProjectManager.configurations.copying import project_copy_path_of
from discopop_library.StatusReporting.console import supports_redrawing

if TYPE_CHECKING:
    from discopop_library.EmpiricalAutotuning.build_workers import BuildWorkers
    from discopop_library.EmpiricalAutotuning.run_file import RunFile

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
    # OMP_NUM_THREADS; None: the one of the tuner's arguments
    threads: Optional[int] = None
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
        thread_count=arguments.thread_count if job.threads is None else job.threads,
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

    def __init__(self, arguments: AutotunerArguments, get_unique_configuration_id: Callable[[], int]) -> None:
        self._arguments = arguments
        self._get_unique_configuration_id = get_unique_configuration_id
        self._stage_count = 0
        # the build trees besides the kept one of the project manager
        self._extra_trees: Set[BuildKey] = set()
        # the record of the search; what it holds is not executed again
        self.run_file: Optional[RunFile] = None

    def run(self, stage: Stage, on_result: Callable[[JobResult], None] = lambda _result: None) -> List[JobResult]:
        """Run all jobs of ``stage`` and return when the last one has ended; the results are in the order of the jobs.

        ``on_result`` is called for each job when it has ended, in the order in which they end. An interrupt
        (Ctrl-C) ends the stage and is raised again: what had ended until then has been given to ``on_result``.
        Raises SearchLeft instead if the search is to be resumed later.
        """
        if not stage.jobs:
            return []
        if is_leaving():
            raise SearchLeft
        stop_unwatched()
        self._stage_count += 1
        number = self._stage_count
        run_file = self.run_file
        started = search_clock.tick()
        recorded = None if run_file is None else run_file.enter_stage(number, stage, started)
        if recorded is not None:
            started = recorded.time
            search_clock.set(started)
        total = len(stage.jobs)
        reporter = get_active_reporter()
        results: List[Optional[JobResult]] = [None] * total
        outcomes: Counter[str] = Counter()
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
            for index, result, ended_at in [] if recorded is None else list(recorded.results):
                search_clock.set(ended_at)
                if result.in_kept_tree:
                    self._uses_tree(result.job, result.slot)
                job_ended(index, result)
            if recorded is not None and recorded.interrupted is not None:
                search_clock.set(recorded.interrupted)
                raise KeyboardInterrupt
            taken_up = None if recorded is None else self._take_up(number)
            self._run_missing(stage, number, results, job_state, job_ended, taken_up)
            cancelled = False
        finally:
            bar.close()
            if reporter is not None:
                reporter.stage_finished(number, cancelled)
            duration = " (" + str(round(search_clock.elapsed() - started, 1)) + " s)"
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

    def _run_missing(
        self,
        stage: Stage,
        number: int,
        results: Sequence[Optional[JobResult]],
        on_state: StateCallback,
        on_result: ResultCallback,
        taken_up: Optional[List[int]],
    ) -> None:
        """Run the jobs of ``stage`` without a result, and record what happens. ``taken_up``: the jobs with these
        indices instead, as the backend finds what was done already."""
        missing = taken_up or [index for index, result in enumerate(results) if result is None]
        if not missing:
            return

        def job_state(position: int, state: str) -> None:
            if results[missing[position]] is None:
                on_state(missing[position], state)

        def job_ended(position: int, result: JobResult) -> None:
            if results[missing[position]] is not None:
                return
            # the search has every result that is recorded, also after a Ctrl-C
            with running(False):
                now = search_clock.tick()
                if self.run_file is not None:
                    self.run_file.result(number, missing[position], result, now)
                on_result(missing[position], result)
            # with the last result, the stage is complete: the search gets it, and is stopped in the next stage
            if None in results:
                raise_held()

        try:
            with running():
                self._run_jobs(
                    replace(stage, jobs=[stage.jobs[index] for index in missing]),
                    job_state,
                    job_ended,
                )
        except KeyboardInterrupt:
            if is_leaving():
                raise SearchLeft
            now = search_clock.tick()
            if self.run_file is not None:
                self.run_file.interrupt(number, now)
            raise

    def _take_up(self, _number: int) -> Optional[List[int]]:
        """The indices of the jobs with which the backend goes on where a recorded stage was left. None: the jobs
        without a result are run as a stage of their own."""
        return None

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
        if job.threads not in (None, self._arguments.thread_count):
            entry["threads"] = job.threads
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
        if not self._arguments.skip_cleanup:
            shutil.rmtree(self._copy_path(job, copy_id), ignore_errors=True)

    def _copy_id(self, job: Job, kept_trees: bool = True) -> int:
        """An id for the copy of ``job``; 0, which no copy has, if it is built in a kept tree (``kept_trees`` False:
        it is not, whatever the arguments say). Only what the search created itself may be deleted by its id."""
        if kept_trees and uses_kept_build_trees(self._arguments, job.settings):
            return 0
        return self._get_unique_configuration_id()

    def _copy_path(self, job: Job, copy_id: int) -> str:
        configuration = job.configuration or self._arguments.configuration
        return str(project_copy_path_of(self._arguments.project_path, configuration, job.settings, copy_id))

    def remove_leftovers(self) -> None:
        """Delete what the recorded search left behind when it was killed, except for what it still needs."""
        assert self.run_file is not None
        kept = self.run_file.kept_copies()
        # one for each place a copy can be in
        jobs = {
            (job.configuration, job.settings): job
            for job in self.run_file.jobs()
            if not uses_kept_build_trees(self._arguments, job.settings)
        }
        for job in jobs.values():
            for copy_id in self.run_file.copy_ids:
                if self._copy_path(job, copy_id) not in kept:
                    self._delete_copy(job, copy_id)
        for job in self.run_file.jobs():
            for slot in range(self._arguments.local_workers):
                self._uses_tree(job, slot)

    def leave(self) -> None:
        """Instead of :meth:`close`: the search will be resumed, and needs what it left."""

    def discard(self) -> None:
        """Delete everything the recorded search left behind."""
        self.remove_leftovers()
        self.close()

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
        super().__init__(arguments, get_unique_configuration_id)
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
        copy_ids = [self._copy_id(job) for job in stage.jobs]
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

    def leave(self) -> None:
        if self._workers is not None:
            self._workers.close()
            self._workers = None

    def close(self) -> None:
        self.leave()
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
        drop_output()


def _title(job: Job) -> str:
    text = ", ".join(str(s) for s in job.suggestions) or "no suggestions"
    return text if job.threads is None else text + " (" + str(job.threads) + " threads)"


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
