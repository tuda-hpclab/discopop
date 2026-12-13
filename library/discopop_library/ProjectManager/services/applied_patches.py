# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Which patches are in the sources: a hash of the patch of every suggestion the Apply Suggestions stage applied.

The patch applicator records only ids. A pattern detection that runs again regenerates ``patch_generator`` and may
give an id to another suggestion (or none); undoing the old one with the new patch would damage the sources, and the
new one would be taken for "already applied". The hashes tell the two apart. Suggestions applied by the command line
have no hash and are only checked for the patch's existence. No GUI toolkit is imported.
"""

import hashlib
import json
import os
from typing import Dict, Iterable, List, Optional

from discopop_library.ProjectManager.services.apply_transaction import write_json_atomically
from discopop_library.ProjectManager.services.patches import PATCH_GENERATOR_DIRECTORY, PATCH_SUFFIX

HASHES_FILE = os.path.join("project", "applied_patch_hashes.json")
CHANGED = "its patch changed"
MISSING = "its patch no longer exists"


def patch_hash(dot_dp: str, suggestion_id: str) -> Optional[str]:
    """A hash of the patch files of a suggestion; None if it has none."""
    directory = os.path.join(dot_dp, PATCH_GENERATOR_DIRECTORY, suggestion_id)
    try:
        names = sorted(n for n in os.listdir(directory) if n.endswith(PATCH_SUFFIX))
        digest = hashlib.sha1()
        for name in names:
            with open(os.path.join(directory, name), "rb") as f:
                digest.update(name.encode() + b"\0" + f.read() + b"\0")
    except OSError:
        return None
    return digest.hexdigest()[:16] if names else None


def _read(dot_dp: str) -> Dict[str, str]:
    try:
        with open(os.path.join(dot_dp, HASHES_FILE), "r") as f:
            return {str(k): str(v) for k, v in json.load(f).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def remember_patches(dot_dp: str, applied: Iterable[str], forgotten: Iterable[str] = ()) -> None:
    """Store the hash of the patch of every id of ``applied`` and drop those of ``forgotten``; raises ``OSError``."""
    hashes = _read(dot_dp)
    for suggestion_id in applied:
        value = patch_hash(dot_dp, suggestion_id)
        if value is not None:
            hashes[suggestion_id] = value
    for suggestion_id in forgotten:
        hashes.pop(suggestion_id, None)
    write_json_atomically(os.path.join(dot_dp, HASHES_FILE), hashes)


def applied_patch_problems(dot_dp: str, applied: Iterable[str]) -> Dict[str, str]:
    """The applied suggestions whose patch was regenerated or removed since: id -> why it cannot be undone."""
    hashes = _read(dot_dp)
    problems: Dict[str, str] = {}
    for suggestion_id in applied:
        current = patch_hash(dot_dp, suggestion_id)
        if current is None:
            problems[suggestion_id] = MISSING
        elif suggestion_id in hashes and hashes[suggestion_id] != current:
            problems[suggestion_id] = CHANGED
    return problems


def problem_text(problems: Dict[str, str]) -> str:
    """ "The patch of suggestion 4 changed or no longer exists", for the ids of ``problems``."""
    ids: List[str] = list(problems)
    if len(ids) == 1:
        return f"The patch of suggestion {ids[0]} changed or no longer exists"
    return f"The patches of suggestions {', '.join(ids)} changed or no longer exist"
