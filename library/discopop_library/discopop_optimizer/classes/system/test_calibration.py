# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The system configuration is created with measured values, and an existing one is only changed on request."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

import pytest

from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import ParallelLoopModel
from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.classes.system import calibration, system_store
from discopop_library.discopop_optimizer.classes.system.System import System
from discopop_library.discopop_optimizer.classes.system.calibration import (
    CalibrationFailure,
    prepare_system_configuration,
)
from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration

DEFAULT_DELAYS = {"doall": 20, "reduction": 40}


class _CalibrationError(Exception):
    pass


class _Microbench:
    """Stands for the package discopop-microbenchmark."""

    CalibrationError = _CalibrationError

    def __init__(self) -> None:
        self.calls: List[int] = []
        self.values: Dict[str, Any] = {"doall_delay_us": 16.04, "reduction_delay_us": 33.31, "speedup": 6.812}
        self.error = ""

    def calibrate(self, threads: int) -> Any:
        self.calls.append(threads)
        if self.error:
            raise _CalibrationError(self.error)
        return SimpleNamespace(threads=threads, compiler="clang++-19", **self.values)


class _ScalingMicrobench(_Microbench):
    """Version 1.1.0, which can also measure how parallel loops scale."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path
        self.scaling_calls: List[int] = []
        self.scaling_error = ""

    def measure_scaling(self, max_threads: int) -> Dict[str, Any]:
        self.scaling_calls.append(max_threads)
        if self.scaling_error:
            raise _CalibrationError(self.scaling_error)
        return {**json.loads(Path(self.path).read_text()), "compiler": "clang++-19"}


@pytest.fixture
def microbench(monkeypatch: pytest.MonkeyPatch) -> _Microbench:
    result = _Microbench()
    monkeypatch.setitem(sys.modules, "discopop_microbenchmark", result)  # type: ignore[arg-type]
    monkeypatch.setattr(calibration, "_get_cpu_count", lambda: 8)
    monkeypatch.setattr(system_store, "get_cpu_count", lambda: 8)
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    return result


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "system_configuration.json"


@pytest.fixture
def prepare(path: Path, make_arguments: Callable[..., OptimizerArguments]) -> Callable[..., Dict[str, Any]]:
    """prepare(calibrate) returns the content of the configuration file afterwards."""

    def run(calibrate: Any = None) -> Dict[str, Any]:
        arguments = make_arguments(system_configuration_path=str(path), calibrate=calibrate)
        prepare_system_configuration(arguments)
        System(arguments)  # the file can be loaded
        result: Dict[str, Any] = json.loads(path.read_text())
        return result

    return run


Prepare = Callable[..., Dict[str, Any]]


def _get_values(configuration: Dict[str, Any]) -> List[Any]:
    host = configuration["devices"][0]
    return [host["compute_init_delays[us]"], host["speedup"], host["threads"], host["processors"]]


@pytest.mark.parametrize("variable, threads", [(None, 8), ("4", 4), ("6,2", 6), ("invalid", 8)])
def test_a_new_configuration_holds_the_measured_values(
    microbench: _Microbench, prepare: Prepare, monkeypatch: pytest.MonkeyPatch, variable: Any, threads: int
) -> None:
    if variable is not None:
        monkeypatch.setenv("OMP_NUM_THREADS", variable)

    configuration = prepare()

    assert microbench.calls == [threads]
    assert _get_values(configuration) == [{"doall": 16.0, "reduction": 33.3}, 6.81, threads, 8]
    assert configuration["calibration"] == {"compiler": "clang++-19", "threads": threads}


def test_without_calibration_only_the_cpu_count_is_used(microbench: _Microbench, prepare: Prepare) -> None:
    configuration = prepare(calibrate=False)

    assert microbench.calls == []
    # the default speedup of 9.5 is not possible with 8 threads
    assert _get_values(configuration) == [DEFAULT_DELAYS, 8, 8, 8]
    assert "calibration" not in configuration


@pytest.mark.parametrize("problem", ["not installed", "no clang++ found", "not plausible"])
def test_the_defaults_are_used_if_the_calibration_fails(
    microbench: _Microbench, prepare: Prepare, path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    if problem == "not installed":
        monkeypatch.setitem(sys.modules, "discopop_microbenchmark", None)
    elif problem == "not plausible":
        microbench.values["doall_delay_us"] = -1.0
    else:
        microbench.error = problem

    # requested explicitly: an error, and no file which prevents the next attempt
    with pytest.raises(CalibrationFailure, match=problem.replace("+", r"\+")):
        prepare(calibrate=True)
    assert not path.exists()

    with pytest.warns(UserWarning, match=problem.replace("+", r"\+")):
        configuration = prepare()
    assert _get_values(configuration) == [DEFAULT_DELAYS, 8, 8, 8]
    assert "calibration" not in configuration


def test_an_existing_configuration_is_not_changed(microbench: _Microbench, prepare: Prepare, path: Path) -> None:
    generate_default_system_configuration(str(path))
    before = path.read_text()

    for calibrate in (None, False):
        prepare(calibrate)

    assert path.read_text() == before and microbench.calls == []


def test_an_existing_configuration_is_updated_on_request(
    microbench: _Microbench, prepare: Prepare, path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    generate_default_system_configuration(str(path))
    configuration = json.loads(path.read_text())
    configuration["hotspot_slowdown"] = 7
    configuration["own"] = "value"
    configuration["devices"][0]["threads"] = 12
    configuration["devices"][0]["compute_init_delays[us]"]["other"] = 5
    path.write_text(json.dumps(configuration))

    updated = prepare(calibrate=True)

    assert microbench.calls == [12]
    assert _get_values(updated) == [{"doall": 16.0, "reduction": 33.3, "other": 5}, 6.81, 12, 8]
    assert (updated["hotspot_slowdown"], updated["own"]) == (7, "value")
    assert updated["devices"][1:] == configuration["devices"][1:]
    output = capsys.readouterr().out
    assert '"doall": 20' in output and '"doall": 16.0' in output


def test_a_failed_update_keeps_the_configuration(microbench: _Microbench, prepare: Prepare, path: Path) -> None:
    generate_default_system_configuration(str(path))
    before = path.read_text()
    microbench.error = "no OpenMP"

    with pytest.raises(CalibrationFailure, match="no OpenMP"):
        prepare(calibrate=True)

    assert path.read_text() == before


def test_a_low_speedup_causes_a_warning(microbench: _Microbench, prepare: Prepare) -> None:
    microbench.values["speedup"] = 3.7

    with pytest.warns(UserWarning, match="other programs are running"):
        configuration = prepare()

    assert _get_values(configuration)[1] == 3.7


@pytest.fixture
def prepare_stored(
    tmp_path: Path, make_arguments: Callable[..., OptimizerArguments], monkeypatch: pytest.MonkeyPatch
) -> Prepare:
    """As prepare, without the name of a file: the system of the user or the project is used."""
    monkeypatch.chdir(tmp_path)

    def run(calibrate: Any = None) -> Dict[str, Any]:
        path = system_store.USED_CONFIGURATION
        prepare_system_configuration(make_arguments(system_configuration_path=path, calibrate=calibrate))
        result: Dict[str, Any] = json.loads(Path(path).read_text())
        return result

    return run


def test_every_number_of_threads_is_measured_once(
    microbench: _Microbench, prepare_stored: Prepare, monkeypatch: pytest.MonkeyPatch
) -> None:
    for threads in ("4", "4", "8"):
        monkeypatch.setenv("OMP_NUM_THREADS", threads)
        assert _get_values(prepare_stored())[2] == int(threads)
    assert microbench.calls == [4, 8]
    prepare_stored(calibrate=True)
    assert microbench.calls == [4, 8, 8]


def test_a_failed_measurement_is_not_stored(microbench: _Microbench, prepare_stored: Prepare) -> None:
    microbench.error = "no OpenMP"
    with pytest.warns(UserWarning, match="no OpenMP"):
        configuration = prepare_stored()
    assert _get_values(configuration) == [DEFAULT_DELAYS, 8, 8, system_store.get_cpu_count()]
    assert not Path(system_store.user_path()).exists()
    microbench.error = ""
    assert _get_values(prepare_stored())[1] == 6.81


@pytest.fixture
def scaling_microbench(
    microbench: _Microbench, microbench_file: str, monkeypatch: pytest.MonkeyPatch
) -> _ScalingMicrobench:
    result = _ScalingMicrobench(microbench_file)
    monkeypatch.setitem(sys.modules, "discopop_microbenchmark", result)  # type: ignore[arg-type]
    return result


def test_the_formulas_are_measured_once(
    scaling_microbench: _ScalingMicrobench, prepare_stored: Prepare, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For all numbers of threads, with all CPUs."""
    monkeypatch.setenv("OMP_NUM_THREADS", "4")
    [host] = [device for device in prepare_stored()["devices"] if device["device_id"] == 0]
    model = ParallelLoopModel.from_json(host["parallel_loop_models"]["do_all"])
    # 12 us + 0.0005 us * workload * iterations
    assert float(model.get_overhead(4, 0.002 * 100, 1000)) == pytest.approx(62, rel=0.05)

    monkeypatch.setenv("OMP_NUM_THREADS", "8")
    assert "parallel_loop_models" in prepare_stored()["devices"][0]
    assert scaling_microbench.scaling_calls == [8] and scaling_microbench.calls == [4, 8]
    # more threads than were measured
    monkeypatch.setenv("OMP_NUM_THREADS", "32")
    assert "parallel_loop_models" not in prepare_stored()["devices"][0]

    prepare_stored(calibrate=True)
    assert scaling_microbench.scaling_calls == [8, 8]


