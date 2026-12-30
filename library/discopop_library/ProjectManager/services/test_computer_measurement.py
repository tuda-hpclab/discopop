# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from pathlib import Path
from typing import Any, Optional, Tuple

import pytest

from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import LoopPoint, ParallelLoopModel
from discopop_library.discopop_optimizer.classes.system import calibration, system_store as store
from discopop_library.ProjectManager.services import computer_measurement as service
from discopop_library.ProjectManager.services.computer_measurement import ComputerMeasurement

_MODEL = ParallelLoopModel(((5.0, ((0.0, 0.0),) * 3), (0.5, ((1.0, 0.0), (0.0, 0.0), (0.0, 0.0)))), 0.002, 8)


def make_measurement(threads: int = 4, noise: float = 1.0) -> ComputerMeasurement:
    """An overhead of 5 us and 0.5 us per thread, measured with a factor of ``noise``."""
    points = [
        LoopPoint(used, workload, iterations, 0.002 * workload * iterations, noise * (5 + 0.5 * used))
        for used in (2, 4, 8)
        for workload in (2, 128, 2048)
        for iterations in (8, 128, 8192)
    ]
    values = {"speedup": 3.6, "compute_init_delays[us]": {"doall": 9.0, "reduction": 8.0}, "compiler": "clang++-19"}
    models = {kind: _MODEL.to_json() for kind in ("do_all", "reduction")}
    return ComputerMeasurement(
        threads,
        values,
        {"compiler": "clang++-19", "models": models, "points": {k: [p.to_json() for p in points] for k in models}},
    )


def _get_state(dot_dp: str) -> Tuple[Optional[float], bool]:
    """The stored speedup for 4 threads, and whether the formulas are used."""
    system = store.load_system(dot_dp)
    if system is None:
        return None, False
    return system["host_values"].get("4", {}).get("speedup"), bool(store.get_loop_models(system, 4))


@pytest.fixture(autouse=True)
def eight_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibration, "_get_cpu_count", lambda: 8)
    monkeypatch.setattr(calibration, "can_measure_loop_models", lambda: True)


def test_the_decisions(tmp_path: Path) -> None:
    dot_dp, measurement = str(tmp_path), make_measurement()
    assert service.is_needed(dot_dp, 4)
    service.decline(measurement).store(dot_dp, 4)
    assert _get_state(dot_dp) == (3.6, False) and not service.is_needed(dot_dp, 4)
    service.accept(measurement).store(dot_dp, 4)
    assert _get_state(dot_dp) == (3.6, True)
    service.keep().store(dot_dp, 4)
    assert _get_state(dot_dp) == (3.6, True)


def test_accepting_replaces_values_entered_by_hand(tmp_path: Path) -> None:
    dot_dp = str(tmp_path)
    store.store_host_values(dot_dp, 4, {**store.get_default_host_values(4), "speedup": 2.0})
    assert not service.is_needed(dot_dp, 4) and _get_state(dot_dp) == (2.0, False)
    service.accept(make_measurement()).store(dot_dp, 4)
    assert _get_state(dot_dp) == (3.6, True)


@pytest.mark.parametrize("reason", ["few CPUs", "older package", "damaged file"])
def test_the_formulas_can_not_be_measured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    if reason == "few CPUs":
        monkeypatch.setattr(calibration, "_get_cpu_count", lambda: 4)
    elif reason == "older package":
        monkeypatch.setattr(calibration, "can_measure_loop_models", lambda: False)
    else:
        Path(store.user_path()).parent.mkdir(parents=True, exist_ok=True)
        Path(store.user_path()).write_text("{")
    assert not service.is_needed(str(tmp_path), 4)


def test_the_simple_values_remain_without_formulas(monkeypatch: pytest.MonkeyPatch) -> None:
    measured = {"speedup": 3.0, "delays": {"doall": 9.0, "reduction": 8.0}, "compiler": "g++"}

    def fail(_log: Any, _details: Any) -> Any:
        raise calibration.CalibrationFailure("too few CPUs")

    monkeypatch.setattr(calibration, "measure", lambda _threads, _log: measured)
    monkeypatch.setattr(calibration, "measure_loop_models", fail)
    result = service.measure(4, print)
    assert result.values["speedup"] == 3.0 and result.loop_models is None and result.problem == "too few CPUs"


def test_the_deviation() -> None:
    def deviation(noise: float) -> float:
        loop_models = make_measurement(noise=noise).loop_models
        assert loop_models is not None and service.read_models(loop_models)["do_all"] == _MODEL
        return service.get_deviation(_MODEL, service.read_points(loop_models)["do_all"])

    assert deviation(1.0) == 0 < deviation(1.2) < deviation(3.0)
