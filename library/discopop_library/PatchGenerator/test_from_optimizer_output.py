# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Patches of the configurations selected by the optimizer."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from discopop_library.PatchGenerator import from_optimizer_output as module


def _data_movement(source_device_id: int, target_device_id: int, cu_id: str) -> Dict[str, Any]:
    return {
        "source_node_id": 1,
        "target_node_id": 1,
        "source_device_id": source_device_id,
        "target_device_id": target_device_id,
        "write_data_access": {"memory_region": "S1", "unique_id": 0, "var_name": "a", "from_call": False},
        "is_first_data_occurrence": True,
        "source_cu_id": cu_id,
        "target_cu_id": cu_id,
        "range": None,
        "delete_data": source_device_id == target_device_id,
        "copy_delete_data": False,
    }


def test_data_staying_on_the_host_needs_no_position(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The exit node 0:2 of a function has the file id 0, which belongs to no source file."""
    source = tmp_path / "code.c"
    source.write_text("int a;\nint b;\n")
    (tmp_path / "explorer").mkdir()
    (tmp_path / "explorer" / "detection_result_dump.json").write_text("{}")
    (tmp_path / "patch_generator").mkdir()
    monkeypatch.chdir(tmp_path)
    positions = {"0:2": "0:2", "1:1": "1:2"}
    pet = SimpleNamespace(node_at=lambda cu_id: SimpleNamespace(start_position=lambda: positions[cu_id]))
    monkeypatch.setattr("jsonpickle.decode", lambda *_, **__: SimpleNamespace(pet=pet))
    output = {
        "pattern_id": 7,
        "host_device_id": 0,
        "applied_patterns": [],
        "data_movement": [_data_movement(0, 0, "0:2"), _data_movement(0, 1, "1:1")],
    }
    arguments: Any = SimpleNamespace(verbose=False, CC="clang", CXX="clang++")

    module.from_optimizer_output({1: source}, {}, json.dumps(output), arguments, "patch_generator")

    [patch] = (tmp_path / "patch_generator" / "7").iterdir()
    assert "+#pragma omp target enter data map(to:a) device(1)" in patch.read_text().replace("+  ", "+")
