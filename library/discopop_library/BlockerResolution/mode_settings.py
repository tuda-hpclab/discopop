# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The modes a project's runs check in by default (GUI: Settings > Blocker resolution modes).

Stored per project in ``.discopop/project/blocker_resolution_modes.json``; a run without --modes / --mode uses them,
and the GUI's check boxes start from them. Without the file (or with one that cannot be used), DiscoPoP's defaults
(modes.DEFAULT_MODES) apply. Without heavy imports: the GUI reads it.
"""

from __future__ import annotations

import json
import os
from typing import Iterable, Optional, Tuple

from discopop_library.BlockerResolution.modes import DEFAULT_MODES, MODES

SETTINGS_FILE = "blocker_resolution_modes.json"
KEY = "default_modes"


def settings_path(dot_dp_path: str) -> str:
    return os.path.join(dot_dp_path, "project", SETTINGS_FILE)


def stored_default_modes(dot_dp_path: str) -> Optional[Tuple[str, ...]]:
    """the project's own default modes in the order of MODES; None without a usable file (unknown names are left
    out, no mode left means unusable)"""
    try:
        with open(settings_path(dot_dp_path)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    names = data.get(KEY) if isinstance(data, dict) else None
    if not isinstance(names, list):
        return None
    modes = tuple(m for m in MODES if m in names)
    return modes or None


def default_modes(dot_dp_path: str) -> Tuple[str, ...]:
    """the modes a run checks in without --modes / --mode: the project's own, otherwise DiscoPoP's"""
    return stored_default_modes(dot_dp_path) or DEFAULT_MODES


def save_default_modes(dot_dp_path: str, modes: Iterable[str]) -> bool:
    """store the project's default modes; DiscoPoP's defaults are not stored (the file is removed). Returns whether a
    file holds them now. Raises ValueError for an unknown mode or none at all."""
    selected = set(modes)
    unknown = sorted(selected - set(MODES))
    if unknown:
        raise ValueError("unknown mode " + ", ".join(unknown) + " (options: " + ", ".join(MODES) + ")")
    ordered = tuple(m for m in MODES if m in selected)
    if not ordered:
        raise ValueError("select at least one mode")
    path = settings_path(dot_dp_path)
    if ordered == DEFAULT_MODES:
        if os.path.exists(path):
            os.remove(path)
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({KEY: list(ordered)}, f, indent=1)
        f.write("\n")
    return True
