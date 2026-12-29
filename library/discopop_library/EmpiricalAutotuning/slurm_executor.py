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
import os
import pickle
import platform
import shlex
import shutil
import signal
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import (
    project_manager_arguments,
    uses_kept_build_trees,
)
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.executor import (
    Executor,
    Job,
    JobKind,
    JobResult,
    ResultCallback,
    Stage,
    StateCallback,
    delete_extra_tree,
    packages_of,
    print_at_end,
    print_line,
    run_job,
    tree_of,
)
from discopop_library.EmpiricalAutotuning.output.progress import get_active_reporter
from discopop_library.EmpiricalAutotuning.slurm import JobArray, QueueState, SlurmError, submit_array
from discopop_library.EmpiricalAutotuning.slurm_header import (
    JobFile,
    Option,
    SlurmHeader,
    job_file,
    log_folder,
    parse_options,
    required_options,
)
from discopop_library.GlobalLogger.setup import setup_logger
from discopop_library.ProjectManager.configurations.builds import builds_dir_of
from discopop_library.ProjectManager.configurations.execution import merge_execution_records

logger = logging.getLogger("Autotuner")

POLL_SECONDS = 1.0
QUERY_SECONDS = 10.0
# files written on a node may appear late on a shared file system
GRACE_SECONDS = 75.0


@dataclass(frozen=True)
class Work:
    """A job of the stage as one array has to execute it."""

    index: int
    job: Job
    # of its copy of the project
    copy_id: int
    # the copy in which it was built already
    built_copy: Optional[str] = None


@dataclass(frozen=True)
class Package:
    """What a Slurm job has to do."""

    arguments: AutotunerArguments
    works: List[Work]
    # the build tree, and whether to delete it at the end
    slot: int
    delete_tree: bool


@dataclass(frozen=True)
class NodeResult:
    result: JobResult
    host: str
    cpu: str
    cpus: int


