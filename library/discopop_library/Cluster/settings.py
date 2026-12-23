# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The clusters of the user (``~/.discopop_config/clusters/<name>/cluster.json``, design/autotuner_cluster.md)."""

import json
import os
import re
import shlex
import shutil
from dataclasses import asdict, dataclass, fields
from typing import List

KEEP, KEEP_PROJECT, DELETE_ALL = "keep", "keep-project", "all"
CLEANUPS = (KEEP, KEEP_PROJECT, DELETE_ALL)


class ClusterError(Exception):
    """The message is for the user."""


@dataclass(frozen=True)
class Cluster:
    name: str
    # as for ssh: user@host or a name of ~/.ssh/config
    host: str
    # DiscoPoP's directory on the cluster, visible on the login node and on the nodes
    directory: str
    # the interpreter (>= 3.11) and the commands that make it available, e.g. "module load python"
    python: str = "python3"
    setup: str = ""
    # further arguments of ssh, e.g. "-p 2222"
    ssh_options: str = ""
    # what is kept on the cluster after a search
    cleanup: str = KEEP
    # the connection is closed when it was not used for this long
    idle_minutes: int = 30

    def problems(self) -> List[str]:
        found = []
        if not re.fullmatch(r"\w[\w.-]*", self.name):
            found.append("The name may only consist of letters, digits, '.', '_' and '-'.")
        # it would be an option of ssh
        if not self.host or self.host.startswith("-") or re.search(r"\s", self.host):
            found.append("The host has to be user@host or a name of ~/.ssh/config.")
        if (
            not self.directory.startswith("/")
            or not os.path.normpath(self.directory).strip("/")
            or "\n" in self.directory
        ):
            found.append("The directory has to be an absolute path on the cluster, e.g. /work/user/discopop.")
        try:
            shlex.split(self.ssh_options)
        except ValueError as error:
            found.append("The options of ssh cannot be read: " + str(error))
        if self.cleanup not in CLEANUPS:
            found.append("The clean-up has to be one of: " + ", ".join(CLEANUPS))
        if self.idle_minutes < 1:
            found.append("The connection has to be kept for at least a minute.")
        return found


def clusters_directory() -> str:
    return os.path.join(os.path.expanduser("~"), ".discopop_config", "clusters")


def cluster_directory(name: str) -> str:
    """The settings of a cluster and the header of its job files."""
    return os.path.join(clusters_directory(), name)


def _path(name: str) -> str:
    return os.path.join(cluster_directory(name), "cluster.json")


def cluster_names() -> List[str]:
    try:
        return sorted(name for name in os.listdir(clusters_directory()) if os.path.isfile(_path(name)))
    except FileNotFoundError:
        return []


def load_cluster(name: str) -> Cluster:
    if name not in cluster_names():
        known = ", ".join(cluster_names()) or "none; describe one with discopop_cluster add"
        raise ClusterError("There is no cluster " + name + " (known: " + known + ").")
    try:
        with open(_path(name)) as f:
            data = json.load(f)
        known_fields = {field.name for field in fields(Cluster)}
        cluster = Cluster(**{**{key: data[key] for key in data if key in known_fields}, "name": name})
        problems = cluster.problems()
    except (OSError, ValueError, TypeError) as error:
        raise ClusterError("The settings of the cluster cannot be read (" + _path(name) + "): " + str(error))
    if problems:
        raise ClusterError(_path(name) + ": " + " ".join(problems))
    return cluster


def save_cluster(cluster: Cluster) -> None:
    problems = cluster.problems()
    if problems:
        raise ClusterError(" ".join(problems))
    path = _path(cluster.name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = asdict(cluster)
    del data["name"]
    with open(path + ".tmp", "w") as f:
        json.dump(data, f, indent=2)
    os.replace(path + ".tmp", path)


def delete_cluster(name: str) -> None:
    """Forget the settings, including the headers of the job files; nothing on the cluster is touched."""
    if name not in cluster_names():
        raise ClusterError("There is no cluster " + name + ".")
    shutil.rmtree(os.path.dirname(_path(name)))
