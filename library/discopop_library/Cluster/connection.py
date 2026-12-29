# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The one connection to a cluster, shared by all requests of all DiscoPoP programs (OpenSSH's ``ControlMaster``).

Clusters ask for a second factor at every login, and block addresses with many of them. Therefore only :meth:`login`
opens a connection. ``ssh`` would open another one by itself if the shared one is gone; a request prevents this with
``ProxyCommand=false`` and fails without reaching the server. Requests are sent one after the other, as a server may
allow a single session per connection. Questions (password, code, host key) are asked by ``ssh`` itself, in the
terminal; DiscoPoP does not see the answers. This is the only module that starts ``ssh``.
"""

import base64
import hashlib
import os
import shlex
import stat
import subprocess
import sys
import tempfile
from typing import List, Optional, Sequence

from filelock import FileLock

from discopop_library.Cluster.settings import Cluster, ClusterError, save_cluster

# what comes before it was printed by the user's shell profile on the cluster
_BEGIN = "=== discopop ==="
# notices a lost connection after about 45 s
_KEEP_ALIVE = ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
# nothing the user's configuration may add: forwarded ports or agents, another command
_PLAIN = ["-T", "-a", "-x", "-o", "ClearAllForwardings=yes", "-o", "RemoteCommand=none"]


class ConnectionLost(ClusterError):
    """There is no connection (any more); a new login is needed."""

    def __init__(self, cluster: Cluster) -> None:
        super().__init__("Not connected to " + cluster.name + ". Log in with: discopop_cluster login " + cluster.name)


def socket_directory() -> str:
    """A directory only the user can access. Not in the home directory: network file systems have no sockets."""
    directory = os.environ.get("XDG_RUNTIME_DIR") or ""
    if os.path.isdir(directory):
        directory = os.path.join(directory, "discopop")
    else:
        directory = os.path.join(tempfile.gettempdir(), "discopop-" + str(os.getuid()))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    status = os.lstat(directory)
    if status.st_uid != os.getuid() or not stat.S_ISDIR(status.st_mode) or status.st_mode & 0o077:
        raise ClusterError(directory + " is not a directory only you can access.")
    return directory


class Connection:
    def __init__(self, cluster: Cluster) -> None:
        self.cluster = cluster
        # another host or other options are another connection; short, as the path of a socket is limited
        identity = "\0".join([cluster.name, cluster.host, cluster.ssh_options])
        self._socket = os.path.join(socket_directory(), hashlib.sha256(identity.encode()).hexdigest()[:16])
        shared = [*_PLAIN, "-o", "ControlPath=" + self._socket]
        self._login = ["ssh", *shlex.split(cluster.ssh_options), *shared]
        # without the options of the user: the first one counts, so a ProxyCommand (or -J) of theirs could log in
        self._request = ["ssh", *shared, "-o", "ControlMaster=no", "-o", "BatchMode=yes", "-o", "ProxyCommand=false"]
        self._lock = FileLock(self._socket + ".lock")

    # ── the connection ───────────────────────────────────────────────────────

    def connected(self) -> bool:
        return self._control("check")

    def login(self) -> None:
        """Open the connection, unless there is one. ``ssh`` asks what it needs to know."""
        # a second login waits for the first
        with FileLock(self._socket + ".login"):
            self._log_in()

    def _log_in(self) -> None:
        if self.connected():
            return
        # left behind by a connection that broke; ssh would not replace it
        if os.path.lexists(self._socket):
            os.unlink(self._socket)
        options = ["-o", "ControlMaster=yes", "-o", "ControlPersist=" + str(60 * self.cluster.idle_minutes)]
        command = [*self._login, *options, *_KEEP_ALIVE, "-o", "ConnectTimeout=30", self.cluster.host, "true"]
        # a file: the process that keeps the connection could keep a pipe open. In a terminal, the user reads along
        with tempfile.TemporaryFile("w+") as messages:
            output = None if sys.stderr.isatty() else messages
            try:
                # it asks in the terminal, and would take away what is meant for this program
                answer = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
            except OSError as error:
                raise ClusterError("ssh cannot be started: " + str(error))
            messages.seek(0)
            text = messages.read().strip()
        if not self.connected():
            if answer.returncode == 0:
                raise ClusterError("The login succeeded, but the connection cannot be shared (ControlMaster of ssh).")
            failed = "The login on " + self.cluster.host + " failed"
            raise ClusterError(failed + ", see the message of ssh." if output is None else failed + ".\n" + text)

    def logout(self) -> bool:
        """Close the connection; False if there was none."""
        return self._control("exit")

    def _control(self, command: str) -> bool:
        try:
            answer = subprocess.run(
                [*self._request, "-O", command, self.cluster.host], stdin=subprocess.DEVNULL, capture_output=True
            )
        except OSError:
            return False
        return answer.returncode == 0

    # ── requests ─────────────────────────────────────────────────────────────

    def run(self, command: str, text: Optional[str] = None, timeout: float = 60) -> "subprocess.CompletedProcess[str]":
        """Execute ``command`` on the login node in a login shell (for ``module`` and the commands of Slurm), with
        ``text`` as its input. The caller judges the return code."""
        # encoded, as the shell of the user may be another one (csh accepts no line breaks in quotes)
        encoded = base64.b64encode(("echo '" + _BEGIN + "'; " + command).encode()).decode()
        remote = "bash -lc 'eval \"$(echo " + encoded + " | base64 -d)\"'"
        answer = self._execute([*self._request, self.cluster.host, remote], text, timeout)
        answer.stdout = answer.stdout.partition(_BEGIN + "\n")[2]
        return answer

    def rsync(self, arguments: Sequence[str], timeout: Optional[float] = None) -> "subprocess.CompletedProcess[str]":
        """Start ``rsync``; paths on the cluster are given with :meth:`remote`."""
        return self._execute(["rsync", "--protect-args", "-e", shlex.join(self._request), *arguments], None, timeout)

    def remote(self, path: str) -> str:
        return self.cluster.host + ":" + path

    def _execute(
        self, command: List[str], text: Optional[str], timeout: Optional[float]
    ) -> "subprocess.CompletedProcess[str]":
        if not self.connected():
            raise ConnectionLost(self.cluster)
        with self._lock:
            try:
                # in a session of its own: a Ctrl-C must not separate a request from its answer
                answer = subprocess.run(
                    command, input=text or "", capture_output=True, text=True, timeout=timeout, start_new_session=True
                )
            except OSError as error:
                raise ClusterError(command[0] + " cannot be started: " + str(error))
            except subprocess.TimeoutExpired:
                raise ClusterError(self.cluster.name + " did not answer within " + str(timeout) + " s.")
        if answer.returncode != 0 and not self.connected():
            raise ConnectionLost(self.cluster)
        if command[0] == "ssh" and answer.returncode == 255 and _BEGIN not in answer.stdout:
            raise ClusterError(self.cluster.name + " refused the request: " + answer.stderr.strip())
        return answer


def change_cluster(old: Cluster, new: Cluster) -> None:
    """Store other settings of a cluster. Another host or other options are another connection."""
    save_cluster(new)
    if (new.host, new.ssh_options) != (old.host, old.ssh_options):
        Connection(old).logout()