def division_of(arguments: AutotunerArguments, jobs: int) -> Tuple[List[List[int]], int]:
    """The packages of a stage with ``jobs`` jobs (indices) and how many of them may run at the same time."""
    if arguments.jobs_per_package is None:
        packages = packages_of(jobs, arguments.max_packages)
        return packages, len(packages)
    packages = packages_of(jobs, -(-jobs // arguments.jobs_per_package))
    return packages, min(len(packages), arguments.max_parallel or len(packages))


def job_file_of(
    arguments: AutotunerArguments, exclusive: bool, required: Sequence[Option], directory: str, command: str
) -> JobFile:
    """The job file of an array whose files are in ``directory``."""
    return job_file(
        SlurmHeader(arguments.slurm_header, arguments.slurm_build_header),
        exclusive,
        parse_options(shlex.split(options_of(arguments, exclusive))),
        required,
        os.path.abspath(arguments.project_path),
        os.path.join(directory, "log_%a.txt"),
        command,
    )


def options_of(arguments: AutotunerArguments, exclusive: bool) -> str:
    """Those of the command line."""
    return arguments.slurm_options + ("" if exclusive else " " + arguments.slurm_build_options)


class SlurmExecutor(Executor):
    def __init__(self, arguments: AutotunerArguments, get_unique_configuration_id: Callable[[], int]) -> None:
        super().__init__(arguments)
        self._get_unique_configuration_id = get_unique_configuration_id
        run = time.strftime("%Y-%m-%d_%H-%M-%S_") + str(os.getpid())
        self._directory = Path(
            builds_dir_of(os.path.abspath(arguments.project_path) + "/.discopop/project"), "slurm", run
        )
        self._keep_directory = False
        # where the last array writes its output
        self._logs = str(self._directory)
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
                    self._discard(build)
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
                "submitted once more. Logs: " + self._logs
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
        self._keep_directory = True
        problem = (
            str(len(missing))
            + " candidate(s) without a result, see the logs in "
            + self._logs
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
        directory = self._directory / ("stage_" + str(self._stage_count) + "_" + phase + suffix)
        directory.mkdir(parents=True)
        packages, parallel = division_of(arguments, len(works))
        for number, positions in enumerate(packages):
            # not 0, the tree of the project manager: a build made there on this machine may not suit the nodes
            slot = number + 1
            for position in positions:
                self._uses_tree(works[position].job, slot)
            package_arguments = replace(
                arguments,
                dot_dp_path=os.path.abspath(arguments.dot_dp_path),
                execution_records=str(directory / ("records_" + str(number))),
            )
            # the first trees serve the next stages; with many packages, the others would only take space
            package = Package(package_arguments, [works[p] for p in positions], slot, number >= parallel)
            _write(directory / ("package_" + str(number)), package)
        script = directory / "package.sh"
        # neither the working directory nor the environment of the tuner can be relied on, and a PYTHONPATH would also
        # affect the programs of the project
        paths = [os.path.abspath(path) for path in sys.path if path]
        start = "import sys; sys.path[:0] = " + repr(paths) + "; from " + __name__ + " import main; main(*sys.argv[1:])"
        command = shlex.join(["exec", sys.executable, "-c", start, str(directory)]) + ' "$SLURM_ARRAY_TASK_ID"'
        required = required_options(exclusive, len(packages), parallel)
        file = job_file_of(arguments, exclusive, required, str(directory), command)
        script.write_text(file.text)
        for warning in file.warnings:
            self._warn_once(warning, "Header of the job file: " + warning)
        for path in file.logs:
            _create_folder(log_folder(path))
        self._logs = ", ".join(file.logs)

        missing = {work.index: work for work in works}
        states: Dict[int, str] = {}

        def collect() -> None:
            for name in sorted(os.listdir(directory)):
                kind, _, number = name.partition("_")
                if kind not in ("state", "result") or int(number) not in missing:
                    continue
                index = int(number)
                if kind == "state":
                    state = (directory / name).read_text()
                    if states.get(index) != state:
                        states[index] = state
                        on_state(index, state)
                else:
                    del missing[index]
                    outcome: NodeResult = pickle.loads((directory / name).read_bytes())
                    self._check_node(outcome, exclusive)
                    on_result(index, replace(outcome.result, host=outcome.host))

        array: Optional[JobArray] = None
        try:
            with _deferred_interrupt():
                array = submit_array(str(script), required, options_of(arguments, exclusive))
            print_line(
                "  Slurm job "
                + array.job_id
                + (" (runs, exclusive nodes): " if exclusive else " (builds): ")
                + str(len(packages))
                + " package(s) of up to "
                + str(max(len(package) for package in packages))
                + " candidate(s)"
                + (", " + str(parallel) + " at a time" if parallel < len(packages) else "")
            )
            self._wait(array, phase, directory, len(packages), missing, collect)
        except BaseException:
            if array is not None:
                with _deferred_interrupt():
                    self._cancel(array)
                collect()
            raise
        finally:
            records = sorted(str(path) for path in directory.glob("records_*"))
            merge_execution_records(project_manager_arguments(self._arguments, None), records)
        return list(missing.values())

    def _wait(
        self,
        array: JobArray,
        phase: str,
        directory: Path,
        packages: int,
        missing: Dict[int, Work],
        collect: Callable[[], None],
    ) -> None:
        """Until all packages have ended, or Slurm does not know them any more."""
        reporter = get_active_reporter()
        next_query = 0.0
        ended_since: Optional[float] = None
        last: Optional[QueueState] = None
        reasons: Set[str] = set()
        while True:
            # looked at before the results, which are written earlier
            ended = len(list(directory.glob("done_*"))) == packages
            collect()
            if ended and not missing:
                return
            now = time.time()
            if now >= next_query and not ended:
                next_query = now + QUERY_SECONDS
                state = array.query()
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
            if ended and ended_since is None:
                ended_since = now
            if ended_since is not None and now - ended_since > GRACE_SECONDS:
                return
            time.sleep(POLL_SECONDS)

    def _cancel(self, array: JobArray) -> None:
        """Cancel the array and wait until its programs have ended, so that their files can be deleted."""
        print_at_end("  Cancelling the Slurm job " + array.job_id + "...")
        cancelled = array.cancel()
        deadline = time.time() + 90  # Slurm kills what does not end by itself, after 30 s by default
        while time.time() < deadline:
            state = array.query()
            if state is not None and state.running + state.waiting == 0:
                return
            if not cancelled:
                cancelled = array.cancel()
            time.sleep(POLL_SECONDS)
        logger.error("The Slurm job may still be there; check with: squeue -j" + array.job_id)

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

    def close(self) -> None:
        super().close()
        if not self._keep_directory:
            shutil.rmtree(self._directory, ignore_errors=True)


@contextmanager
def _deferred_interrupt() -> Iterator[None]:
    """Hold back a Ctrl-C until the block has ended: it must not separate a submitted job from its id."""
    received: List[int] = []
    previous = signal.signal(signal.SIGINT, lambda number, _frame: received.append(number))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
    if received:
        raise KeyboardInterrupt


def _create_folder(folder: str) -> None:
    """Slurm does not create the folder of the output: the job would fail without a word."""
    try:
        if folder:
            os.makedirs(folder, exist_ok=True)
    except OSError as error:
        raise SlurmError("The folder for the output of the Slurm jobs cannot be created: " + str(error))


def _write(path: Path, content: Any) -> None:
    temporary = path.with_name("tmp." + path.name)
    temporary.write_bytes(content.encode() if isinstance(content, str) else pickle.dumps(content))
    os.replace(temporary, path)


# ── on the node ──────────────────────────────────────────────────────────────


def _cpu_model() -> str:
    try:
        with open("/proc/cpuinfo") as f:
            return next(line.split(":", 1)[1].strip() for line in f if line.startswith("model name"))
    except (OSError, StopIteration):
        return platform.machine()


def _terminated(_number: int, _frame: Any) -> None:
    """scancel or the time limit of the Slurm job: end the running script and clean up like after a Ctrl-C."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt


def run_package(directory: Path, number: str) -> None:
    package: Package = pickle.loads((directory / ("package_" + number)).read_bytes())
    arguments = package.arguments
    os.chdir(arguments.dot_dp_path)
    setup_logger(arguments)
    host, cpu, cpus = platform.node(), _cpu_model(), len(os.sched_getaffinity(0))
    for work in package.works:

        def on_state(state: str, work: Work = work) -> None:
            # the preparations of a candidate that was built are none
            if work.built_copy is None or state not in ("preparing", "building"):
                _write(directory / ("state_" + str(work.index)), state)

        try:
            result = run_job(
                arguments,
                work.job,
                lambda work=work: work.copy_id,  # type: ignore[misc]
                on_state,
                slot=package.slot,
                built_copy=work.built_copy,
            )
        except Exception:
            # the others can still be measured; the tuner notices the missing result
            logger.exception("The candidate " + str(list(work.job.suggestions)) + " could not be evaluated.")
            continue
        _write(directory / ("result_" + str(work.index)), NodeResult(result, host, cpu, cpus))
    if package.delete_tree:
        for key in {
            tree_of(arguments, work.job, package.slot)
            for work in package.works
            if uses_kept_build_trees(arguments, work.job.settings)
        }:
            delete_extra_tree(arguments, key)
    _write(directory / ("done_" + number), "")


def main(directory: str, number: str) -> None:
    """The program of a Slurm job."""
    signal.signal(signal.SIGTERM, _terminated)
    try:
        run_package(Path(directory), number)
    except KeyboardInterrupt:
        sys.exit(130)
