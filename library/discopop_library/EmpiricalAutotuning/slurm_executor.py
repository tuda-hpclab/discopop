# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Runs the stages of a search on a cluster (``--executor slurm``, design/autotuner_executor.md).

Only a timed run needs a node for itself. A stage therefore consists of up to two Slurm job arrays: the first one builds
its candidates on shared nodes, the second one runs those that were built on exclusive nodes. The second one is
submitted right after the first and depends on it, so that it follows also while no tuner runs. Each job of an array is
a *package*: a fixed list of candidates it works on one after the other. Tuner and packages exchange files in
``.discopop/project/builds/slurm`` (never copied with the project); nothing is locked, as every file has one writer and
appears complete or not at all.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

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
from discopop_library.EmpiricalAutotuning.leaving import is_leaving, stop_unwatched
from discopop_library.EmpiricalAutotuning.output.progress import get_active_reporter
from discopop_library.EmpiricalAutotuning.package import NodeResult, Package, Work
from discopop_library.EmpiricalAutotuning.slurm import QueueState, SlurmError, SlurmUnknown
from discopop_library.EmpiricalAutotuning.slurm_site import LocalSite, Phase, Site, Update, deferred_interrupt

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


@dataclass
class _Array:
    """A job array of the stage that has not ended yet."""

    phase: Phase
    exclusive: bool
    works: List[Work]
    # the works whose results are still to come; none while it waits for the builds
    missing: Dict[int, Work]
    on_state: StateCallback
    on_result: ResultCallback
    after: Optional[str] = None

    def expect(self, built: Sequence[Work]) -> None:
        """The builds have ended: of its candidates, those in ``built`` will be run."""
        indices = {work.index for work in self.works}
        self.missing = {w.index: w for w in built if w.index in indices and w.index not in self.phase.known}


