# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Where the Slurm jobs of the autotuner are submitted and how their files are reached (slurm_executor.py)."""

import logging
import os
import shlex
import shutil
import signal
import sys
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Set

from discopop_library.EmpiricalAutotuning import package as package_module
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import project_manager_arguments
from discopop_library.EmpiricalAutotuning.executor import Job, delete_extra_tree, print_at_end
from discopop_library.EmpiricalAutotuning.package import NodeResult, Package, write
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
from discopop_library.ProjectManager.configurations.builds import BuildKey, builds_dir_of
from discopop_library.ProjectManager.configurations.copying import project_copy_path_of
from discopop_library.ProjectManager.configurations.execution import merge_execution_records

logger = logging.getLogger("Autotuner")

POLL_SECONDS = 1.0
QUERY_SECONDS = 10.0


@dataclass
class Update:
    """What is new since the last question."""

    # the index of a job in its stage -> the state it entered, its result
    states: Dict[int, str] = field(default_factory=dict)
    results: Dict[int, NodeResult] = field(default_factory=dict)
    # whether all packages have ended by themselves
    ended: bool = False
    # None: not asked, or no answer
    queue: Optional[QueueState] = None


class Site(ABC):
    """A place with Slurm. One array of packages at a time."""

    # how long to wait between two calls of poll()
    poll_seconds: float
    # where the last array writes its output
    logs: str

    @abstractmethod
    def submit(self, name: str, packages: Sequence[Package], exclusive: bool, parallel: int) -> JobArray:
        """Submit ``packages`` as one job array, of which ``parallel`` run at the same time."""

    @abstractmethod
    def poll(self) -> Update:
        """Ask for the array submitted last."""

    @abstractmethod
    def cancel(self) -> bool:
        """Cancel the array submitted last and wait until its programs have ended, so that their files can be deleted.
        False if none was submitted."""

    @abstractmethod
    def store_records(self) -> None:
        """Add the executions of the last array to those of the project."""

    @abstractmethod
    def delete_copy(self, job: Job, copy_id: int) -> None:
        """Delete the copy of the project a job may have left behind."""

    @abstractmethod
    def close(self, trees: Set[BuildKey], keep_logs: bool) -> None:
        """Delete the build trees ``trees`` and what was exchanged."""