@pytest.mark.parametrize("problem", ["no OpenMP", "older than 1.1.0", "Extra-P found no formulas"])
def test_the_measured_values_are_used_without_formulas(
    scaling_microbench: _ScalingMicrobench,
    prepare_stored: Prepare,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    problem: str,
) -> None:
    if problem == "older than 1.1.0":
        monkeypatch.delattr(_ScalingMicrobench, "measure_scaling")
    elif problem == "Extra-P found no formulas":
        scaling_microbench.path = str(tmp_path / "empty.json")
        Path(scaling_microbench.path).write_text("{}")
    else:
        scaling_microbench.scaling_error = problem

    with pytest.warns(UserWarning, match=problem):
        host = prepare_stored()["devices"][0]
    assert host["speedup"] == 6.81 and "parallel_loop_models" not in host


@pytest.mark.parametrize("reason", ["few CPUs", "not wanted", "entered by hand"])
def test_the_formulas_are_not_measured(
    scaling_microbench: _ScalingMicrobench, prepare_stored: Prepare, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    monkeypatch.setenv("OMP_NUM_THREADS", "4")
    if reason == "few CPUs":
        monkeypatch.setattr(calibration, "_get_cpu_count", lambda: 4)
    elif reason == "entered by hand":
        system_store.store_host_values("", 4, {**system_store.get_default_host_values(4), "speedup": 3})
    prepare_stored(calibrate=False if reason == "not wanted" else None)
    assert scaling_microbench.scaling_calls == []


def test_the_real_benchmark(path: Path, prepare: Prepare, monkeypatch: pytest.MonkeyPatch) -> None:
    """The interface of the package. Only the plausibility of the values, which depend on the machine."""
    microbench = pytest.importorskip("discopop_microbenchmark")
    try:
        microbench.find_compiler()
    except microbench.CalibrationError as error:
        pytest.skip(str(error))
    monkeypatch.setenv("OMP_NUM_THREADS", "2")

    configuration = prepare(calibrate=True)

    delays, speedup, threads, _ = _get_values(configuration)
    assert 0 < delays["doall"] < 10000 and 0 < delays["reduction"] < 10000 and 0 < speedup < 4 and threads == 2


def test_the_real_formulas(monkeypatch: pytest.MonkeyPatch) -> None:
    microbench = pytest.importorskip("discopop_microbenchmark")
    if not hasattr(microbench, "measure_scaling"):
        pytest.skip("the package is older than 1.1.0")
    try:
        microbench.find_compiler()
    except microbench.CalibrationError as error:
        pytest.skip(str(error))
    monkeypatch.setattr(calibration, "_get_cpu_count", lambda: 5)

    log: List[str] = []
    details: List[str] = []
    result = calibration.measure_loop_models(log.append, details.append)

    assert len(log) == 1 and "Extra-P ended with exit code 0" in details
    assert any(line.startswith("  5 threads, workload 2, iterations ") for line in details)
    models = result["models"]
    points = result["points"]
    assert {kind: max(point[0] for point in points[kind]) for kind in points} == dict.fromkeys(models, 5)
    assert set(models) == {"do_all", "reduction"}
    for model in map(ParallelLoopModel.from_json, models.values()):
        assert model.max_threads == 5 and model.time_per_workload > 0
        assert model.get_overhead(4, 1.0, 1000) >= 0
