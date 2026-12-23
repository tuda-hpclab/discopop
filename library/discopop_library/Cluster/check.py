# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Whether a cluster can be used, step by step (``discopop_cluster check``)."""

import os
import shlex
import tempfile
import time
import uuid
from typing import Callable, List, Tuple

from discopop_library.Cluster.connection import Connection
from discopop_library.Cluster.helper import ENTRY, prepare_helper
from discopop_library.Cluster.settings import Cluster, ClusterError, clusters_directory
from discopop_library.EmpiricalAutotuning.slurm_header import (
    Option,
    SlurmHeader,
    job_file,
    read_header,
    required_options,
)

_VERSION = "import sys; print(*sys.version_info[:3], sep='.'); sys.exit(sys.version_info < (3, 11))"


def python_command(cluster: Cluster, arguments: str) -> str:
    """Start the interpreter of the cluster with ``arguments`` (of a shell)."""
    return (cluster.setup + "\n" if cluster.setup else "") + cluster.python + " " + arguments


def _answer(connection: Connection, command: str, problem: str) -> str:
    answer = connection.run(command)
    if answer.returncode != 0:
        raise ClusterError(problem + "\n" + (answer.stderr.strip() or answer.stdout.strip()))
    return answer.stdout.strip()


def _connection(connection: Connection) -> str:
    _answer(connection, "true", "No commands can be executed.")
    return "requests share one login"


def _directory(connection: Connection) -> str:
    directory = shlex.quote(connection.cluster.directory)
    problem = "The directory " + connection.cluster.directory + " cannot be created or written."
    file = shlex.quote(connection.cluster.directory + "/.check_" + uuid.uuid4().hex)
    test = "mkdir -p {0} && touch {1} && rm {1} && df -Ph {0} | awk 'NR==2 {{print $4}}'"
    return connection.cluster.directory + ", " + _answer(connection, test.format(directory, file), problem) + " free"


def _rsync(connection: Connection) -> str:
    target = connection.cluster.directory + "/.check_rsync_" + uuid.uuid4().hex
    with tempfile.NamedTemporaryFile() as file:
        answer = connection.rsync(["-a", file.name, connection.remote(target)], timeout=60)
    connection.run("rm -f " + shlex.quote(target))
    if answer.returncode != 0:
        raise ClusterError(
            "Files cannot be transferred. rsync is needed on both sides, and the shell profile on the cluster must not "
            "print anything if it is not used interactively.\n" + answer.stderr.strip()
        )
    return "files can be transferred"


def _python(connection: Connection) -> str:
    problem = "Python 3.11 or newer is needed (--python, and --setup for commands like module load python):"
    return "Python " + _answer(connection, python_command(connection.cluster, "-c " + shlex.quote(_VERSION)), problem)


def _helper(connection: Connection) -> str:
    return prepare_helper(connection).directory


def _slurm(connection: Connection) -> str:
    problem = "Slurm is not usable on this node."
    partitions = _answer(connection, "command -v sbatch squeue scancel >&2 && sinfo -h -o %R", problem).split()
    if not partitions:
        raise ClusterError("Slurm offers no partition.")
    return "partitions: " + ", ".join(sorted(set(partitions)))


def _job(connection: Connection, wait_seconds: float) -> str:
    """Submit a small job with the user's header, which shows what the nodes see."""
    cluster = connection.cluster
    output = cluster.directory + "/.check_job_" + uuid.uuid4().hex
    header = read_header(os.path.join(clusters_directory(), cluster.name)) or SlurmHeader()
    required = [*required_options(False, 1, 1), Option("output", output), Option("error", output)]
    command = "echo NODE $(hostname)\n" + prepare_helper(connection).command("import " + ENTRY) + " && echo OK"
    script = job_file(header, False, [], required, cluster.directory, output, command).text
    answer = connection.run("sbatch --parsable", script)
    if answer.returncode != 0:
        raise ClusterError("Slurm refused the test job.\n" + answer.stderr.strip())
    job = shlex.quote(answer.stdout.strip().splitlines()[-1].partition(";")[0])
    quoted = shlex.quote(output)
    deadline = time.time() + wait_seconds
    ended = False
    try:
        while True:
            state = connection.run("cat " + quoted + " 2>/dev/null; echo; echo QUEUE $(squeue -h -o %T -j " + job + ")")
            text, _, queue = state.stdout.rpartition("QUEUE")
            lines = text.split()
            if "OK" in lines:
                return "a test job ran on " + lines[lines.index("NODE") + 1]
            # the output may appear a little later than the end of the job
            if ended:
                if "NODE" in lines:
                    raise ClusterError("The helper does not work on the node:\n" + text.strip())
                raise ClusterError(
                    "The test job ended without output. Probably, "
                    + cluster.directory
                    + " is not visible on the nodes."
                )
            ended = not queue.strip()
            if time.time() > deadline:
                raise ClusterError("The test job did not end in time (state: " + queue.strip() + "). It was cancelled.")
            time.sleep(5 if ended else 2)
    finally:
        connection.run("scancel " + job + " 2>/dev/null; rm -f " + quoted)


def check(connection: Connection, submit: bool, wait_seconds: float, report: Callable[[str, bool, str], None]) -> bool:
    """Do the steps until one fails; ``report`` is called with the step, whether it succeeded, and what was found."""
    steps: List[Tuple[str, Callable[[], str]]] = [
        ("Connection", lambda: _connection(connection)),
        ("Directory", lambda: _directory(connection)),
        ("Transfer", lambda: _rsync(connection)),
        ("Python", lambda: _python(connection)),
        ("Helper", lambda: _helper(connection)),
        ("Slurm", lambda: _slurm(connection)),
    ]
    if submit:
        steps.append(("Nodes", lambda: _job(connection, wait_seconds)))
    for name, step in steps:
        try:
            report(name, True, step())
        except ClusterError as error:
            report(name, False, str(error))
            return False
    return True
