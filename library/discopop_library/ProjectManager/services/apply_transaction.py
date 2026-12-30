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
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set

MARKER_FILE = os.path.join("project", "apply_in_progress.json")
BACKUP_DIRECTORY = os.path.join("project", "apply_backup")
_INDEX = "index.json"
# files written next to a patched file by ``patch`` and the applicator
SIDE_SUFFIXES = (".orig", ".rej", ".line_mapping_tmp")
# files that differ from the backup when a restore starts are saved here first
PRE_RESTORE_DIRECTORY = os.path.join("project", "apply_backup.pre_restore")

# one change of the sources at a time in this process (the GUI never starts two, but nothing else guarantees it)
WRITE_LOCK = threading.Lock()
# the directories (``.discopop``) in which this process holds an open transaction; guarded by ``_ACTIVE_LOCK``
_ACTIVE: Set[str] = set()
_ACTIVE_LOCK = threading.Lock()


def _set_active(dot_dp: str, active: bool) -> None:
    with _ACTIVE_LOCK:
        if active:
            _ACTIVE.add(os.path.realpath(dot_dp))
        else:
            _ACTIVE.discard(os.path.realpath(dot_dp))


def _is_active(dot_dp: str) -> bool:
    with _ACTIVE_LOCK:
        return os.path.realpath(dot_dp) in _ACTIVE


def boot_id() -> str:
    """The id of the current boot of the machine ("" where it is not known)."""
    try:
        with open("/proc/sys/kernel/random/boot_id", "r") as f:
            return f.read().strip()
    except OSError:
        return ""


def process_start_time(pid: int) -> str:
    """When process ``pid`` started, in clock ticks since boot (field 22 of ``/proc/<pid>/stat``); "" where that is
    not available (other systems than Linux) or the process does not exist."""
    try:
        with open(f"/proc/{pid}/stat", "r") as f:
            text = f.read()
        # the command name (field 2) may contain spaces and parentheses: count the fields after the last ")"
        return text[text.rindex(")") + 2 :].split()[19]
    except (OSError, ValueError, IndexError):
        return ""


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


def write_json_atomically(path: str, data: Any, indent: Optional[int] = None) -> None:
    """Write ``data`` next to ``path`` and move it over: a killed process leaves the old file or the new one."""
    temporary = path + ".tmp"
    try:
        with open(temporary, "w") as f:
            json.dump(data, f, indent=indent)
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
        _set_active(dot_dp, True)
        try:
            self._persist(action, suggestion_ids, targets)
        except BaseException:
            _set_active(dot_dp, False)
            raise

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
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "boot_id": boot_id(),
                "start_time": process_start_time(os.getpid()),
            },
        )

    def finish(self, keep: bool) -> List[str]:
        """Settle the files: ``keep`` the changes (only the backup files of ``patch`` are removed, or put back if
        they were there before), else restore everything; the paths that could not be restored. Marker and backup
        stay until :meth:`close`, so a failure while the result is recorded can still be recovered."""
        if keep:
            return restore(self._side)
        return restore({**self._sources, **self._side, **self._records})

    def close(self) -> None:
        """End the transaction: remove marker and backup."""
        clear_marker(self._dot_dp)
        _set_active(self._dot_dp, False)

    def abandon(self) -> None:
        """This process does no longer work on the transaction, but marker and backup stay: it counts as interrupted
        (the files could not be restored, the result not be recorded, or the work was cut off)."""
        _set_active(self._dot_dp, False)


def clear_marker(dot_dp: str) -> None:
    """Remove the marker and the backup (the marker first: without it the backup is garbage)."""
    try:
        os.remove(_marker_path(dot_dp))
    except OSError:
        pass
    shutil.rmtree(_backup_path(dot_dp), ignore_errors=True)


@dataclass(frozen=True)
class Interrupted:
    """An apply / undo that did not finish (the process ended meanwhile), or one that runs in another process."""

    action: str
    suggestions: List[str]
    targets: List[str]
    started_at: float
    # a process that is alive wrote the marker
    live: bool = False
    # the marker could not be read, only its backup is known
    unknown: bool = False


def _alive(dot_dp: str, pid: int, host: str, boot: str, start_time: str) -> bool:
    """Does the process that wrote the marker still run its operation? This process only while it holds an open
    transaction; another one if its pid exists and, where recorded, belongs to the same boot and start time (a pid
    can be reused after a reboot or a long time)."""
    if host != socket.gethostname() or pid <= 0:
        return False
    if pid == os.getpid():
        return _is_active(dot_dp)
    if boot and boot_id() and boot != boot_id():
        return False
    if start_time:
        current = process_start_time(pid)
        if current and current != start_time:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # PermissionError: it exists
        return True
    return True


