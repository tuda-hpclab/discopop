# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Devices of the system configuration are only considered if they are enabled."""

import json
from pathlib import Path
from typing import Any, Dict, cast

import pytest

from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.classes.system.System import System
from discopop_library.discopop_optimizer.classes.system.devices.CPU import CPU
from discopop_library.discopop_optimizer.classes.system.devices.GPU import GPU
from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration


def _load_default(path: Path) -> Dict[str, Any]:
    generate_default_system_configuration(str(path))
    return cast(Dict[str, Any], json.loads(path.read_text()))


def _build_system(path: Path, configuration: Dict[str, Any]) -> System:
    path.write_text(json.dumps(configuration))
    return System(OptimizerArguments(**{**_ARGUMENTS, "system_configuration_path": str(path)}))


_ARGUMENTS: Dict[str, Any] = {
    "log_level": "WARNING",
    "write_log": False,
    "verbose": False,
    "interactive": False,
    "interactive_export": "None",
    "doall_microbench_file": "None",
    "reduction_microbench_file": "None",
    "allow_nested_parallelism": False,
    "plot": False,
    "calibrate": False,
    "check_called_function_for_nested_parallelism": True,
    "profiling": False,
    "pruning_level": 0,
    "optimization_level": 0,
    "optimization_level_2_parameters": None,
    "single_suggestions": False,
    "pin_function_calls_to_host": False,
}


def test_the_default_configuration_considers_the_cpu_only(tmp_path: Path) -> None:
    path = tmp_path / "system.json"
    system = _build_system(path, _load_default(path))

    assert system.get_device_ids_by_type(CPU) == [0]
    assert system.get_device_ids_by_type(GPU) == []


def test_the_example_gpus_can_be_enabled(tmp_path: Path) -> None:
    path = tmp_path / "system.json"
    configuration = _load_default(path)
    configuration["devices"][1]["enabled"] = True
    del configuration["devices"][2]["enabled"]  # devices without the property are enabled

    assert _build_system(path, configuration).get_device_ids_by_type(GPU) == [1, 2]


def test_the_host_device_has_to_be_enabled(tmp_path: Path) -> None:
    path = tmp_path / "system.json"
    configuration = _load_default(path)
    configuration["devices"][0]["enabled"] = False

    with pytest.raises(ValueError, match="host device 0"):
        _build_system(path, configuration)
