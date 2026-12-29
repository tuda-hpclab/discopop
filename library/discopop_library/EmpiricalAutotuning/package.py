# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""What a Slurm job of the autotuner does (``--executor slurm``, slurm_executor.py): build and run a fixed list of
candidates, one after the other. It only knows its exchange directory, where it finds the package and leaves states and
results. These are JSON and not pickled: reading a file of another machine must not execute anything.
"""

import json
import logging
import os
import platform
import signal
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Optional

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import uses_kept_build_trees
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.executor import (
    Job,
    JobKind,
    JobResult,
    delete_extra_tree,
    run_job,
    tree_of,
)
from discopop_library.GlobalLogger.setup import setup_logger

logger = logging.getLogger("Autotuner")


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
    # the exchange directory of the phase that builds the candidates, if this one was submitted along with it: what
    # could not be built is skipped
    builds: Optional[str] = None

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @staticmethod
    def from_json(text: str) -> "Package":
        data = json.loads(text)
        data["arguments"] = AutotunerArguments(**data["arguments"])
        data["works"] = [Work(**{**work, "job": job_of(work["job"])}) for work in data["works"]]
        return Package(**data)


@dataclass(frozen=True)
class NodeResult:
    result: JobResult
    host: str
    cpu: str
    cpus: int

    def to_json(self) -> str:
        # not asdict() for all of it: ExecutionResult is no dataclass
        result = {**asdict(self.result), "execution": vars(self.result.execution)}
        return json.dumps({**vars(self), "result": result})

    @staticmethod
    def from_json(text: str) -> "NodeResult":
        data = json.loads(text)
        result = data["result"]
        result["job"] = job_of(result["job"])
        result["execution"] = ExecutionResult(**result["execution"])
        return NodeResult(**{**data, "result": JobResult(**result)})


def job_of(data: Dict[str, Any]) -> Job:
    return Job(**{**data, "suggestions": tuple(data["suggestions"]), "kind": JobKind(data["kind"])})


def write(path: Path, content: str) -> None:
    """The file appears complete or not at all; one that exists is kept until then."""
    temporary = path.with_name("tmp." + path.name)
    temporary.write_text(content)
    os.replace(temporary, path)


def _built_copy(builds: Path, index: int) -> Optional[str]:
    """Where the candidate was built; None if it was not."""
    try:
        text = (builds / ("result_" + str(index))).read_text()
    except FileNotFoundError:
        return None
    result = NodeResult.from_json(text).result
    return result.root_path if result.valid else None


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
    package = Package.from_json((directory / ("package_" + number)).read_text())
    arguments = package.arguments
    os.chdir(arguments.dot_dp_path)
    setup_logger(arguments)
    host, cpu, cpus = platform.node(), _cpu_model(), len(os.sched_getaffinity(0))
    for work in package.works:
        if package.builds is not None:
            built_copy = _built_copy(Path(package.builds), work.index)
            if built_copy is None:
                continue
            work = replace(work, built_copy=built_copy)

        def on_state(state: str, work: Work = work) -> None:
            # the preparations of a candidate that was built are none
            if work.built_copy is None or state not in ("preparing", "building"):
                write(directory / ("state_" + str(work.index)), state)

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
        write(directory / ("result_" + str(work.index)), NodeResult(result, host, cpu, cpus).to_json())
    if package.delete_tree:
        for key in {
            tree_of(arguments, work.job, package.slot)
            for work in package.works
            if uses_kept_build_trees(arguments, work.job.settings)
        }:
            delete_extra_tree(arguments, key)
    write(directory / ("done_" + number), "")


def main(directory: str, number: str) -> None:
    """The program of a Slurm job."""
    signal.signal(signal.SIGTERM, _terminated)
    try:
        run_package(Path(directory), number)
    except KeyboardInterrupt:
        sys.exit(130)
