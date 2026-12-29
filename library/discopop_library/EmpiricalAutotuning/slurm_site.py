# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Where the Slurm jobs of the autotuner are submitted and how their files are reached (slurm_executor.py)."""

import json
import logging
import os
import shlex
import shutil
import signal
import sys
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from discopop_library.EmpiricalAutotuning import package as package_module
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import project_manager_arguments
from discopop_library.EmpiricalAutotuning.executor import Job, delete_extra_tree, print_at_end
from discopop_library.EmpiricalAutotuning.package import NodeResult, Package, write
from discopop_library.EmpiricalAutotuning.slurm import JobArray, QueueState, SlurmError, SlurmUnknown, submit_array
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
# in the directory of a phase: what became of its submission
SUBMITTED = "submitted"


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


@dataclass
class Phase:
    """One job array of a stage. Everything else about it is in its exchange directory, so that a phase submitted by an
    earlier process is picked up with its name, number of packages and the results known already."""

    name: str
    packages: int
    # the indices of the jobs whose results were reported
    known: Set[int] = field(default_factory=set)
    # where it writes its output; filled by submit() or poll()
    logs: str = ""
    # of the questions asked so far
    states: Dict[int, str] = field(default_factory=dict)
    next_query: float = 0.0


def new_exchange_name() -> str:
    """The name of the directory in which a search exchanges files with its Slurm jobs."""
    return time.strftime("%Y-%m-%d_%H-%M-%S_") + str(os.getpid())


class Site(ABC):
    """A place with Slurm."""

    # how long to wait between two calls of poll()
    poll_seconds: float

    @abstractmethod
    def submit(
        self,
        phase: Phase,
        packages: Sequence[Package],
        exclusive: bool,
        parallel: int,
        after: Optional[str] = None,
    ) -> JobArray:
        """Submit ``packages`` as one job array, of which ``parallel`` run at the same time. ``after``: the name of the
        phase that builds their candidates; the array starts when that one has ended."""

    @abstractmethod
    def poll(self, phase: Phase) -> Update:
        """Ask for a submitted phase."""

    @abstractmethod
    def cancel(self, phases: Sequence[Phase]) -> List[Phase]:
        """Cancel the arrays of ``phases`` in this order, i.e. those that depend on others first, and wait until their
        programs have ended, so that their files can be deleted. Returns those that were submitted."""

    @abstractmethod
    def store_records(self, phase: Phase) -> None:
        """Add the executions of a phase to those of the project."""

    @abstractmethod
    def usable(self, names: Sequence[str]) -> bool:
        """Whether a stage can go on with its phases ``names``, submitted by an earlier process: everything about them
        is still there. If the last one was refused, it can be submitted again."""

    def leave(self) -> None:
        """Instead of :meth:`close`: another process goes on with the search."""

    @abstractmethod
    def delete_copy(self, job: Job, copy_id: int) -> None:
        """Delete the copy of the project a job may have left behind."""

    @abstractmethod
    def close(self, trees: Set[BuildKey], keep_logs: bool) -> None:
        """Delete the build trees ``trees`` and what was exchanged."""


