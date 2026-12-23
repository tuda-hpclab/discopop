# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""What the GUI asks a cluster (``discopop_library.Cluster``). Everything here talks to ``ssh`` or reads the project, so
it belongs on a worker thread."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import List, Optional, Tuple

from discopop_library.Cluster.connection import Connection, socket_directory
from discopop_library.Cluster.project import RemoteProject, transfer_text
from discopop_library.Cluster.settings import Cluster, ClusterError, load_cluster

# they get the script to run as their last argument
TERMINALS = (
    ("x-terminal-emulator", "-e"),
    ("gnome-terminal", "--"),
    ("konsole", "-e"),
    ("xfce4-terminal", "-x"),
    ("kitty",),
    ("alacritty", "-e"),
    ("foot",),
    ("xterm", "-e"),
)
# the user has this long to log in
LOGIN_SECONDS = 600.0
POLL_SECONDS = 0.5


def login_command(name: str) -> str:
    """For the user, to be entered in a terminal."""
    return "discopop_cluster login " + shlex.quote(name)


def _terminal() -> List[str]:
    if sys.platform == "darwin":
        return ["open", "-a", "Terminal"]
    for command in TERMINALS:
        if shutil.which(command[0]) is not None:
            return list(command)
    return []


def log_in(name: str) -> None:
    """Connect to the cluster, unless there is a connection: ``ssh`` asks for passwords and codes in a terminal of the
    desktop, so that DiscoPoP never gets to see them. Returns when there is a connection."""
    connection = Connection(load_cluster(name))
    if connection.connected():
        return
    by_hand = "Log in from a terminal: " + login_command(name)
    terminal = _terminal()
    if not terminal:
        raise ClusterError("No terminal was found in which ssh could ask for your password. " + by_hand)
    with tempfile.TemporaryDirectory(prefix="login_", dir=socket_directory()) as directory:
        ended = os.path.join(directory, "ended")
        script = os.path.join(directory, "login.command")
        paths = os.pathsep.join(entry for entry in sys.path if entry)
        lines = [
            "#!/bin/sh",
            # also if the window is closed
            "trap 'exit 1' HUP TERM",
            "trap 'touch " + shlex.quote(ended) + " 2>/dev/null' EXIT",
            "export PYTHONPATH=" + shlex.quote(paths),
            shlex.join([sys.executable, "-m", "discopop_library.Cluster", "login", name]) + " && exit 0",
            "printf 'Press Enter to close this window. '; read -r answer",
        ]
        with open(os.open(script, os.O_WRONLY | os.O_CREAT, 0o700), "w") as file:
            file.write("\n".join(lines) + "\n")
        try:
            # it may end at once, if another process shows the window
            window = subprocess.Popen([*terminal, script], stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            raise ClusterError("The terminal cannot be started: " + str(error) + ". " + by_hand)
        deadline = time.time() + LOGIN_SECONDS
        while not connection.connected():
            if os.path.exists(ended) or window.poll() not in (None, 0) or time.time() > deadline:
                # it may have ended just after the login
                if connection.connected():
                    return
                raise ClusterError("There was no login. " + by_hand)
            time.sleep(POLL_SECONDS)


def log_out(name: str) -> None:
    Connection(load_cluster(name)).logout()


def is_connected(name: str) -> bool:
    return Connection(load_cluster(name)).connected()


def first_transfer(name: str, project: str) -> Optional[str]:
    """What the user has to agree to before the project is transferred for the first time; None: it was already."""
    remote = RemoteProject(Connection(load_cluster(name)), project)
    return None if remote.exists() else transfer_text(remote, True)


def check_job_file(cluster: Cluster, text: str) -> Tuple[bool, str]:
    """Whether the Slurm of the cluster would accept the job file, which is not submitted, and what it says."""
    answer = Connection(cluster).run("sbatch --test-only", text)
    return answer.returncode == 0, (answer.stderr.strip() or answer.stdout.strip()).replace("sbatch: ", "")
