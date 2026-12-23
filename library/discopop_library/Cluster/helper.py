# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The part of DiscoPoP that runs on a cluster: what the jobs of the autotuner (``EmpiricalAutotuning/package.py``) and
its program for the login node (``cluster_remote.py``) import, copied from this installation, so that both sides always
are the same version.

``<directory of the cluster>/helper`` holds one directory per version (a hash of the files) and a virtual environment
with the few other packages the files import. What was not used for a month is deleted.
"""

import ast
import hashlib
import importlib.util
import os
import shlex
import sys
import tempfile
from dataclasses import dataclass
from typing import Dict, Iterator, Set, Tuple

from discopop_library.Cluster.connection import Connection
from discopop_library.Cluster.settings import ClusterError

# what the nodes and the login node start
ENTRIES = (
    "discopop_library.EmpiricalAutotuning.package",
    "discopop_library.EmpiricalAutotuning.cluster_remote",
)
IMPORT = "import " + ", ".join(ENTRIES)
_OWN = ("discopop_library", "discopop_explorer", "discopop_hotspot_analyzer")
_INSTALL_SECONDS = 900


@dataclass(frozen=True)
class Helper:
    # on the cluster: the files, and the interpreter that can import them
    directory: str
    python: str
    # the commands that make the interpreter available
    setup: str = ""

    def command(self, code: str, *arguments: str) -> str:
        """Execute ``code`` with the modules of the helper, for a shell. Not with PYTHONPATH, which would also affect
        the programs of the project."""
        start = "import sys; sys.path[:0] = " + repr([self.directory]) + "; " + code
        setup = self.setup + "\n" if self.setup else ""
        return setup + shlex.join([self.python, "-c", start, *arguments])


def _imports(tree: ast.AST) -> Iterator[str]:
    """All imports, also those inside of functions, but not those for type checkers only."""
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test):
            continue
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module
            # a module or a name in the module
            yield from (node.module + "." + alias.name for alias in node.names)
        yield from _imports(node)


def helper_files() -> Tuple[Dict[str, str], Set[str]]:
    """The files of the helper (relative path -> path here), and the other packages they import."""
    files: Dict[str, str] = {}
    packages: Set[str] = set()
    roots: Dict[str, str] = {}
    modules, seen = list(ENTRIES), set()
    while modules:
        parts = modules.pop().split(".")
        if parts[0] not in _OWN:
            if parts[0] not in sys.stdlib_module_names:
                packages.add(parts[0])
            continue
        if parts[0] not in roots:
            found = importlib.util.find_spec(parts[0])
            if found is None or not found.submodule_search_locations:
                raise ClusterError("The package " + parts[0] + " is not installed.")
            roots[parts[0]] = os.path.dirname(list(found.submodule_search_locations)[0])
        for length in range(1, len(parts) + 1):
            base = "/".join(parts[:length])
            for name in (base + ".py", base + "/__init__.py"):
                path = os.path.join(roots[parts[0]], name)
                if name not in seen and os.path.isfile(path):
                    seen.add(name)
                    files[name] = path
                    with open(path, encoding="utf-8") as file:
                        modules.extend(_imports(ast.parse(file.read())))
    return files, packages


def _version(files: Dict[str, str]) -> str:
    digest = hashlib.sha256()
    for name in sorted(files):
        with open(files[name], "rb") as file:
            digest.update(name.encode() + b"\0" + hashlib.sha256(file.read()).digest())
    return digest.hexdigest()[:16]


def _succeed(connection: Connection, command: str, problem: str, timeout: float = 60) -> str:
    answer = connection.run(command, timeout=timeout)
    if answer.returncode != 0:
        raise ClusterError(problem + "\n" + (answer.stderr.strip() or answer.stdout.strip())[-2000:])
    return answer.stdout.strip()


def prepare_helper(connection: Connection) -> Helper:
    """Copy the helper and create its environment, as far as they are missing."""
    cluster = connection.cluster
    files, packages = helper_files()
    base = cluster.directory + "/helper"
    directory = base + "/" + _version(files)
    needed = " ".join(sorted(packages))
    environment = (
        base + "/venv-" + hashlib.sha256("\0".join([cluster.python, cluster.setup, needed]).encode()).hexdigest()[:8]
    )
    helper = Helper(directory, environment + "/bin/python", cluster.setup)

    state = (
        "cd "
        + shlex.quote(cluster.directory)
        + ' 2>/dev/null; for d in {0} {1}; do [ -e "$d/.complete" ] && touch "$d" && echo yes || echo no; done'
    )
    present = _succeed(
        connection, state.format(shlex.quote(directory), shlex.quote(environment)), "The helper cannot be looked for."
    ).split()
    if present == ["yes", "yes"]:
        return helper
    if present[0] == "no":
        _succeed(connection, "mkdir -p " + shlex.quote(directory), "The directory of the helper cannot be created.")
        with tempfile.TemporaryDirectory(prefix="discopop_helper_") as staging:
            for name, path in files.items():
                os.makedirs(os.path.dirname(os.path.join(staging, name)), exist_ok=True)
                os.symlink(path, os.path.join(staging, name))
            answer = connection.rsync(["-rLtz", "--delete", staging + "/", connection.remote(directory + "/")])
        if answer.returncode != 0:
            raise ClusterError("The helper cannot be transferred.\n" + answer.stderr.strip())
        _succeed(connection, "touch " + shlex.quote(directory + "/.complete"), "The helper cannot be completed.")
    if present[1] == "no":
        quoted = shlex.quote(environment)
        install = (
            (cluster.setup + "\n" if cluster.setup else "")
            + "rm -rf "
            + quoted
            + " && "
            + cluster.python
            + " -m venv "
            + quoted
            + " && "
            + quoted
            + "/bin/python -m pip install --quiet --disable-pip-version-check "
            + needed
            + " && touch "
            + quoted
            + "/.complete"
        )
        _succeed(connection, install, "The Python environment of the helper cannot be created.", _INSTALL_SECONDS)
    _succeed(connection, helper.command(IMPORT), "The helper does not work on the cluster.")
    _succeed(
        connection,
        "find "
        + shlex.quote(base)
        + " -mindepth 1 -maxdepth 1 -mtime +30 -exec test -e {}/.complete ';' -exec rm -rf {} +",
        "Old versions of the helper cannot be deleted.",
    )
    return helper
