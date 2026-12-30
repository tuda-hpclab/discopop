# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from pathlib import Path

import pytest

from discopop_library.discopop_optimizer.classes.system import system_store


@pytest.fixture(autouse=True)
def user_system_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The system of the user is stored in a temporary file, never in the home directory."""
    path = tmp_path / "home" / "system.json"
    monkeypatch.setattr(system_store, "user_path", lambda: str(path))
    return path
