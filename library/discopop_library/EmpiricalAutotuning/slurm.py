# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The Slurm commands the autotuner uses. Imports nothing heavy: the GUI asks :func:`slurm_status` as well."""

import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import List, Optional, Sequence

COMMANDS = ("sbatch", "squeue", "scancel", "sinfo")

# of a Slurm job that builds candidates, unless the options say otherwise
DEFAULT_BUILD_CPUS = 4

_TIMEOUT_SECONDS = 60
_SUBMIT_ATTEMPTS = 3
_SUBMIT_PAUSE_SECONDS = 5


class SlurmError(Exception):
    """Slurm did not do what it was asked to (the message says why)."""


@dataclass(frozen=True)
class SlurmStatus:
    available: bool
    # the partitions, or what is missing
    text: str
    # whether any of its commands was found, i.e. whether this looks like a cluster at all
    installed: bool = True


def _run(command: Sequence[str], timeout: float = _TIMEOUT_SECONDS) -> "subprocess.CompletedProcess[str]":
    # in a session of its own: a Ctrl-C must not end sbatch between the submission and its answer
    return subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, start_new_session=True
    )


def slurm_status() -> SlurmStatus:
    """Whether jobs can be submitted from this computer. May take some seconds."""
    missing = [command for command in COMMANDS if shutil.which(command) is None]
    if missing:
        installed = len(missing) < len(COMMANDS)
        text = "Slurm was not found on this computer" if not installed else "The Slurm installation is incomplete"
        return SlurmStatus(False, text + " (missing: " + ", ".join(missing) + ").", installed)
    try:
        answer = _run(["sinfo", "--noheader", "--format=%R"], timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return SlurmStatus(False, "Slurm is installed, but does not answer (sinfo).")
    partitions = sorted(set(answer.stdout.split()))
    if answer.returncode != 0:
        return SlurmStatus(False, "Slurm is installed, but does not answer: " + answer.stderr.strip()[:200])
    if not partitions:
        return SlurmStatus(False, "Slurm is installed, but offers no partition.")
    return SlurmStatus(True, "partitions: " + ", ".join(partitions))


@dataclass(frozen=True)
class QueueState:
    """How many jobs of an array run and wait, and why they wait (Slurm's word for it)."""

    running: int
    waiting: int
    reason: str = ""


@dataclass(frozen=True)
class JobArray:
    """A submitted job array."""

    job_id: str
    cluster: str = ""

    def _cluster_option(self) -> List[str]:
        return ["--clusters=" + self.cluster] if self.cluster else []

    def query(self) -> Optional[QueueState]:
        """None if Slurm did not answer, which says nothing about the array."""
        try:
            answer = _run(
                ["squeue", *self._cluster_option(), "--noheader", "--array", "--format=%T %r", "--jobs=" + self.job_id]
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if answer.returncode != 0:
            # Slurm forgets a job some minutes after its end
            return QueueState(0, 0) if "invalid job id" in answer.stderr.lower() else None
        # with --clusters, there is a line with the name of the cluster
        lines = [line.split(None, 1) for line in answer.stdout.splitlines() if line and not line.startswith("CLUSTER:")]
        waiting = [line for line in lines if line[0] == "PENDING"]
        reasons = [line[1].strip() for line in waiting if len(line) > 1 and line[1].strip() not in ("None", "")]
        return QueueState(len(lines) - len(waiting), len(waiting), reasons[0] if reasons else "")

    def cancel(self) -> bool:
        try:
            return _run(["scancel", *self._cluster_option(), self.job_id]).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False


def submit_array(script: str, tasks: int, parallel: int, exclusive: bool, options: str, log: str) -> JobArray:
    """Submit ``script`` as a job array of ``tasks`` jobs, each on one node (which it has for itself if ``exclusive``),
    at most ``parallel`` of them at the same time."""
    given = shlex.split(options)
    defaults: List[str] = []
    if exclusive and not any(option.startswith("--mem") for option in given):
        # --exclusive gives all CPUs of the node, but not its memory
        defaults.append("--mem=0")
    if not exclusive and not any(option.startswith(("-c", "--cpus-per-task")) for option in given):
        defaults.append("--cpus-per-task=" + str(DEFAULT_BUILD_CPUS))
    command = [
        "sbatch",
        "--job-name=discopop_autotuner",
        *defaults,
        *given,
        "--parsable",
        "--array=0-" + str(tasks - 1) + ("%" + str(parallel) if parallel < tasks else ""),
        "--nodes=1",
        *(["--exclusive"] if exclusive else []),
        # started again by Slurm, a job would repeat what it has done; the tuner submits what is missing itself
        "--no-requeue",
        "--output=" + log,
        script,
    ]
    problem = ""
    for attempt in range(_SUBMIT_ATTEMPTS):
        if attempt:
            time.sleep(_SUBMIT_PAUSE_SECONDS)
        try:
            answer = _run(command)
        except subprocess.TimeoutExpired:
            # it may have been submitted: trying again could run everything twice
            raise SlurmError("sbatch did not answer. Check with squeue whether a job was submitted.")
        except OSError as error:
            raise SlurmError("sbatch cannot be started: " + str(error))
        if answer.returncode == 0 and answer.stdout.strip():
            job_id, _, cluster = answer.stdout.strip().splitlines()[-1].partition(";")
            return JobArray(job_id, cluster)
        problem = answer.stderr.strip()
    raise SlurmError("sbatch refused the job: " + problem + os.linesep + "Command: " + shlex.join(command))