class SlurmExecutor(Executor):
    def __init__(
        self,
        arguments: AutotunerArguments,
        get_unique_configuration_id: Callable[[], int],
        site: Optional[Site] = None,
        run: str = "",
    ) -> None:
        """``run`` names the directory for the exchange with the Slurm jobs of this computer (without a ``site``)."""
        super().__init__(arguments, get_unique_configuration_id)
        self._site: Site = site or LocalSite(arguments, lambda text: self._warn_once(text, text), run=run)
        self._keep_logs = False
        # the CPU model of the first result (the reference) and the warnings given
        self._cpu: Optional[str] = None
        self._warned: Set[str] = set()
        # the arrays that are submitted and not ended, in the order of their submission
        self._live: List[_Array] = []

    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        works = [
            Work(i, job, copy_id)
            for i, (job, copy_id) in enumerate(zip(stage.jobs, self._copy_ids(stage), strict=True))
        ]
        # the jobs whose copy of the project (if any) is still ours
        open_works = {work.index: work for work in works}

        def ended(index: int, result: JobResult) -> None:
            del open_works[index]
            on_result(index, replace(result, job=stage.jobs[index]))

        built: List[Work] = []

        def build_ended(index: int, build: JobResult) -> None:
            if build.valid:
                built.append(replace(works[index], built_copy=build.root_path))
                on_state(index, "waiting")
            else:
                if not stage.jobs[index].keep_tree:
                    self._delete_copy(works[index].job, works[index].copy_id)
                ended(index, build)

        only_built = [work for work in works if work.job.kind == JobKind.COMPILE]
        executed = [work for work in works if work.job.kind != JobKind.COMPILE]
        try:
            self._run_phase(only_built, "build", on_state, ended)
            if not self._arguments.shared_builds:
                self._run_phase(executed, "run", on_state, ended)
            elif executed:
                self._build_and_run(executed, on_state, build_ended, built, ended)
        except BaseException as error:
            if not self._is_left(error):
                for work in open_works.values():
                    self._delete_copy(work.job, work.copy_id)
            raise
        for work in open_works.values():
            self._delete_copy(work.job, work.copy_id)

    # ── resuming ─────────────────────────────────────────────────────────────
    # A stage that is taken up goes through the same steps as before, with the same names and copies. Site.submit()
    # finds what was submitted already, and the results are read again.

    def _is_left(self, error: BaseException) -> bool:
        """Whether the search will be resumed after ``error``: only the user ends it."""
        return self.run_file is not None and (is_leaving() or not isinstance(error, KeyboardInterrupt))

    def _copy_ids(self, stage: Stage) -> List[int]:
        recorded = None if self.run_file is None else self.run_file.stages[self._stage_count]
        if recorded is not None and recorded.copies:
            return recorded.copies
        # with shared builds, a candidate that is run is built in a copy of its own
        kept = not self._arguments.shared_builds
        ids = [self._copy_id(job, kept or job.kind == JobKind.COMPILE) for job in stage.jobs]
        if self.run_file is not None:
            self.run_file.use_copies(self._stage_count, ids)
        return ids

    def _phase_name(self, name: str) -> str:
        generation = 0 if self.run_file is None else self.run_file.stages[self._stage_count].generation
        return "stage_" + str(self._stage_count) + ("." + str(generation) if generation else "") + "_" + name

    def _take_up(self, number: int) -> Optional[List[int]]:
        assert self.run_file is not None
        stage = self.run_file.stages[number]
        complete = len(stage.results) == len(stage.jobs)
        if complete and self.run_file.stored.issuperset(stage.phases):
            return None
        if stage.phases and self._site.usable(stage.phases):
            return stage.covered
        if not complete:
            # what may be left of them would only take nodes
            self._site.cancel([Phase(name, 0) for name in reversed(stage.phases)])
            for job, copy_id in stage.copied_jobs():
                self._delete_copy(job, copy_id)
            self.run_file.renew(number)
        return None

    def remove_leftovers(self) -> None:
        """Only those of repeated stages: the stage that is taken up needs its own."""
        assert self.run_file is not None
        for stage in self.run_file.dropped:
            for job, copy_id in stage.copied_jobs():
                self._delete_copy(job, copy_id)

    def leave(self) -> None:
        self._site.leave()

    def discard(self) -> None:
        assert self.run_file is not None
        stages = [stage for _, stage in sorted(self.run_file.stages.items())]
        phases = [Phase(name, 0) for stage in stages for name in stage.phases if name not in self.run_file.stored]
        # those that depend on others were submitted later
        self._site.cancel(phases[::-1])
        for stage in stages:
            for job, copy_id in stage.copied_jobs():
                self._delete_copy(job, copy_id)
                for slot in range(1, len(division_of(self._arguments, len(stage.jobs))[0]) + 1):
                    self._uses_tree(job, slot)
        self.close()

    def _build_and_run(
        self,
        works: Sequence[Work],
        on_state: StateCallback,
        build_ended: ResultCallback,
        built: List[Work],
        ended: ResultCallback,
    ) -> None:
        """Build ``works`` and run those that ``build_ended`` adds to ``built``. The runs are submitted along with the
        builds and follow them."""
        builds = [replace(w, job=replace(w.job, kind=JobKind.COMPILE, keep_tree=True)) for w in works]
        # a candidate waits for its run, so it needs a copy of its own
        arguments = replace(self._arguments, kept_build_trees=False)
        with self._cancelled_on_error(built):
            build = self._submit(builds, "build", False, arguments, on_state, build_ended)
            run = self._submit_after(build, works, "run", on_state, ended)
            runs = [run] if run else []
            lost = self._finish(build)
            if lost:
                self._prepare_again(lost, build, "build_again")
                again = [replace(work, built_copy=None) for work in lost]
                rebuild = self._submit(again, "build_again", False, arguments, on_state, build_ended)
                if run is not None:
                    indices = {work.index for work in again}
                    # these follow their second build now
                    run.works = [w for w in run.works if w.index not in indices]
                    rerun = self._submit_after(
                        rebuild, [w for w in works if w.index in indices], "run_rebuilt", on_state, ended
                    )
                    runs += [rerun] if rerun else []
                self._give_up(self._finish(rebuild), rebuild)
            built.sort(key=lambda work: work.index)

            for array in list(runs):
                array.expect(built)
                if not array.missing:
                    # it would wait for a node of its own for nothing
                    print_line("  Nothing was built that these runs could execute.")
                    self._site.cancel([array.phase])
                    self._store(array)
                    runs.remove(array)
            covered = {work.index for array in runs for work in array.works}
            later = [work for work in built if work.index not in covered]
            if later:
                # not "run": the directory of a refused submission is there already
                runs.append(self._submit(later, "run_later", True, self._arguments, on_state, ended))
            missing = [work for array in runs for work in self._finish(array)]
            if missing:
                first = next(a for a in runs if any(w.index == missing[0].index for w in a.works))
                self._run_again(missing, first, "run", self._arguments, on_state, ended)

    def _run_phase(
        self,
        works: Sequence[Work],
        phase: str,
        on_state: StateCallback,
        on_result: ResultCallback,
    ) -> None:
        """Execute ``works`` as one array and report a result for each. A "run" reserves its nodes."""
        if not works:
            return
        exclusive = phase == "run"
        with self._cancelled_on_error([]):
            array = self._submit(works, phase, exclusive, self._arguments, on_state, on_result)
            lost = self._finish(array)
            if lost:
                self._run_again(lost, array, phase, self._arguments, on_state, on_result)

    def _run_again(
        self,
        lost: List[Work],
        first: _Array,
        phase: str,
        arguments: AutotunerArguments,
        on_state: StateCallback,
        on_result: ResultCallback,
    ) -> None:
        """Submit the candidates without a result of ``first`` once more."""
        self._prepare_again(lost, first, phase + "_again")
        again = [replace(work, built_copy=None) for work in lost]
        array = self._submit(again, phase + "_again", first.exclusive, arguments, on_state, on_result)
        self._give_up(self._finish(array), array)

    def _prepare_again(self, lost: Sequence[Work], array: _Array, name: str) -> None:
        if self.run_file and self._phase_name(name) in self.run_file.stages[self._stage_count].phases:
            return  # by an earlier process; the copies are those of the second attempt
        logger.warning(
            "The Slurm jobs ended without the results of "
            + str(len(lost))
            + " candidate(s) (a node failure, or the time or memory limit of the Slurm job). They are "
            "submitted once more. Logs: " + array.phase.logs
        )
        # built anew: the first attempt may have deleted or damaged the copies
        for work in lost:
            self._delete_copy(work.job, work.copy_id)

    def _give_up(self, missing: Sequence[Work], array: _Array) -> None:
        """Report the candidates that have no result after the second attempt."""
        if not missing:
            return
        for work in missing:
            self._delete_copy(work.job, work.copy_id)
        self._keep_logs = True
        problem = (
            str(len(missing))
            + " candidate(s) without a result, see the logs in "
            + array.phase.logs
            + ". Do the limits of the Slurm jobs (time, memory) suffice for a whole package?"
        )
        if self._arguments.compile_only:
            # a build without a verdict must not be reported as one that failed
            raise SlurmError(problem)
        logger.error(problem)
        for work in missing:
            nothing = ExecutionResult(0.0, 1, False, False)
            array.on_result(work.index, JobResult(work.job, nothing, "", lost=True))

    def _submit(
        self,
        works: Sequence[Work],
        name: str,
        exclusive: bool,
        arguments: AutotunerArguments,
        on_state: StateCallback,
        on_result: ResultCallback,
        after: Optional[_Array] = None,
    ) -> _Array:
        """Submit ``works`` as one job array. ``after``: the array that builds them, which it waits for."""
        divided, parallel = division_of(arguments, len(works))
        packages = []
        for number, positions in enumerate(divided):
            # not 0, the tree of the project manager: a build made there on this machine may not suit the nodes
            slot = number + 1
            for position in positions:
                self._uses_tree(works[position].job, slot)
            # the first trees serve the next stages; with many packages, the others would only take space
            packages.append(Package(arguments, [works[p] for p in positions], slot, number >= parallel))

        phase = Phase(self._phase_name(name), len(packages))
        missing = {} if after else {work.index: work for work in works}
        array = _Array(phase, exclusive, list(works), missing, on_state, on_result, after.phase.name if after else None)
        # before it is submitted: an interrupt may be raised when the submission has ended
        self._live.append(array)
        if self.run_file is not None:
            self.run_file.submitting(self._stage_count, phase.name)
        job = self._site.submit(phase, packages, exclusive, parallel, array.after)
        if self.run_file is not None:
            self.run_file.was_submitted(phase.name)
        print_line(
            "  Slurm job "
            + job.job_id
            + (" (runs, exclusive nodes" if exclusive else " (builds")
            + (", after the builds" if after else "")
            + "): "
            + str(len(packages))
            + " package(s) of up to "
            + str(max(len(package.works) for package in packages))
            + " candidate(s)"
            + (", " + str(parallel) + " at a time" if parallel < len(packages) else "")
        )
        return array

    def _submit_after(
        self,
        builds: _Array,
        works: Sequence[Work],
        name: str,
        on_state: StateCallback,
        on_result: ResultCallback,
    ) -> Optional[_Array]:
        """The runs of ``works``, which depend on their ``builds``; None if Slurm does not take them, e.g. because of a
        limit on submitted jobs: they are then submitted when the builds have ended."""
        try:
            return self._submit(works, name, True, self._arguments, on_state, on_result, builds)
        except SlurmUnknown:
            raise
        except SlurmError as error:
            self._live.pop()
            print_line("  The runs are submitted after the builds: " + str(error).partition("\n")[0])
            return None

    def _finish(self, array: _Array) -> List[Work]:
        """Wait for ``array`` and store its records; returns the works without a result."""
        self._wait(array)
        self._store(array)
        return list(array.missing.values())

    def _store(self, array: _Array) -> None:
        self._live.remove(array)
        if self.run_file is None:
            self._site.store_records(array.phase)
        elif array.phase.name not in self.run_file.stored:
            self._site.store_records(array.phase)
            self.run_file.records_stored(array.phase.name)

    @contextmanager
    def _cancelled_on_error(self, built: List[Work]) -> Iterator[None]:
        """Whatever ends the block early (Ctrl-C, an error of Slurm), no array is left behind, unless the search is to
        be resumed."""
        try:
            yield
        except BaseException as error:
            if self._is_left(error):
                self._live.clear()
                raise
            live = list(self._live)
            try:
                # the runs first: they would start as soon as their builds are cancelled
                ordered = sorted(live, key=lambda array: not array.exclusive)
                # a second Ctrl-C must not keep it from cancelling
                with deferred_interrupt():
                    cancelled = self._site.cancel([array.phase for array in ordered]) if ordered else []
                # the builds first: what was run is known from them
                for array in live:
                    if array.phase in cancelled:
                        if array.after:
                            array.expect(built)
                        self._collect(array)
            finally:
                for array in live:
                    self._store(array)
            raise

    def _collect(self, array: _Array) -> Update:
        update = self._site.poll(array.phase)
        for index, state in update.states.items():
            if index in array.missing:
                array.on_state(index, state)
        for index, outcome in update.results.items():
            # not expected if the run saw a build the tuner gave up on
            if array.missing.pop(index, None) is None:
                continue
            self._check_node(outcome, array.exclusive)
            array.on_result(index, replace(outcome.result, host=outcome.host))
        return update

    def _wait(self, array: _Array) -> None:
        """Until all packages have ended, or Slurm does not know them any more."""
        reporter = get_active_reporter()
        kind = "run" if array.exclusive else "build"
        ended_since: Optional[float] = None
        last: Optional[QueueState] = None
        reasons: Set[str] = set()
        # ours, not worth a word
        if array.after:
            reasons.add("Dependency")
        while True:
            update = self._collect(array)
            if update.ended and not array.missing:
                return
            now = time.time()
            state = update.queue
            if state is not None:
                if state.running + state.waiting > 0:
                    ended_since = None
                elif ended_since is None:
                    ended_since = now
                if state != last and reporter is not None:
                    reporter.packages(self._stage_count, kind, state.running, state.waiting, state.reason)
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
            stop_unwatched()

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
