# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""When the Apply Suggestions stage last changed the project's sources.

The stages whose results depend on the sources (Build, Profiling, Pattern Detection) are stale when they are older
than this change (``services/workflow_status.py``). The record is one small file below ``.discopop/project``; no GUI
toolkit is imported.
"""

import json
import os
import time
from typing import Iterable, Optional

CHANGES_FILE = "source_changes.json"


def source_changes_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, "project", CHANGES_FILE)


def record_source_change(dot_dp: str, action: str, suggestion_ids: Iterable[str], when: Optional[float] = None) -> None:
    """Note that suggestions were ``action`` (``"apply"`` / ``"undo"``) applied to the sources just now."""
    path = source_changes_path(dot_dp)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(
            {
                "changed_at": time.time() if when is None else when,
                "action": action,
                "suggestions": list(suggestion_ids),
            },
            f,
        )


def last_source_change(dot_dp: str) -> Optional[float]:
    """The time (``time.time()``) of the last recorded change, None if there was none or the record is unreadable."""
    try:
        with open(source_changes_path(dot_dp), "r") as f:
            value = json.load(f)["changed_at"]
        return float(value)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def changed_after(dot_dp: str, produced_at: Optional[float]) -> bool:
    """Whether the sources were changed after something was produced at ``produced_at`` (None: it was not)."""
    changed = last_source_change(dot_dp)
    return changed is not None and produced_at is not None and produced_at < changed
