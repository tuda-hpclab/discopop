# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Runs the stages of a search on a cluster (``--executor slurm``, design/autotuner_executor.md).

Only a timed run needs a node for itself. A stage therefore consists of up to two Slurm job arrays: the first one builds
its candidates on shared nodes, the second one runs those that were built on exclusive nodes. Each job of an array is a
*package*: a fixed list of candidates it works on one after the other. Tuner and packages exchange files in
``.discopop/project/builds/slurm`` (never copied with the project); nothing is locked, as every file has one writer and
appears complete or not at all.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.executor import (
    Executor,
    Job,
    JobKind,
    JobResult,
    ResultCallback,
    Stage,
    StateCallback,
    packages_of,
    print_line,
)
from discopop_library.EmpiricalAutotuning.output.progress import get_active_reporter
from discopop_library.EmpiricalAutotuning.package import NodeResult, Package, Work
from discopop_library.EmpiricalAutotuning.slurm import QueueState, SlurmError
from discopop_library.EmpiricalAutotuning.slurm_site import LocalSite, Site, Update, deferred_interrupt

logger = logging.getLogger("Autotuner")

# files written on a node may appear late on a shared file system
GRACE_SECONDS = 75.0


def division_of(arguments: AutotunerArguments, jobs: int) -> Tuple[List[List[int]], int]:
    """The packages of a stage with ``jobs`` jobs (indices) and how many of them may run at the same time."""
    if arguments.jobs_per_package is None:
        packages = packages_of(jobs, arguments.max_packages)
        return packages, len(packages)
    packages = packages_of(jobs, -(-jobs // arguments.jobs_per_package))
    return packages, min(len(packages), arguments.max_parallel or len(packages))


class SlurmExecutor(Executor):
    def __init__(
        self, arguments: AutotunerArguments, get_unique_configuration_id: Callable[[], int], site: Optional[Site] = None
    ) -> None:
        super().__init__(arguments)
        self._get_unique_configuration_id = get_unique_configuration_id
        self._site: Site = site or LocalSite(arguments, lambda text: self._warn_once(text, text))
        self._keep_logs = False
        # the CPU model of the first result (the reference) and the warnings given
        self._cpu: Optional[str] = None
        self._warned: Set[str] = set()

    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        works = [Work(i, job, self._get_unique_configuration_id()) for i, job in enumerate(stage.jobs)]
        # the jobs whose copy of the project (if any) is still ours
        open_works = {work.index: work for work in works}

        def ended(index: int, result: JobResult) -> None:
            del open_works[index]
            on_result(index, replace(result, job=stage.jobs[index]))

        def build_ended(index: int, build: JobResult) -> None:
            if build.valid:
                built.append(replace(works[index], built_copy=build.root_path))
                on_state(index, "waiting")
            else:
                if not stage.jobs[index].keep_tree:
                    self._delete_copy(works[index].job, works[index].copy_id)
                ended(index, build)

        built: List[Work] = []
        only_built = [work for work in works if work.job.kind == JobKind.COMPILE]
        executed = [work for work in works if work.job.kind != JobKind.COMPILE]
        try:
            self._run_phase(only_built, False, self._arguments, on_state, ended)
            if self._arguments.shared_builds:
                builds = [replace(w, job=replace(w.job, kind=JobKind.COMPILE, keep_tree=True)) for w in executed]
                # a candidate waits for its run, so it needs a copy of its own
                self._run_phase(builds, False, replace(self._arguments, kept_build_trees=False), on_state, build_ended)
                executed = sorted(built, key=lambda work: work.index)
            self._run_phase(executed, True, self._arguments, on_state, ended)
        finally:
            for work in open_works.values():
                self._delete_copy(work.job, work.copy_id)

    def _run_phase(
        self,
        works: Sequence[Work],
        exclusive: bool,
        arguments: AutotunerArguments,
        on_state: StateCallback,
        on_result: ResultCallback,
    ) -> None:
        """Execute ``works``, on nodes of their own if ``exclusive``, and report a result for each."""
        if not works:
            return
        missing = self._run_array(works, exclusive, arguments, "", on_state, on_result)
        if missing:
            logger.warning(
                "The Slurm jobs ended without the results of "
                + str(len(missing))
                + " candidate(s) (a node failure, or the time or memory limit of the Slurm job). They are "
                "submitted once more. Logs: " + self._site.logs
            )
            # built anew: the first attempt may have deleted or damaged the copies
            for work in missing:
                self._delete_copy(work.job, work.copy_id)
            again = [replace(work, built_copy=None) for work in missing]
            missing = self._run_array(again, exclusive, arguments, "_again", on_state, on_result)
        if not missing:
            return
        for work in missing:
            self._delete_copy(work.job, work.copy_id)
        self._keep_logs = True
        problem = (
            str(len(missing))
            + " candidate(s) without a result, see the logs in "
            + self._site.logs
            + ". Do the limits of the Slurm jobs (time, memory) suffice for a whole package?"
        )
        if self._arguments.compile_only:
            # a build without a verdict must not be reported as one that failed
            raise SlurmError(problem)
        logger.error(problem)
        for work in missing:
            nothing = ExecutionResult(0.0, 1, False, False)
            on_result(work.index, JobResult(work.job, nothing, "", lost=True))

    def _run_array(
        self,
        works: Sequence[Work],
        exclusive: bool,
        arguments: AutotunerArguments,
        suffix: str,
        on_state: StateCallback,
        on_result: ResultCallback,
    ) -> List[Work]:
        """Execute ``works`` as one job array; returns those without a result."""
        phase = "run" if exclusive else "build"
        divided, parallel = division_of(arguments, len(works))
        packages = []
        for number, positions in enumerate(divided):
            # not 0, the tree of the project manager: a build made there on this machine may not suit the nodes
            slot = number + 1
            for position in positions:
                self._uses_tree(works[position].job, slot)
            # the first trees serve the next stages; with many packages, the others would only take space
            packages.append(Package(arguments, [works[p] for p in positions], slot, number >= parallel))

        missing = {work.index: work for work in works}

        def collect() -> Update:
            update = self._site.poll()
            for index, state in update.states.items():
                on_state(index, state)
            for index, outcome in update.results.items():
                del missing[index]
                self._check_node(outcome, exclusive)
                on_result(index, replace(outcome.result, host=outcome.host))
            return update

        name = "stage_" + str(self._stage_count) + "_" + phase + suffix
        try:
            array = self._site.submit(name, packages, exclusive, parallel)
            print_line(
                "  Slurm job "
                + array.job_id
                + (" (runs, exclusive nodes): " if exclusive else " (builds): ")
                + str(len(packages))
                + " package(s) of up to "
                + str(max(len(package.works) for package in packages))
                + " candidate(s)"
                + (", " + str(parallel) + " at a time" if parallel < len(packages) else "")
            )
            self._wait(phase, missing, collect)
        except BaseException:
            # a second Ctrl-C must not keep it from cancelling
            with deferred_interrupt():
                cancelled = self._site.cancel()
            if cancelled:
                collect()
            raise
        finally:
            self._site.store_records()
        return list(missing.values())

    def _wait(self, phase: str, missing: Dict[int, Work], collect: Callable[[], Update]) -> None:
        """Until all packages have ended, or Slurm does not know them any more."""
        reporter = get_active_reporter()
        ended_since: Optional[float] = None
        last: Optional[QueueState] = None
        reasons: Set[str] = set()
        while True:
            update = collect()
            if update.ended and not missing:
                return
            now = time.time()
            state = update.queue
            if state is not None:
                if state.running + state.waiting > 0:
                    ended_since = None
                elif ended_since is None:
                    ended_since = now
                if state != last and reporter is not None:
                    reporter.packages(self._stage_count, phase, state.running, state.waiting, state.reason)
                last = state
                # e.g. PartitionTimeLimit: such a job never starts
                if state.reason and state.reason not in reasons:
                    reasons.add(state.reason)
                    print_line("  waiting in the queue of Slurm: " + state.reason)
            if update.ended and ended_since is None:
                ended_since = now
            if ended_since is not None and now - ended_since > GRACE_SECONDS:
                return
            time.sleep(self._site.poll_seconds)

    def _check_node(self, outcome: NodeResult, exclusive: bool) -> None:
        if self._cpu is None:
            self._cpu = outcome.cpu
        if outcome.cpu != self._cpu:
            self._warn_once(
                "cpu",
                "The nodes have different CPUs ("
                + str(self._cpu)
                + "; "
                + outcome.cpu
                + " on "
                + outcome.host
                + "): run times cannot be compared, and code built for one of them (-march=native) may not run on the "
                "other. Choose one type of node in the header of the job file (a partition, or --constraint).",
            )
        if exclusive and self._arguments.thread_count > outcome.cpus:
            self._warn_once(
                "threads",
                "The program runs with "
                + str(self._arguments.thread_count)
                + " threads, but the Slurm jobs have only "
                + str(outcome.cpus)
                + " CPUs on "
                + outcome.host
                + ". Set the number of threads with -t.",
            )

    def _warn_once(self, kind: str, text: str) -> None:
        if kind not in self._warned:
            self._warned.add(kind)
            logger.warning(text)

    def _delete_copy(self, job: Job, copy_id: int) -> None:
        if not self._arguments.skip_cleanup:
            self._site.delete_copy(job, copy_id)

    def close(self) -> None:
        self._site.close(self._extra_trees, self._keep_logs)
        self._extra_trees.clear()
