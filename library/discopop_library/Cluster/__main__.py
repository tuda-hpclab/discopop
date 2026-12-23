# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""``discopop_cluster``: the clusters DiscoPoP can use via SSH."""

import sys
from argparse import ArgumentParser, Namespace
from dataclasses import replace

from discopop_library.Cluster.check import check
from discopop_library.Cluster.connection import Connection
from discopop_library.Cluster.project import RemoteProject
from discopop_library.Cluster.settings import (
    CLEANUPS,
    DELETE_ALL,
    KEEP_PROJECT,
    Cluster,
    ClusterError,
    cluster_names,
    delete_cluster,
    load_cluster,
    save_cluster,
)

_SETTINGS = ("host", "directory", "python", "setup", "ssh_options", "cleanup", "idle_minutes")


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        description="Describes the clusters DiscoPoP uses via SSH and logs in on them. One connection is shared by all "
        "requests, so that a password or second factor is asked for once. DiscoPoP does not store or see them."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    settings = ArgumentParser(add_help=False)
    # fmt: off
    settings.add_argument("--host", help="As for ssh: user@host, or a name of ~/.ssh/config.")
    settings.add_argument("--directory", help="Directory for DiscoPoP's files on the cluster (absolute path). It has "
        "to be visible on the nodes, which the home directory not always is.")
    settings.add_argument("--python", help="Python interpreter (3.11 or newer) on the cluster. Default: python3")
    settings.add_argument("--setup", help="Commands that make it available, e.g. \"module load python/3.12\".")
    settings.add_argument("--ssh-options", help="Further arguments of ssh, e.g. --ssh-options=\"-p 2222\".")
    settings.add_argument("--cleanup", choices=CLEANUPS, help="After a search, keep the copy of the project and the "
        "build trees (keep, default), only the copy (keep-project), or delete all of it (all).")
    settings.add_argument("--idle-minutes", type=int, help="Close an unused connection after this time. Default: 30")
    # fmt: on
    named = ArgumentParser(add_help=False)
    named.add_argument("name", help="Name of the cluster.")
    commands.add_parser("add", parents=[named, settings], help="Describe a new cluster.")
    commands.add_parser("change", parents=[named, settings], help="Change the given settings of a cluster.")
    commands.add_parser("remove", parents=[named], help="Forget a cluster. Nothing on the cluster is deleted.")
    commands.add_parser("list", help="List the clusters and whether they are connected.")
    commands.add_parser("login", parents=[named], help="Open the connection.")
    commands.add_parser("logout", parents=[named], help="Close the connection.")
    checking = commands.add_parser("check", parents=[named], help="Check whether the cluster can be used.")
    checking.add_argument("--submit", action="store_true", help="Also submit a small job to check the nodes.")
    checking.add_argument("--wait", type=float, default=300, help="Seconds to wait for this job. Default: 300")
    project = ArgumentParser(add_help=False)
    project.add_argument("--project", default=".", help="The project (it holds .discopop). Default: current directory")
    syncing = commands.add_parser("sync", parents=[named, project], help="Transfer a project to the cluster.")
    syncing.add_argument("--yes", action="store_true", help="Do not ask before the first transfer.")
    cleaning = commands.add_parser("clean", parents=[named, project], help="Delete a project on the cluster.")
    cleaning.add_argument("--keep-project", action="store_true", help="Only delete its build trees.")
    return parser


def _size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1000:
            return str(round(size)) + " " + unit
        size /= 1000
    return str(round(size, 1)) + " GB"


def _sync(remote: RemoteProject, cluster: Cluster, yes: bool) -> int:
    first = not remote.exists()
    extent = remote.extent()
    print(str(extent.files) + " files, " + _size(extent.size) + " -> " + cluster.name + ":" + remote.project)
    if extent.local_paths:
        print("These name a path of this computer: " + ", ".join(extent.local_paths) + " (use $DP_PROJECT_ROOT_DIR)")
    if first and not yes:
        print("Largest: " + ", ".join(name + " (" + _size(size) + ")" for name, size in extent.largest))
        print("Files git ignores are included. What is not needed can be listed in copy_exclude.json.")
        if input("Transfer the project to this cluster? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing was transferred.")
            return 1
    remote.sync()
    print("The working copy is up to date.")
    return 0


def _report(step: str, succeeded: bool, text: str) -> None:
    print(("ok      " if succeeded else "FAILED  ") + step + ": " + text, flush=True)


def _run(arguments: Namespace) -> int:
    command = arguments.command
    if command == "list":
        for name in cluster_names():
            try:
                cluster = load_cluster(name)
                state = "connected" if Connection(cluster).connected() else "not connected"
                print(name + ": " + cluster.host + ", " + cluster.directory + " (" + state + ")")
            except ClusterError as error:
                print(name + ": " + str(error))
        return 0
    if command in ("add", "change"):
        given = {key: getattr(arguments, key) for key in _SETTINGS if getattr(arguments, key) is not None}
        if command == "change":
            old = load_cluster(arguments.name)
            cluster = replace(old, **given)
            if (cluster.host, cluster.ssh_options) != (old.host, old.ssh_options):
                Connection(old).logout()
        else:
            if arguments.name in cluster_names():
                raise ClusterError("There is a cluster " + arguments.name + " already; use change.")
            missing = [option for option in ("host", "directory") if option not in given]
            if missing:
                raise ClusterError("Missing: " + ", ".join("--" + option for option in missing))
            cluster = Cluster(name=arguments.name, **given)
        save_cluster(cluster)
        print("Saved. Next: discopop_cluster login " + cluster.name + " and discopop_cluster check " + cluster.name)
        return 0
    cluster = load_cluster(arguments.name)
    connection = Connection(cluster)
    if command == "login":
        connection.login()
        print("Connected to " + cluster.name + ".")
    elif command == "logout":
        print("Disconnected." if connection.logout() else "There was no connection.")
    elif command == "remove":
        connection.logout()
        delete_cluster(cluster.name)
        print("Removed. What is in " + cluster.directory + " on the cluster was not deleted.")
    elif command == "sync":
        return _sync(RemoteProject(connection, arguments.project), cluster, arguments.yes)
    elif command == "clean":
        remote = RemoteProject(connection, arguments.project)
        deleted = remote.clean(KEEP_PROJECT if arguments.keep_project else DELETE_ALL)
        print("Deleted." if deleted else "There is nothing of this project on the cluster.")
    elif command == "check":
        return 0 if check(connection, arguments.submit, arguments.wait, _report) else 1
    return 0


def main() -> None:
    try:
        sys.exit(_run(build_parser().parse_args()))
    except ClusterError as error:
        print("ERROR: " + str(error), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