def _read_marker(dot_dp: str) -> Optional[Interrupted]:
    path = _marker_path(dot_dp)
    if not os.path.lexists(path):
        return None
    try:
        with open(path, "r") as f:
            data = json.load(f)
        pid = int(data.get("pid", 0))
        host = str(data.get("host", ""))
        return Interrupted(
            str(data.get("action", "")),
            [str(s) for s in data.get("suggestions", [])],
            [str(t) for t in data.get("targets", [])],
            float(data.get("started_at", 0.0)),
            live=_alive(dot_dp, pid, host, str(data.get("boot_id", "")), str(data.get("start_time", ""))),
        )
    except (OSError, ValueError, TypeError, AttributeError):
        # a marker that cannot be read, next to a backup: what it announced is unknown, the backup is kept
        if os.path.isdir(_backup_path(dot_dp)):
            return Interrupted("", [], [], 0.0, unknown=True)
        return None


def interrupted_operation(dot_dp: str) -> Optional[Interrupted]:
    """The operation that was interrupted, None if there is none (or one runs in a live process, see
    :func:`running_operation`)."""
    marker = _read_marker(dot_dp)
    return None if marker is None or marker.live else marker


def running_operation(dot_dp: str) -> Optional[Interrupted]:
    """The operation a live process (another window) runs right now, None if there is none."""
    marker = _read_marker(dot_dp)
    return marker if marker is not None and marker.live else None


def _load_backup(dot_dp: str) -> Dict[str, FileState]:
    backup = _backup_path(dot_dp)
    with open(os.path.join(backup, _INDEX), "r") as f:
        index = json.load(f)
    states: Dict[str, FileState] = {}
    for entry in index:
        content: Optional[bytes] = None
        if entry["blob"] is not None:
            with open(os.path.join(backup, entry["blob"]), "rb") as g:
                content = g.read()
        states[entry["path"]] = FileState(content, int(entry["mode"]), int(entry["mtime_ns"]))
    return states


def changed_since_backup(dot_dp: str) -> List[str]:
    """The sources whose content differs from the backup: patched by the interrupted operation, or edited since (the
    two cannot be told apart). Empty if the backup cannot be read."""
    marker = _read_marker(dot_dp)
    try:
        states = _load_backup(dot_dp)
    except (OSError, ValueError, KeyError, TypeError):
        return []
    sources = marker.targets if marker is not None and marker.targets else list(states)
    changed = []
    for path in sources:
        state = states.get(path)
        if state is None or state.content is None:
            continue
        try:
            with open(path, "rb") as f:
                if f.read() != state.content:
                    changed.append(path)
        except OSError:
            changed.append(path)
    return changed


def _save_before_restore(dot_dp: str, paths: Sequence[str]) -> None:
    """Copy the current content of ``paths`` to ``apply_backup.pre_restore/``, with an index of their origin."""
    if not paths:
        return
    directory = os.path.join(dot_dp, PRE_RESTORE_DIRECTORY)
    os.makedirs(directory, exist_ok=True)
    index_path = os.path.join(directory, _INDEX)
    try:
        with open(index_path, "r") as f:
            index = json.load(f)
    except (OSError, ValueError):
        index = []
    stamp = str(int(time.time()))
    for path in paths:
        if not os.path.isfile(path):
            continue
        name = f"{stamp}_{len(index)}_{os.path.basename(path)}"
        shutil.copy2(path, os.path.join(directory, name))
        index.append({"path": path, "saved_as": name})
    write_json_atomically(index_path, index)


def recover_interrupted(dot_dp: str, restore_files: bool) -> List[str]:
    """Deal with an interrupted operation: put the files back from its backup (``restore_files``) or keep what is
    there, and remove marker and backup. Sources that differ from the backup are copied to
    ``apply_backup.pre_restore/`` before they are overwritten. The paths that could not be restored (marker and
    backup stay then)."""
    with WRITE_LOCK:
        if running_operation(dot_dp) is not None:
            return ["an operation of another process that is still running"]
        problems: List[str] = []
        if restore_files:
            backup = _backup_path(dot_dp)
            try:
                states = _load_backup(dot_dp)
            except (OSError, ValueError, KeyError, TypeError):
                return ["the backup in " + backup]
            try:
                _save_before_restore(dot_dp, changed_since_backup(dot_dp))
            except OSError as error:
                return ["the copy of the edited files (" + (error.strerror or str(error)) + ")"]
            problems = restore(states)
        if not problems:
            clear_marker(dot_dp)
        return problems
