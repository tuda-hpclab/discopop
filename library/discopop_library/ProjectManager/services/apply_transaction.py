# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""All-or-nothing changes of the project's sources, also across a crash.

A :class:`Transaction` saves every file an apply / undo can change (the patched files, their ``.orig`` / ``.rej`` /
``.line_mapping_tmp`` neighbours and the records of the patch applicator) before it starts, and puts them back if
anything fails. The saved files are also written to ``.discopop/project/apply_backup/`` and announced by the marker
``.discopop/project/apply_in_progress.json`` for as long as the transaction lasts: if the process is killed meanwhile,
the marker is still there at the next start and :func:`recover_interrupted` restores the files (or discards the
backup). No GUI toolkit is imported.
"""

import json
import os
import shutil
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

MARKER_FILE = os.path.join("project", "apply_in_progress.json")
BACKUP_DIRECTORY = os.path.join("project", "apply_backup")
_INDEX = "index.json"
# files written next to a patched file by ``patch`` and the applicator
SIDE_SUFFIXES = (".orig", ".rej", ".line_mapping_tmp")


@dataclass(frozen=True)
class FileState:
    content: Optional[bytes]  # None: the file did not exist
    mode: int = 0
    mtime_ns: int = 0


def snapshot(paths: Sequence[str]) -> Dict[str, FileState]:
    states: Dict[str, FileState] = {}
    for path in paths:
        try:
            info = os.stat(path)
            with open(path, "rb") as f:
                states[path] = FileState(f.read(), info.st_mode, info.st_mtime_ns)
        except OSError:
            states[path] = FileState(None)
    return states


def restore(states: Dict[str, FileState]) -> List[str]:
    """Put the files back as they were (content, permissions, modification time); the paths that could not be."""
    problems: List[str] = []
    for path, state in states.items():
        try:
            if state.content is None:
                if os.path.lexists(path):
                    os.remove(path)
                continue
            try:
                with open(path, "rb") as f:
                    unchanged = f.read() == state.content
            except OSError:
                unchanged = False
            if not unchanged:
                with open(path, "wb") as f:
                    f.write(state.content)
            os.chmod(path, state.mode)
            os.utime(path, ns=(state.mtime_ns, state.mtime_ns))
        except OSError:
            problems.append(path)
    return problems


def write_json_atomically(path: str, data: Any) -> None:
    """Write ``data`` next to ``path`` and move it over: a killed process leaves the old file or the new one."""
    temporary = path + ".tmp"
    try:
        with open(temporary, "w") as f:
            json.dump(data, f)
        os.replace(temporary, path)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def _marker_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, MARKER_FILE)


def _backup_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, BACKUP_DIRECTORY)


class Transaction:
    """The files an ``action`` on ``suggestion_ids`` can change, saved in memory and on disk before it starts.

    Raises ``OSError`` if the backup cannot be written: nothing was changed then.
    """

    def __init__(self, dot_dp: str, action: str, suggestion_ids: Sequence[str], targets: Sequence[str]) -> None:
        self._dot_dp = dot_dp
        applicator = os.path.join(dot_dp, "patch_applicator")
        records = [
            os.path.join(dot_dp, "line_mapping.json"),
            os.path.join(dot_dp, "line_mapping.json.tmp"),
            os.path.join(applicator, "applied_suggestions.json"),
            os.path.join(applicator, "applied_suggestions.json.save"),
            os.path.join(applicator, "application_result.json"),
        ]
        self._sources = snapshot(targets)
        self._side = snapshot([t + suffix for t in targets for suffix in SIDE_SUFFIXES])
        self._records = snapshot(records)
        self._persist(action, suggestion_ids, targets)

    def _persist(self, action: str, suggestion_ids: Sequence[str], targets: Sequence[str]) -> None:
        backup = _backup_path(self._dot_dp)
        shutil.rmtree(backup, ignore_errors=True)
        os.makedirs(backup)
        index = []
        for number, (path, state) in enumerate({**self._sources, **self._side, **self._records}.items()):
            blob = None
            if state.content is not None:
                blob = str(number) + ".bin"
                with open(os.path.join(backup, blob), "wb") as f:
                    f.write(state.content)
            index.append({"path": path, "blob": blob, "mode": state.mode, "mtime_ns": state.mtime_ns})
        write_json_atomically(os.path.join(backup, _INDEX), index)
        # the marker last: where it is, the backup is complete
        write_json_atomically(
            _marker_path(self._dot_dp),
            {
                "action": action,
                "suggestions": list(suggestion_ids),
                "targets": list(targets),
                "started_at": time.time(),
            },
        )

    def finish(self, keep: bool) -> List[str]:
        """End the transaction: ``keep`` the changes (only the backup files of ``patch`` are removed, or put back if
        they were there before), else restore everything. The paths that could not be restored; their backup and
        the marker stay then, for :func:`recover_interrupted`."""
        if keep:
            problems = restore(self._side)
        else:
            problems = restore({**self._sources, **self._side, **self._records})
        if not problems:
            clear_marker(self._dot_dp)
        return problems


def clear_marker(dot_dp: str) -> None:
    """Remove the marker and the backup (the marker first: without it the backup is garbage)."""
    try:
        os.remove(_marker_path(dot_dp))
    except OSError:
        pass
    shutil.rmtree(_backup_path(dot_dp), ignore_errors=True)


@dataclass(frozen=True)
class Interrupted:
    """An apply / undo that did not finish (the process ended meanwhile)."""

    action: str
    suggestions: List[str]
    targets: List[str]
    started_at: float


def interrupted_operation(dot_dp: str) -> Optional[Interrupted]:
    """The operation that was interrupted, None if there is none. While an operation runs it is its own marker: ask
    only when none runs."""
    try:
        with open(_marker_path(dot_dp), "r") as f:
            data = json.load(f)
        return Interrupted(
            str(data.get("action", "")),
            [str(s) for s in data.get("suggestions", [])],
            [str(t) for t in data.get("targets", [])],
            float(data.get("started_at", 0.0)),
        )
    except (OSError, ValueError, TypeError):
        return None


def recover_interrupted(dot_dp: str, restore_files: bool) -> List[str]:
    """Deal with an interrupted operation: put the files back from its backup (``restore_files``) or keep what is
    there, and remove marker and backup. The paths that could not be restored (marker and backup stay then)."""
    problems: List[str] = []
    if restore_files:
        backup = _backup_path(dot_dp)
        try:
            with open(os.path.join(backup, _INDEX), "r") as f:
                index = json.load(f)
            states: Dict[str, FileState] = {}
            for entry in index:
                content: Optional[bytes] = None
                if entry["blob"] is not None:
                    with open(os.path.join(backup, entry["blob"]), "rb") as g:
                        content = g.read()
                states[entry["path"]] = FileState(content, int(entry["mode"]), int(entry["mtime_ns"]))
        except (OSError, ValueError, KeyError, TypeError):
            return ["the backup in " + backup]
        problems = restore(states)
    if not problems:
        clear_marker(dot_dp)
    return problems
