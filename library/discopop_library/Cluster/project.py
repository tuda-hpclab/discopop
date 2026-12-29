# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The working copy of a project on a cluster: what is transferred, where it is, and how it is deleted.

It holds what a copy of the project for a candidate holds (``tree_sync.copy_set``) and, of ``.discopop``, only what
builds and runs need: the data of the profiler, results, transcripts and settings of agents stay here. The local files
are arranged in a temporary directory of links, which ``rsync`` transfers as if it was the project.
"""

import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Set, Tuple

from filelock import BaseFileLock, FileLock, Timeout

from discopop_library.Cluster.connection import Connection, socket_directory
from discopop_library.Cluster.settings import DELETE_ALL, KEEP, ClusterError
from discopop_library.ProjectManager.configurations.copy_exclusions import CopyExclusions
from discopop_library.ProjectManager.configurations.copying import rewrite_file_mapping
from discopop_library.ProjectManager.configurations.tree_sync import copy_set
from discopop_library.ProjectManager.services.copy_exclude import load_copy_exclude

# of .discopop; a directory with everything in it
_DATA = ("line_mapping.json", "patch_generator")
# the tuner expects them, but does not read their content on the cluster
_EMPTY = ("profiler", "explorer")
# of .discopop/project
_SETTINGS = (
    "build_thread_count.json",
    "copy_exclude.json",
    "excluded_directories.json",
    "fingerprint_ignore.json",
    "included_directories.json",
)
_SETTINGS_FILES = ("seq_settings.json", "par_settings.json")
_OWNER = "owner.json"


@dataclass(frozen=True)
class Extent:
    """What a transfer comprises, for the user."""

    files: int
    size: int
    # the largest directories or files directly in the project, with their sizes
    largest: List[Tuple[str, int]]
    # scripts and settings that name a path of this computer
    local_paths: List[str]


class RemoteProject:
    def __init__(self, connection: Connection, project: str) -> None:
        self._connection = connection
        self._local = os.path.abspath(project)
        self._dot = os.path.join(self._local, ".discopop")
        self.dot_discopop = self._dot
        if not os.path.isfile(os.path.join(self._dot, "FileMapping.txt")):
            raise ClusterError(self._local + " holds no project with results of DiscoPoP (.discopop/FileMapping.txt).")
        name = re.sub(r"[^\w.-]", "_", os.path.basename(self._local)).lstrip(".-") or "project"
        # equally named projects, also of other computers, do not share a directory
        identity = platform.node() + "\0" + self._local
        self.root = connection.cluster.directory + "/" + name + "-" + hashlib.sha256(identity.encode()).hexdigest()[:8]
        self.project = self.root + "/project"
        self.cluster = connection.cluster
        self.exchange = self.root + "/exchange"

    def exists(self) -> bool:
        """Whether there is a working copy; an error if something else is in its place."""
        # with a link, files elsewhere would be replaced or deleted
        test = "[ -L {0} ] || [ -L {0}/project ] && {{ echo link; exit; }}; [ -e {0} ] || {{ echo none; exit; }}; "
        test += "[ -f {0}/{1} ] && echo own || echo other"
        answer = self._connection.run(test.format(shlex.quote(self.root), _OWNER)).stdout.strip()
        if answer == "link":
            raise ClusterError(self.root + " or project in it is a link on the cluster, which is not supported.")
        if answer not in ("none", "own"):
            raise ClusterError(self.root + " on the cluster was not created by DiscoPoP and is not touched.")
        return answer == "own"

    def lock(self) -> BaseFileLock:
        """For everything that changes the working copy. It is only used from this computer."""
        lock = FileLock(os.path.join(socket_directory(), os.path.basename(self.root) + ".project.lock"))
        try:
            lock.acquire(blocking=False)
        except Timeout:
            name = self._connection.cluster.name
            raise ClusterError("Another search or transfer uses this project on " + name + " at the moment.")
        return lock

    # ── transfer ─────────────────────────────────────────────────────────────

    def _files(self, directories: Set[str]) -> Dict[str, str]:
        listed = load_copy_exclude(os.path.join(self._dot, "project"))
        files = copy_set(CopyExclusions(self._local, listed=listed), directories)
        # the data of projects in subdirectories stays here as well
        directories.difference_update([name for name in directories if ".discopop" in name.split("/")])
        return {name: path for name, path in files.items() if ".discopop" not in name.split("/")}

    def extent(self) -> Extent:
        sizes: Dict[str, int] = Counter()
        files = self._files(set())
        for name, path in files.items():
            sizes[name.split("/", 1)[0]] += os.path.getsize(path)
        configs = os.path.join(self._dot, "project", "configs")
        local_paths = []
        for directory, _, names in os.walk(configs):
            for name in names:
                path = os.path.join(directory, name)
                with open(path, "rb") as file:
                    if self._local.encode() in file.read():
                        local_paths.append(os.path.relpath(path, configs))
        largest = sorted(sizes.items(), key=lambda entry: -entry[1])[:3]
        return Extent(len(files), sum(sizes.values()), largest, sorted(local_paths))

    def sync(self) -> None:
        """Make the working copy equal to the project. Build trees and copies of candidates are not touched."""
        if not self.exists():
            owner = json.dumps({"computer": platform.node(), "project": self._local})
            create = "mkdir -p {0} && cat > {0}/{1}".format(shlex.quote(self.root), _OWNER)
            answer = self._connection.run(create, owner)
            if answer.returncode != 0:
                raise ClusterError("The working copy cannot be created.\n" + answer.stderr.strip())
        # 23, 24: also if a file was deleted here meanwhile
        if (answer := self._transfer()).returncode in (23, 24):
            answer = self._transfer()
        if answer.returncode != 0:
            raise ClusterError("The project cannot be transferred.\n" + answer.stderr.strip()[-2000:])

    def _transfer(self) -> "subprocess.CompletedProcess[str]":
        with tempfile.TemporaryDirectory(prefix="discopop_transfer_") as staging:
            self._arrange(staging)
            # the times of files tell builds what changed; the records of the builds on the cluster belong to it
            return self._connection.rsync(
                ["-rLptzO", "--partial", "--delete", "--exclude=/.discopop/project/builds"]
                + [staging + "/", self._connection.remote(self.project + "/")]
            )

    def _arrange(self, staging: str) -> None:
        directories: Set[str] = set()
        files = self._files(directories)
        for directory in directories:
            os.makedirs(os.path.join(staging, directory), exist_ok=True)
        for name, path in files.items():
            _link(path, os.path.join(staging, name))

        dot = os.path.join(staging, ".discopop")
        configs = os.path.join("project", "configs")
        for directory in (*_EMPTY, configs):
            os.makedirs(os.path.join(dot, directory))
        # with its old time: it is not newer than the project
        mapping = os.path.join(dot, "FileMapping.txt")
        shutil.copy2(os.path.join(self._dot, "FileMapping.txt"), mapping)
        times = os.stat(mapping)
        rewrite_file_mapping(mapping, self._local, self.project)
        os.utime(mapping, ns=(times.st_atime_ns, times.st_mtime_ns))
        for name in (*_DATA, *(os.path.join("project", setting) for setting in _SETTINGS)):
            _link(os.path.join(self._dot, name), os.path.join(dot, name))
        # the compiler and its flags may differ on the cluster
        replaced = os.path.join(self._dot, "project", "clusters", self._connection.cluster.name)
        for name in os.listdir(os.path.join(self._dot, configs)):
            own = os.path.join(replaced, name)
            source = own if name in _SETTINGS_FILES and os.path.isfile(own) else os.path.join(self._dot, configs, name)
            _link(source, os.path.join(dot, configs, name))

    # ── clean-up ─────────────────────────────────────────────────────────────

    def clean(self, cleanup: str) -> bool:
        """Delete what ``cleanup`` (``settings.CLEANUPS``) does not keep; False if there was no working copy."""
        existed = self.exists()
        if cleanup == KEEP:
            return existed
        paths = [self.root]
        trash = self.root + ".deleted-"
        if cleanup != DELETE_ALL:
            paths = [self.project + "_discopop_builds", self.project + "/.discopop/project/builds"]
            trash = self.root + "/deleted-"
        # renamed first: a deletion that is interrupted can be repeated, and one that still runs on the cluster after a
        # timeout does not touch what is transferred next
        commands = [
            "{{ [ ! -e {0} ] || mv {0} {1}; }}".format(shlex.quote(path), shlex.quote(trash + uuid.uuid4().hex))
            for path in (paths if existed else [])
        ]
        commands.append('for d in {0}*; do [ ! -e "$d" ] || {{ echo deleted; rm -rf -- "$d" || exit 1; }}; done')
        commands[-1] = commands[-1].format(shlex.quote(trash))
        answer = self._connection.run(" && ".join(commands), timeout=600)
        if answer.returncode != 0:
            raise ClusterError("The clean-up on the cluster failed.\n" + answer.stderr.strip()[-2000:])
        return existed or "deleted" in answer.stdout


def _link(source: str, target: str) -> None:
    if os.path.exists(source):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.symlink(source, target)


def _size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1000:
            return str(round(size)) + " " + unit
        size /= 1000
    return str(round(size, 1)) + " GB"


def transfer_text(remote: RemoteProject, first: bool) -> str:
    """What is transferred; before the ``first`` transfer, all that the user should know."""
    extent = remote.extent()
    lines = [str(extent.files) + " files, " + _size(extent.size) + " -> " + remote.cluster.name + ":" + remote.project]
    if extent.local_paths:
        lines.append("These name a path of this computer: " + ", ".join(extent.local_paths))
        lines[-1] += " (use $DP_PROJECT_ROOT_DIR)"
    if first:
        lines.append("Largest: " + ", ".join(entry + " (" + _size(size) + ")" for entry, size in extent.largest))
        lines.append("Files git ignores are included. What is not needed can be listed in copy_exclude.json.")
    return "\n".join(lines)


def confirm_transfer(remote: RemoteProject, yes: bool) -> None:
    """Say what is transferred, and ask before the first transfer unless ``yes``."""
    first = not remote.exists() and not yes
    print(transfer_text(remote, first), flush=True)
    if not first:
        return
    name = remote.cluster.name
    try:
        answer = input("Transfer the project to this cluster? [y/N] ")
    except EOFError:
        raise ClusterError("The first transfer has to be confirmed: discopop_cluster sync " + name)
    if answer.strip().lower() not in ("y", "yes"):
        raise ClusterError("Nothing was transferred.")
