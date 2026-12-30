# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from discopop_library.discopop_optimizer.classes.system import system_store as store
from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration


def _write_older_file(dot_dp: Path, name: str, threads: int, **values: Any) -> Dict[str, Any]:
    path = dot_dp / "optimizer" / name
    path.parent.mkdir(exist_ok=True)
    generate_default_system_configuration(str(path))
    document: Dict[str, Any] = json.loads(path.read_text())
    document["devices"][0].update({"threads": threads, "speedup": threads - 0.5})
    document.update(values)
    path.write_text(json.dumps(document))
    return document


def test_older_files_are_a_system_of_the_project(tmp_path: Path) -> None:
    measured = {"compiler": "clang++-19", "threads": 4}
    first = _write_older_file(tmp_path, "system_configuration.json", 8, hotspot_slowdown=30, own="value")
    second = _write_older_file(tmp_path, "system_configuration_4_threads.json", 4, calibration=measured)

    assert store.load_project_settings(str(tmp_path)).scope == store.PROJECT
    assert store.resolve(str(tmp_path), 8) == first
    assert store.resolve(str(tmp_path), 4) == {**second, "hotspot_slowdown": 30, "own": "value"}
    # another number of threads was not measured
    assert store.resolve(str(tmp_path), 2)["devices"][0]["speedup"] == 2

    files = {path: path.read_text() for path in (tmp_path / "optimizer").iterdir()}
    store.store_host_values(str(tmp_path), 2, {**store.get_default_host_values(2), "compiler": "clang++-19"})
    assert files == {path: path.read_text() for path in (tmp_path / "optimizer").iterdir()}
    assert store.resolve(str(tmp_path), 8) == first and not Path(store.user_path()).exists()


def test_the_values_are_stored_for_all_projects(tmp_path: Path) -> None:
    values = {"speedup": 3.5, "compute_init_delays[us]": {"doall": 9.0, "reduction": 8.0}, "compiler": "clang++-19"}
    store.store_host_values(str(tmp_path / "a"), 4, values)
    configuration = store.resolve(str(tmp_path / "b"), 4)
    host = configuration["devices"][0]
    assert (host["threads"], host["speedup"], host["compute_init_delays[us]"]["doall"]) == (4, 3.5, 9.0)
    assert configuration["calibration"] == {"compiler": "clang++-19", "threads": 4}
    assert "host_values" not in configuration and not (tmp_path / "b").exists()


@pytest.mark.parametrize("key", ["name", "values", "disabled GPU"])
def test_only_relevant_changes_count(tmp_path: Path, key: str) -> None:
    dot_dp = str(tmp_path)
    system = store.create_system()
    store.save_user_system(system)
    used = store.resolve(dot_dp, 4)
    assert store.is_current(dot_dp, used)
    if key == "name":
        system["devices"][0]["name"] = "Workstation"
    elif key == "values":
        system["host_values"]["4"] = {**store.get_default_host_values(4), "speedup": 3}
    else:
        system["devices"][1]["speedup"] = 5
    store.save_user_system(system)
    assert store.is_current(dot_dp, used) == (key != "values")


def test_the_formulas_are_used_unless_values_were_entered(tmp_path: Path) -> None:
    def is_used(threads: int) -> bool:
        return "parallel_loop_models" in store.resolve(dot_dp, threads)["devices"][0]

    dot_dp = str(tmp_path)
    measured = {**store.get_default_host_values(4), "compiler": "clang++-19"}
    store.store_host_values(dot_dp, 4, measured)
    used = store.resolve(dot_dp, 4)
    model = {"terms": [[1.0, [[1, 0], [0, 0], [0, 0]]]], "time_per_workload": 0.002, "max_threads": 8}
    store.store_loop_models(dot_dp, {"compiler": "clang++-19", "models": {"do_all": model}})
    assert [is_used(threads) for threads in (2, 4, 8, 9)] == [True, True, True, False]
    assert not store.is_current(dot_dp, used) and store.is_current(dot_dp, store.resolve(dot_dp, 4))

    store.store_host_values(dot_dp, 4, store.get_default_host_values(4))
    assert [is_used(threads) for threads in (2, 4)] == [True, False]


_BROKEN: List[str] = ["", "[]", "{}", '{"scope": "project"}', '{"scope": "other"}']


@pytest.mark.parametrize("content", _BROKEN)
def test_broken_files_are_named(tmp_path: Path, content: str) -> None:
    path = Path(store.project_path(str(tmp_path)))
    path.parent.mkdir()
    path.write_text(content)
    with pytest.raises(store.SystemStoreError, match="system.json"):
        store.resolve(str(tmp_path), 4)
    assert not store.is_current(str(tmp_path), store.create_system())
    path.unlink()
    Path(store.user_path()).parent.mkdir(exist_ok=True)
    Path(store.user_path()).write_text(content)
    with pytest.raises(store.SystemStoreError, match="system.json"):
        store.resolve(str(tmp_path), 4)
