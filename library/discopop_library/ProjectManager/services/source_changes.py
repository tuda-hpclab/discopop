# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Which suggestions the sources held when something was made from them.

What the stages Build, Profiling and Pattern Detection made is only current for the sources it was made from. The
sources change when suggestions are applied or undone (the Apply Suggestions stage, or the patch applicator on the
command line); the set of applied suggestions (``patches.applied_state``, a hash of
``patch_applicator/applied_suggestions.json``) says what they hold. The stage journals every change below
``.discopop/project`` (the state before the first one, then time and state of each change); a change made by the
command line is noticed as a difference between the journal and the applied suggestions, dated by the modification
time of that file. Something made at time *t* is stale if the state at *t* is not the current one, so applying and then
undoing leaves nothing stale. No GUI toolkit is imported; reading costs two small files.
"""

import json
import os
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from discopop_library.ProjectManager.services.apply_transaction import write_json_atomically
from discopop_library.ProjectManager.services.patches import APPLIED_FILE, EMPTY_STATE, applied_state

CHANGES_FILE = "source_changes.json"
# older entries are folded into the initial state
MAX_ENTRIES = 50


def source_changes_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, "project", CHANGES_FILE)


def _read(dot_dp: str) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """(the state before the first entry or None if unknown, the entries by time)."""
    try:
        with open(source_changes_path(dot_dp), "r") as f:
            data = json.load(f)
        entries = [e for e in data["entries"] if isinstance(e, dict) and "at" in e and "state" in e]
        initial = data.get("initial")
        return (str(initial) if initial is not None else None), entries
    except (OSError, ValueError, KeyError, TypeError):
        return None, []


def record_source_change(
    dot_dp: str,
    action: str,
    suggestion_ids: Iterable[str],
    previous_state: str,
    when: Optional[float] = None,
    previous_changed_at: Optional[float] = None,
) -> None:
    """Journal that suggestions were ``action`` (``"apply"`` / ``"undo"`` / ``"forget"``); the applied suggestions now
    are the new state, ``previous_state`` (``patches.applied_state`` before the change) the one before.

    A difference between the journal and ``previous_state`` is a change made outside the stage (the patch
    applicator's command line); it is journaled first, dated ``previous_changed_at`` (the modification time of the
    record of the applied suggestions before this change; now if unknown). Raises ``OSError`` if the journal cannot be
    written.
    """
    initial, entries = _read(dot_dp)
    if initial is None:
        initial = EMPTY_STATE
    now = time.time() if when is None else when
    if (str(entries[-1]["state"]) if entries else initial) != previous_state:
        entries.append(
            {
                "at": previous_changed_at if previous_changed_at is not None else now,
                "state": previous_state,
                "action": "outside",
                "suggestions": [],
            }
        )
    entries.append({"at": now, "state": applied_state(dot_dp), "action": action, "suggestions": list(suggestion_ids)})
    while len(entries) > MAX_ENTRIES:
        initial = str(entries.pop(0)["state"])
    path = source_changes_path(dot_dp)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json_atomically(path, {"initial": initial, "entries": entries})


def _timeline(dot_dp: str) -> Tuple[str, List[Tuple[float, str]]]:
    """The state before the first change and the (time, state) of the changes, including one made outside the GUI."""
    initial, entries = _read(dot_dp)
    timeline = [(float(e["at"]), str(e["state"])) for e in entries]
    if initial is None:
        initial = EMPTY_STATE
    current = applied_state(dot_dp)
    if (timeline[-1][1] if timeline else initial) != current:
        # the applied suggestions differ from what was journaled: the patch applicator ran elsewhere
        try:
            timeline.append((os.path.getmtime(os.path.join(dot_dp, APPLIED_FILE)), current))
        except OSError:
            pass
    return initial, timeline


def last_source_change(dot_dp: str) -> Optional[float]:
    """The time of the last change of the applied suggestions, None if there was none."""
    _initial, timeline = _timeline(dot_dp)
    return timeline[-1][0] if timeline else None


def changed_after(dot_dp: str, produced_at: Optional[float]) -> bool:
    """Whether the applied suggestions now differ from those the sources held when something was made at
    ``produced_at`` (None: it does not exist, nothing is stale)."""
    if produced_at is None:
        return False
    initial, timeline = _timeline(dot_dp)
    state = initial
    for at, entry_state in timeline:
        if at <= produced_at:
            state = entry_state
    return state != applied_state(dot_dp)