class LocalSite(Site):
    """This computer can submit Slurm jobs and shares its files with the nodes."""

    def __init__(
        self,
        arguments: AutotunerArguments,
        warn: Callable[[str], None],
        directory: Optional[Path] = None,
        run: str = "",
    ) -> None:
        """``directory`` is where files are exchanged with the nodes, by default one in the project that is named
        ``run``."""
        self._arguments = arguments
        self._warn = warn
        run = run or new_exchange_name()
        builds = builds_dir_of(os.path.abspath(arguments.project_path) + "/.discopop/project")
        self._directory = directory or Path(builds, "slurm", run)
        self.poll_seconds = POLL_SECONDS
        # see submit_array()
        self.header_place = ""

    def submitted(self, name: str) -> Dict[str, Any]:
        """What became of the submission of the phase ``name``; empty if nothing is noted."""
        try:
            answer: Dict[str, Any] = json.loads((self._directory / name / SUBMITTED).read_text())
        except FileNotFoundError:
            return {}
        return answer

    def _array_of(self, name: str) -> Optional[JobArray]:
        array = self.submitted(name).get("array")
        return None if array is None else JobArray(**array)

    def submit(
        self,
        phase: Phase,
        packages: Sequence[Package],
        exclusive: bool,
        parallel: int,
        after: Optional[str] = None,
    ) -> JobArray:
        """An array that an earlier process submitted is not submitted again."""
        directory = self._directory / phase.name
        noted = self.submitted(phase.name)
        if "error" in noted:
            raise (SlurmUnknown if noted["unknown"] else SlurmError)(noted["error"])
        if noted:
            phase.logs = noted["logs"]
            return JobArray(**noted["array"])
        with deferred_interrupt():
            directory.mkdir(parents=True)
            warnings: List[str] = []
            try:
                array, clusters = self._submit(directory, phase, packages, exclusive, parallel, after, warnings)
            except Exception as error:  # noted for those who ask later
                noted = {"error": str(error), "unknown": isinstance(error, SlurmUnknown)}
                write(directory / SUBMITTED, json.dumps(noted))
                raise
            noted = {"array": asdict(array), "logs": phase.logs, "warnings": warnings, "after": after}
            noted["clusters"] = clusters
            write(directory / SUBMITTED, json.dumps(noted))
        return array

    def _submit(
        self,
        directory: Path,
        phase: Phase,
        packages: Sequence[Package],
        exclusive: bool,
        parallel: int,
        after: Optional[str],
        warnings: List[str],
    ) -> Tuple[JobArray, str]:
        """The array, and the clusters (--clusters) it asked for."""
        builds = None if after is None else self._array_of(after)
        if after is not None and builds is None:
            raise SlurmError("There is no Slurm job of the builds to wait for.")
        for number, package in enumerate(packages):
            arguments = replace(
                package.arguments,
                dot_dp_path=os.path.abspath(package.arguments.dot_dp_path),
                execution_records=str(directory / ("records_" + str(number))),
            )
            package = replace(
                package, arguments=arguments, builds=None if after is None else str(self._directory / after)
            )
            write(directory / ("package_" + str(number)), package.to_json())
        script = directory / "package.sh"
        # neither the working directory nor the environment of the tuner can be relied on, and a PYTHONPATH would also
        # affect the programs of the project
        paths = [os.path.abspath(path) for path in sys.path if path]
        start = "import sys; sys.path[:0] = " + repr(paths)
        start += "; from " + package_module.__name__ + " import main; main(*sys.argv[1:])"
        command = shlex.join(["exec", sys.executable, "-c", start, str(directory)]) + ' "$SLURM_ARRAY_TASK_ID"'
        required = required_options(exclusive, len(packages), parallel)
        if builds is not None:
            # not afterok: a candidate that does not compile must not keep the others from being run
            required.append(Option("dependency", "afterany:" + builds.job_id))
        options = options_of(self._arguments, exclusive)
        file = job_file_of(self._arguments, exclusive, required, str(directory), command)
        clusters = _cluster_of(file, options)
        # a job id says nothing to another cluster; of several, sbatch may choose another one for each array
        if builds is not None and after is not None:
            if clusters != self.submitted(after)["clusters"] or clusters not in ("", builds.cluster):
                raise SlurmError("A Slurm job cannot depend on one of another cluster.")
        script.write_text(file.text)
        for warning in file.warnings:
            warnings.append("Header of the job file: " + warning)
            self._warn(warnings[-1])
        for path in file.logs:
            _create_folder(log_folder(path))
        phase.logs = ", ".join(file.logs)
        return submit_array(str(script), required, options, self.header_place), clusters

    def poll(self, phase: Phase) -> Update:
        directory = self._directory / phase.name
        # looked at before the results, which are written earlier
        update = Update(ended=len(list(directory.glob("done_*"))) == phase.packages)
        for name in sorted(os.listdir(directory)):
            kind, _, number = name.partition("_")
            if kind not in ("state", "result") or int(number) in phase.known:
                continue
            index, text = int(number), (directory / name).read_text()
            if kind == "result":
                phase.known.add(index)
                update.results[index] = NodeResult.from_json(text)
            elif phase.states.get(index) != text:
                phase.states[index] = update.states[index] = text
        phase.logs = phase.logs or self.submitted(phase.name).get("logs", "")
        array = self._array_of(phase.name)
        if array is not None and not update.ended and time.time() >= phase.next_query:
            phase.next_query = time.time() + QUERY_SECONDS
            update.queue = array.query()
        return update

    def cancel(self, phases: Sequence[Phase]) -> List[Phase]:
        submitted = [(phase, array) for phase in phases if (array := self._array_of(phase.name)) is not None]
        # all under one: a second Ctrl-C must not separate the arrays
        with deferred_interrupt():
            _cancel_arrays([array for _, array in submitted])
        return [phase for phase, _ in submitted]

    def usable(self, names: Sequence[str]) -> bool:
        last = self._directory / names[-1]
        if not all((self._directory / name / SUBMITTED).exists() for name in names[:-1]):
            return False
        if not last.exists():
            return len(names) > 1
        noted = self.submitted(names[-1])
        if noted and "error" not in noted:
            return True
        shutil.rmtree(last)
        # Killed while submitting, or sbatch did not say: there may be a job nobody knows. It ends at once without its
        # files, so nothing else may get their names.
        return bool(noted) and not noted["unknown"]

    def store_records(self, phase: Phase) -> None:
        records = sorted(str(path) for path in (self._directory / phase.name).glob("records_*"))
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


def _cancel_arrays(arrays: Sequence[JobArray]) -> None:
    for array in arrays:
        print_at_end("  Cancelling the Slurm job " + array.job_id + "...")
    cancelled = [array.cancel() for array in arrays]
    deadline = time.time() + 90  # Slurm kills what does not end by itself, after 30 s by default
    for number, array in enumerate(arrays):
        while True:
            state = array.query()
            if state is not None and state.running + state.waiting == 0:
                break
            if time.time() > deadline:
                logger.error("The Slurm job may still be there; check with: squeue -j" + array.job_id)
                break
            if not cancelled[number]:
                cancelled[number] = array.cancel()
            time.sleep(POLL_SECONDS)


def _cluster_of(file: JobFile, options: str) -> str:
    """The cluster (--clusters) the job file and the options of the command line ask for; "" if none."""
    given = parse_options(shlex.split(options))
    for line in file.text.splitlines():
        if line.startswith("#SBATCH "):
            given = parse_options(shlex.split(line[len("#SBATCH ") :], comments=True)) + given
    return next((option.value or "" for option in reversed(given) if option.name == "clusters"), "")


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
    """Hold back a Ctrl-C and what leaves the search (leaving.py) until the block has ended, also with an error: they
    must not separate a submitted job from its id."""
    received: List[int] = []
    numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {number: signal.getsignal(number) for number in numbers}
    for number in numbers:
        if previous[number] != signal.SIG_IGN:
            signal.signal(number, lambda number, _frame: received.append(number))
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        for received_number in received:
            os.kill(os.getpid(), received_number)


def _create_folder(folder: str) -> None:
    """Slurm does not create the folder of the output: the job would fail without a word."""
    try:
        if folder:
            os.makedirs(folder, exist_ok=True)
    except OSError as error:
        raise SlurmError("The folder for the output of the Slurm jobs cannot be created: " + str(error))