class LocalSite(Site):
    """This computer can submit Slurm jobs and shares its files with the nodes."""

    def __init__(
        self, arguments: AutotunerArguments, warn: Callable[[str], None], directory: Optional[Path] = None
    ) -> None:
        """``directory`` is where files are exchanged with the nodes, by default a new one in the project."""
        self._arguments = arguments
        self._warn = warn
        run = time.strftime("%Y-%m-%d_%H-%M-%S_") + str(os.getpid())
        builds = builds_dir_of(os.path.abspath(arguments.project_path) + "/.discopop/project")
        self._directory = directory or Path(builds, "slurm", run)
        self.poll_seconds = POLL_SECONDS
        self.logs = str(self._directory)
        # see submit_array()
        self.header_place = ""
        self._array: Optional[JobArray] = None
        # of the last array
        self._phase = self._directory
        self._packages = 0
        self._next_query = 0.0
        self._states: Dict[int, str] = {}
        self._reported: Set[int] = set()

    def submit(self, name: str, packages: Sequence[Package], exclusive: bool, parallel: int) -> JobArray:
        self._array = None
        self._phase = directory = self._directory / name
        self._packages, self._next_query, self._states, self._reported = len(packages), 0.0, {}, set()
        directory.mkdir(parents=True)
        for number, package in enumerate(packages):
            arguments = replace(
                package.arguments,
                dot_dp_path=os.path.abspath(package.arguments.dot_dp_path),
                execution_records=str(directory / ("records_" + str(number))),
            )
            write(directory / ("package_" + str(number)), replace(package, arguments=arguments).to_json())
        script = directory / "package.sh"
        # neither the working directory nor the environment of the tuner can be relied on, and a PYTHONPATH would also
        # affect the programs of the project
        paths = [os.path.abspath(path) for path in sys.path if path]
        start = "import sys; sys.path[:0] = " + repr(paths)
        start += "; from " + package_module.__name__ + " import main; main(*sys.argv[1:])"
        command = shlex.join(["exec", sys.executable, "-c", start, str(directory)]) + ' "$SLURM_ARRAY_TASK_ID"'
        required = required_options(exclusive, len(packages), parallel)
        file = job_file_of(self._arguments, exclusive, required, str(directory), command)
        script.write_text(file.text)
        for warning in file.warnings:
            self._warn("Header of the job file: " + warning)
        for path in file.logs:
            _create_folder(log_folder(path))
        self.logs = ", ".join(file.logs)
        with deferred_interrupt():
            self._array = submit_array(str(script), required, options_of(self._arguments, exclusive), self.header_place)
        return self._array

    def resume(self, phase: Path, array: Optional[JobArray], packages: int, known: Sequence[int], query: bool) -> None:
        """Go on with an array submitted by another process, whose files are in ``phase``. The results ``known`` are not
        reported again; ``query``: whether the next poll() asks Slurm."""
        self._array, self._phase, self._packages, self._reported = array, phase, packages, set(known)
        self._next_query = 0.0 if query else float("inf")

    def poll(self) -> Update:
        # looked at before the results, which are written earlier
        update = Update(ended=len(list(self._phase.glob("done_*"))) == self._packages)
        for name in sorted(os.listdir(self._phase)):
            kind, _, number = name.partition("_")
            if kind not in ("state", "result") or int(number) in self._reported:
                continue
            index, text = int(number), (self._phase / name).read_text()
            if kind == "result":
                self._reported.add(index)
                update.results[index] = NodeResult.from_json(text)
            elif self._states.get(index) != text:
                self._states[index] = update.states[index] = text
        if self._array is not None and not update.ended and time.time() >= self._next_query:
            self._next_query = time.time() + QUERY_SECONDS
            update.queue = self._array.query()
        return update

    def cancel(self) -> bool:
        if self._array is None:
            return False
        with deferred_interrupt():
            self._cancel(self._array)
        return True

    def _cancel(self, array: JobArray) -> None:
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

    def store_records(self) -> None:
        records = sorted(str(path) for path in self._phase.glob("records_*"))
        merge_execution_records(project_manager_arguments(self._arguments, None), records)

    def delete_copy(self, job: Job, copy_id: int) -> None:
        configuration = job.configuration or self._arguments.configuration
        path = project_copy_path_of(self._arguments.project_path, configuration, job.settings, copy_id)
        shutil.rmtree(path, ignore_errors=True)

    def close(self, trees: Set[BuildKey], keep_logs: bool) -> None:
        for key in trees:
            delete_extra_tree(self._arguments, key)
        if not keep_logs:
            shutil.rmtree(self._directory, ignore_errors=True)


def job_file_of(
    arguments: AutotunerArguments,
    exclusive: bool,
    required: Sequence[Option],
    directory: str,
    command: str,
    root: str = "",
) -> JobFile:
    """The job file of an array whose files are in ``directory``. ``root`` is the project if it is on a cluster."""
    return job_file(
        SlurmHeader(arguments.slurm_header, arguments.slurm_build_header),
        exclusive,
        parse_options(shlex.split(options_of(arguments, exclusive))),
        required,
        root or os.path.abspath(arguments.project_path),
        os.path.join(directory, "log_%a.txt"),
        command,
        expand_home=not root,
    )


def options_of(arguments: AutotunerArguments, exclusive: bool) -> str:
    """Those of the command line."""
    return arguments.slurm_options + ("" if exclusive else " " + arguments.slurm_build_options)


@contextmanager
def deferred_interrupt() -> Iterator[None]:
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
