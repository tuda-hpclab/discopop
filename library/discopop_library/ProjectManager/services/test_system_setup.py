# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import math
from pathlib import Path
from typing import Any, Dict

import pytest

from discopop_library.discopop_optimizer.classes.system import system_store as store
from discopop_library.ProjectManager.services.system_setup import (
    CONNECTION_FIELDS,
    HOST_FIELDS,
    PROJECT,
    SPEEDUP,
    TO_DEVICE,
    USER,
    SystemSetup,
    SystemStoreError,
)


def measured(speedup: float = 3.5) -> Dict[str, Any]:
    return {"speedup": speedup, "compute_init_delays[us]": {"doall": 9.0, "reduction": 8.0}, "compiler": "clang++"}


@pytest.fixture
def dot_dp(tmp_path: Path) -> str:
    """A project using the system of the user, which was measured for 4 threads."""
    path = str(tmp_path / ".discopop")
    store.store_host_values(path, 4, measured())
    return path


def test_a_new_user_starts_with_default_values_which_are_not_stored(tmp_path: Path, user_system_in_tmp: Path) -> None:
    setup = SystemSetup(str(tmp_path), 4)
    draft = setup.draft
    assert (setup.scope, draft.host_values, setup.is_modified) == (USER, None, False)
    assert [draft.get(0, field) for field in HOST_FIELDS] == [4, 20, 40]
    assert [(draft.get_name(i), draft.is_enabled(i)) for i in draft.device_ids] == [
        ("Host CPU", True),
        ("GPU 1", False),
        ("GPU 2", False),
    ]
    # another device changes: the computer still has to be measured
    draft.set_enabled(1, True)
    setup = setup.save()
    assert json.loads(user_system_in_tmp.read_text())["host_values"] == {} and setup.draft.is_enabled(1)
    assert not (tmp_path / "project").exists()


def test_an_entered_value_is_no_longer_measured(dot_dp: str) -> None:
    setup = SystemSetup(dot_dp, 4)
    setup.draft.set(0, SPEEDUP, 3.5)
    assert not setup.is_modified
    setup.draft.set(0, SPEEDUP, 3.0)
    setup = setup.save()
    assert setup.draft.host_values == {**measured(3.0), "compiler": None}
    configuration = store.resolve(dot_dp, 4)
    assert configuration["devices"][0]["speedup"] == 3.0 and "calibration" not in configuration


def test_the_project_starts_with_a_copy_and_keeps_its_system(dot_dp: str, user_system_in_tmp: Path) -> None:
    before = user_system_in_tmp.read_text()
    setup = SystemSetup(dot_dp, 4)
    setup.select_scope(PROJECT)
    assert setup.is_modified
    setup.draft.set(0, SPEEDUP, 2.0)
    setup = setup.save()
    assert setup.scope == PROJECT and user_system_in_tmp.read_text() == before
    assert store.resolve(dot_dp, 4)["devices"][0]["speedup"] == 2.0

    setup.select_scope(USER)
    assert setup.draft.get(0, SPEEDUP) == 3.5
    setup = setup.save()
    assert store.resolve(dot_dp, 4)["devices"][0]["speedup"] == 3.5
    setup.select_scope(PROJECT)
    assert setup.draft.get(0, SPEEDUP) == 2.0


def test_the_slowdown_belongs_to_the_project(dot_dp: str, tmp_path: Path) -> None:
    setup = SystemSetup(dot_dp, 4)
    setup.slowdown = 45.0
    setup = setup.save()
    assert setup.scope == USER and store.resolve(dot_dp, 4)["hotspot_slowdown"] == 45
    assert store.resolve(str(tmp_path / "other"), 4)["hotspot_slowdown"] == 20


def test_devices_can_be_added_and_removed(dot_dp: str) -> None:
    setup = SystemSetup(dot_dp, 4)
    draft = setup.draft
    draft.set_name(1, " Fast ")
    draft.set(1, TO_DEVICE, 12000.0)
    assert draft.add_gpu(1) == 3 and draft.get_name(3) == "Fast (copy)" and draft.get(3, TO_DEVICE) == 12000
    draft.remove(1)
    draft.remove(draft.host_id)  # not possible
    draft.set_enabled(draft.host_id, False)  # nor this
    assert draft.device_ids == [0, 2, 3] and draft.is_enabled(0)  # the IDs of the others stay
    assert draft.add_gpu() == 1 and draft.get_name(1) == "GPU 1"
    setup = setup.save()
    assert setup.draft.device_ids == [0, 2, 3, 1]
    draft = setup.draft
    draft.set_name(3, "GPU 3")  # the default
    assert "name" not in draft.get_device(3)


@pytest.mark.parametrize("value", [0.0, -1.0, math.nan, math.inf])
def test_invalid_values_are_not_saved(dot_dp: str, user_system_in_tmp: Path, value: float) -> None:
    before = user_system_in_tmp.read_text()
    setup = SystemSetup(dot_dp, 4)
    setup.draft.set(1, TO_DEVICE, value)
    assert setup.get_errors() == ["GPU 1: Host to device has to be a number greater than 0."]
    with pytest.raises(SystemStoreError):
        setup.save()
    setup.draft.set(1, TO_DEVICE, 5.0)
    setup.slowdown = value
    assert setup.get_errors() == ["The hotspot slowdown has to be a number greater than 0."]
    assert user_system_in_tmp.read_text() == before


def test_the_speedup_is_limited_by_the_threads(dot_dp: str) -> None:
    store.store_host_values(dot_dp, 4, measured(4.1))  # the calibration accepts it
    setup = SystemSetup(dot_dp, 4)
    assert setup.get_errors() == []
    setup.draft.set(0, SPEEDUP, 4.2)
    assert "number of threads (4)" in setup.get_errors()[0]


def test_a_device_without_a_connection(dot_dp: str) -> None:
    setup = SystemSetup(dot_dp, 4)
    del setup.draft.get_device(1)["transfer_speeds"], setup.draft.get_device(1)["transfer_init_delays[us]"]
    assert setup.get_errors() == []
    setup.draft.set(1, TO_DEVICE, 5.0)
    assert len(setup.get_errors()) == len(CONNECTION_FIELDS) - 1  # all of them or none


def test_changes_made_meanwhile_are_kept(dot_dp: str, user_system_in_tmp: Path) -> None:
    setup = SystemSetup(dot_dp, 4)
    store.store_host_values(dot_dp, 8, measured(6.0))  # by a prediction
    document = json.loads(user_system_in_tmp.read_text())
    document["unknown"] = 1
    user_system_in_tmp.write_text(json.dumps(document))
    setup.draft.set_enabled(1, True)
    setup.save()
    stored = json.loads(user_system_in_tmp.read_text())
    assert stored["host_values"]["8"]["speedup"] == 6 and stored["unknown"] == 1 and stored["devices"][1]["enabled"]
