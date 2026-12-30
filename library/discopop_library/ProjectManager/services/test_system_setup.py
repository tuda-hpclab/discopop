# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict

import pytest

from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration
from discopop_library.ProjectManager.services import system_setup as service


@pytest.fixture
def path(tmp_path: Path) -> Path:
    """The default file (8 threads, two disabled GPUs), measured, with keys the window does not know."""
    file = tmp_path / "system_configuration.json"
    generate_default_system_configuration(str(file))
    document = json.loads(file.read_text())
    document["calibration"] = {"compiler": "clang++-19", "threads": 8}
    document["unknown"] = {"a": [1]}
    document["devices"][0].update({"threads": 8, "speedup": 6.25, "vendor": "x"})
    file.write_text(json.dumps(document))
    return file


def read(path: Path) -> Dict[str, Any]:
    document: Dict[str, Any] = json.loads(path.read_text())
    return document


def test_load(path: Path) -> None:
    setup = service.load(str(path))
    assert [(d.device_id, d.kind, d.enabled) for d in setup.devices] == [
        (0, "CPU", True),
        (1, "GPU", False),
        (2, "GPU", False),
    ]
    assert (setup.host_id, setup.threads, setup.measured_with) == (0, 8, "clang++-19")
    assert setup.values == service.HostValues(6.25, 20, 40, 20)


def test_only_the_edited_values_change(path: Path) -> None:
    before = read(path)
    setup = service.load(str(path))
    saved = service.save(setup, replace(setup.values, hotspot_slowdown=45.0))
    before["hotspot_slowdown"] = 45.0
    assert read(path) == before  # still measured
    assert saved.values.hotspot_slowdown == 45 and saved.measured_with == "clang++-19"
    assert [file.name for file in path.parent.iterdir()] == [path.name]


@pytest.mark.parametrize("name", service.MEASURED)
def test_an_edited_value_is_no_longer_measured(path: Path, name: str) -> None:
    before = read(path)
    setup = service.load(str(path))
    saved = service.save(setup, replace(setup.values, **{name: 3.5}))
    del before["calibration"]
    host = before["devices"][0]
    if name == "speedup":
        host["speedup"] = 3.5
    else:
        host["compute_init_delays[us]"][name.split("_")[0]] = 3.5
    assert read(path) == before
    assert saved.measured_with is None


def test_a_missing_reduction_delay_keeps_the_shown_value(path: Path) -> None:
    document = read(path)
    del document["devices"][0]["compute_init_delays[us]"]["reduction"]
    path.write_text(json.dumps(document))
    setup = service.load(str(path))
    assert setup.values.reduction_delay == 20
    saved = service.save(setup, replace(setup.values, doall_delay=30.0))
    assert (saved.values.doall_delay, saved.values.reduction_delay) == (30, 20)


def test_a_change_made_meanwhile_is_kept(path: Path) -> None:
    setup = service.load(str(path))
    document = read(path)
    document["devices"][0]["speedup"] = 7.0
    path.write_text(json.dumps(document))
    service.save(setup, replace(setup.values, doall_delay=30.0))
    assert read(path)["devices"][0]["speedup"] == 7.0


@pytest.mark.parametrize("value", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_values_are_not_saved(path: Path, value: float) -> None:
    content = path.read_text()
    setup = service.load(str(path))
    values = replace(setup.values, doall_delay=value)
    assert service.validate(setup, values) == ["Do-all start-up delay has to be a number greater than 0."]
    with pytest.raises(service.SystemSetupError):
        service.save(setup, values)
    assert path.read_text() == content


def test_the_speedup_is_limited_by_the_threads(path: Path) -> None:
    setup = service.load(str(path))
    assert service.validate(setup, replace(setup.values, speedup=8.0)) == []
    assert "number of threads (8)" in service.validate(setup, replace(setup.values, speedup=8.5))[0]
    # the calibration accepts such a value: it does not block editing another one
    document = read(path)
    document["devices"][0]["speedup"] = 8.3
    path.write_text(json.dumps(document))
    setup = service.load(str(path))
    assert service.validate(setup, replace(setup.values, hotspot_slowdown=30.0)) == []


@pytest.mark.parametrize("content", [None, "", "[]", "{}", '{"devices": [], "host_device": 0}'])
def test_a_broken_file(tmp_path: Path, content: "str | None") -> None:
    file = tmp_path / "system_configuration.json"
    if content is not None:
        file.write_text(content)
    with pytest.raises(service.SystemSetupError, match="system_configuration.json"):
        service.load(str(file))
