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
import tempfile
import time
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from discopop_library.EmpiricalAutotuning.slurm_header import HEADER_FILE, Option, default_header_directory

COMMANDS = ("sbatch", "squeue", "scancel", "sinfo")

_TIMEOUT_SECONDS = 60
_SUBMIT_ATTEMPTS = 3
_SUBMIT_PAUSE_SECONDS = 5


class SlurmError(Exception):
    """Slurm did not do what it was asked to (the message says why)."""


class SlurmUnknown(SlurmError):
    """Whether Slurm did what it was asked to is unknown."""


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


def submit_array(script: str, required: Sequence[Option], options: str, header_place: str = "") -> JobArray:
    """Submit the job file ``script``. The ``options`` of the command line win over those in the file, and ``required``
    over everything (they are in the file as well, but a variable like SBATCH_REQUEUE would win). ``header_place`` is
    where the user finds the header, if not in this computer's default."""
    command = ["sbatch", *shlex.split(options), "--parsable"]
    command += ["--" + option.name + ("" if option.value is None else "=" + option.value) for option in required]
    command.append(script)
    problem = ""
    for attempt in range(_SUBMIT_ATTEMPTS):
        if attempt:
            time.sleep(_SUBMIT_PAUSE_SECONDS)
        try:
            answer = _run(command)
        except subprocess.TimeoutExpired:
            # it may have been submitted: trying again could run everything twice
            raise SlurmUnknown("sbatch did not answer. Check with squeue whether a job was submitted.")
        except OSError as error:
            raise SlurmError("sbatch cannot be started: " + str(error))
        if answer.returncode == 0 and answer.stdout.strip():
            job_id, _, cluster = answer.stdout.strip().splitlines()[-1].partition(";")
            return JobArray(job_id, cluster)
        problem = answer.stderr.strip()
        if "timed out" in problem:
            # the request may have reached the controller
            raise SlurmUnknown(
                "It is not known whether the job was submitted (check with squeue). sbatch says: " + problem
            )
    raise SlurmError(
        "sbatch refused the job: "
        + problem
        + os.linesep
        + "Account, partition and the like belong into the header of the job file: "
        + (
            header_place
            or "Autotuning > Execution in the GUI or " + os.path.join(default_header_directory(), HEADER_FILE)
        )
        + os.linesep
        + "Command: "
        + shlex.join(command)
    )


def check_job_file(text: str) -> Tuple[bool, str]:
    """Whether Slurm would accept the job file, which is not submitted, and what it says about it."""
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as script:
        script.write(text)
        script.flush()
        try:
            answer = _run(["sbatch", "--test-only", script.name])
        except (OSError, subprocess.TimeoutExpired) as error:
            return False, "sbatch did not answer: " + str(error)
    return answer.returncode == 0, (answer.stderr.strip() or answer.stdout.strip()).replace("sbatch: ", "")
