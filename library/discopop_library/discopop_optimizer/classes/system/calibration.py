# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Creates the system configuration with values measured on this machine, or updates the ones of an existing file.

The measurements are taken by the package discopop-microbenchmark. The start-up delays decide which small loops are
worth being parallelized, and they depend on the machine, the number of threads and the OpenMP runtime. The formulas,
which also describe how the overhead depends on the size of a loop and on the threads, are measured once per machine."""

import json
import os
import statistics
import subprocess
import sys
import tempfile
import warnings
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import LoopPoint
from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.classes.system.devices.DeviceTypeEnum import DeviceTypeEnum
from discopop_library.discopop_optimizer.classes.system import system_store
from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration

_MIN_CPUS = 5  # Extra-P needs this many numbers of threads
_TESTS = {"do_all": "DOALL", "reduction": "FOR"}  # of the microbenchmarks


# gets the messages line by line
Log = Callable[[str], object]
_print: Log = partial(print, flush=True)


class CalibrationFailure(Exception):
    pass


def prepare_system_configuration(arguments: OptimizerArguments) -> None:
    """Creates the configuration file if there is none, with measured values unless arguments.calibrate is False. If
    they can not be measured, the defaults are used. An existing file is only changed if arguments.calibrate is True."""
    path = arguments.system_configuration_path
    if path == system_store.USED_CONFIGURATION:
        _prepare_stored_system(path, arguments.calibrate)
        return
    if os.path.exists(path):
        if arguments.calibrate:
            _update_configuration(path)
        return
    threads = _get_default_threads(_get_cpu_count())
    values: Dict[str, Any] = dict()
    if arguments.calibrate is not False:
        try:
            values = measure(threads)
        except CalibrationFailure as failure:
            if arguments.calibrate:
                raise
            warnings.warn(
                f"The default start-up delays are used, as this machine could not be measured: {failure}\n"
                "Use --calibrate to repeat the measurement."
            )
    generate_default_system_configuration(path)
    configuration = _load(path)
    host = _get_host_cpu(configuration, path)
    host["threads"] = threads
    host["processors"] = _get_cpu_count()
    # no loop is faster than its number of threads
    host["speedup"] = min(host["speedup"], threads)
    _apply(configuration, host, values)
    _save(configuration, path)


def _prepare_stored_system(path: str, calibrate: Optional[bool]) -> None:
    """Writes the configuration of the system set up for the user or the project (``system_store.py``), whose host is
    measured first if there are no values for the number of threads. The defaults are used if that fails, but not
    stored: the next prediction tries it again."""
    dot_dp = os.curdir
    system = system_store.load_system(dot_dp)
    default = _get_cpu_count() if system is None else int(system_store.get_host(system)["threads"])
    threads = _get_default_threads(default)
    is_known = system is not None and str(threads) in system[system_store.HOST_VALUES]
    needs_models = calibrate is not False and needs_loop_models(dot_dp, threads)
    if calibrate or (calibrate is None and not is_known):
        try:
            system_store.store_host_values(dot_dp, threads, get_host_values(measure(threads)))
        except CalibrationFailure as failure:
            if calibrate:
                raise
            warnings.warn(f"The default start-up delays are used, as this machine could not be measured: {failure}")
    if needs_models or (calibrate and _get_cpu_count() >= _MIN_CPUS):
        try:
            system_store.store_loop_models(dot_dp, measure_loop_models())
        except CalibrationFailure as failure:
            warnings.warn(f"The measured speedup and delays are used, as there are no formulas: {failure}")
    scope = system_store.load_project_settings(dot_dp).scope
    print(f"System: settings of the {scope} for {threads} thread(s)")
    system_store.write_used_configuration(path, system_store.resolve(dot_dp, threads))


def needs_loop_models(dot_dp: str, threads: int) -> bool:
    """Whether the system the project uses lacks the formulas. The GUI stores an empty set if they were declined. Raises
    SystemStoreError."""
    system = system_store.load_system(dot_dp)
    if system is not None and (system_store.LOOP_MODELS in system or system_store.is_entered(system, threads)):
        return False
    return _get_cpu_count() >= _MIN_CPUS


def can_measure_loop_models() -> bool:
    try:
        import discopop_microbenchmark as microbench
    except ImportError:
        return False
    return hasattr(microbench, "measure_scaling")


def get_host_values(measured: Dict[str, Any]) -> Dict[str, Any]:
    """The result of :func:`measure` as it is stored in a system."""
    return {
        system_store.SPEEDUP: measured["speedup"],
        system_store.DELAYS: dict(measured["delays"]),
        system_store.COMPILER: measured["compiler"],
    }


def _update_configuration(path: str) -> None:
    """Replaces the measured values of the host for its number of threads and keeps everything else."""
    configuration = _load(path)
    host = _get_host_cpu(configuration, path)
    old = json.dumps(_get_values(host))
    values = measure(int(host["threads"]))
    host["processors"] = _get_cpu_count()
    _apply(configuration, host, values)
    _save(configuration, path)
    print("Updated " + path + "\n  old: " + old + "\n  new: " + json.dumps(_get_values(host)))


def measure(threads: int, log: Log = _print) -> Dict[str, Any]:
    """The values for the given number of threads. Raises CalibrationFailure."""
    try:
        import discopop_microbenchmark as microbench  # type: ignore
    except ImportError as error:
        raise CalibrationFailure("the package discopop-microbenchmark is not installed") from error
    log(f"Measuring the start-up delays of parallel loops with {threads} thread(s)...")
    try:
        result = microbench.calibrate(threads=threads)
    except microbench.CalibrationError as error:
        raise CalibrationFailure(str(error)) from error
    log(
        f"  do-all: {result.doall_delay_us:.1f} us, reduction: {result.reduction_delay_us:.1f} us, "
        f"speedup: {result.speedup:.2f} ({result.compiler})"
    )
    delays = {"doall": round(result.doall_delay_us, 1), "reduction": round(result.reduction_delay_us, 1)}
    if min(delays.values()) <= 0 or not 0 < result.speedup < 2 * threads:
        raise CalibrationFailure("the measured values are not plausible")
    if result.speedup < 0.5 * min(threads, _get_cpu_count()):
        warnings.warn(
            "The measured speedup is low. If other programs are running, repeat the measurement without them, using "
            "--calibrate."
        )
    return {"delays": delays, "speedup": round(result.speedup, 2), "compiler": result.compiler}


def measure_loop_models(log: Log = _print, details: Log = lambda _line: None) -> Dict[str, Any]:
    """The formulas for the overhead of parallel loops with up to as many threads as there are CPUs, as they are stored
    in a system. ``details`` gets what is only needed to find the cause of a problem: the measured values and the output
    of Extra-P. Raises CalibrationFailure."""
    try:
        import discopop_microbenchmark as microbench
    except ImportError as error:
        raise CalibrationFailure("the package discopop-microbenchmark is not installed") from error
    if not hasattr(microbench, "measure_scaling"):
        raise CalibrationFailure("the package discopop-microbenchmark is older than 1.1.0")
    threads = _get_cpu_count()
    log(f"Measuring how parallel loops scale with up to {threads} threads, once for this computer...")
    try:
        measurements = microbench.measure_scaling(threads)
    except microbench.CalibrationError as error:
        raise CalibrationFailure(str(error)) from error
    for name, metrics in measurements.get("measurements", {}).items():
        details(f"Measured {name} loops ({measurements['compiler']}), sequential time / overhead in us:")
        for line in _describe_points(_get_points(metrics)):
            details("  " + line)
    with tempfile.TemporaryDirectory(prefix="discopop_scaling_") as directory:
        path = os.path.join(directory, "scaling.json")
        with open(path, "w") as f:
            json.dump(measurements, f)
        # a process of its own: the GUI measures too, and Extra-P brings its own progress bars and matplotlib backend
        command = [sys.executable, "-P", "-m", "discopop_library.discopop_optimizer.Microbench.model_loader", path]
        environment = {**os.environ, "PYTHONPATH": os.pathsep.join(entry for entry in sys.path if entry)}
        result = subprocess.run(command, capture_output=True, text=True, env=environment)
    details(f"Extra-P ended with exit code {result.returncode}")
    for line in result.stderr.splitlines():
        details("  " + line)
    if result.returncode != 0:
        raise CalibrationFailure("Extra-P found no formulas: " + result.stderr.strip()[-500:])
    models = json.loads(result.stdout.splitlines()[-1])
    points = {
        kind: [point.to_json() for point in _get_points(measurements["measurements"][name])]
        for kind, name in _TESTS.items()
    }
    return {
        system_store.COMPILER: measurements["compiler"],
        system_store.MODELS: models,
        system_store.POINTS: points,
    }


def _describe_points(points: List[LoopPoint]) -> List[str]:
    """One line for each number of threads and workload."""
    rows: Dict[Tuple[int, int], List[str]] = {}
    for point in sorted(points, key=lambda p: (p.threads, p.workload, p.iterations)):
        rows.setdefault((point.threads, point.workload), []).append(
            f"{point.iterations}: {point.sequential:.4g} / {point.overhead:.4g}"
        )
    return [
        f"{threads} threads, workload {workload}, iterations " + ", ".join(row)
        for (threads, workload), row in rows.items()
    ]


def _get_points(metrics: Dict[str, Any]) -> List[LoopPoint]:
    """With the medians of the repeated measurements."""

    def get(metric: str) -> Dict[Tuple[int, int, int], float]:
        return {
            (int(threads), int(workload), int(iterations)): statistics.median(entry["values"])
            for entry in metrics[metric]
            for threads, workload, iterations in [entry["point"]]
        }

    sequential, overhead = get("Reference time in us"), get("Overhead time in us")
    return [LoopPoint(*point, sequential[point], time) for point, time in overhead.items()]


def _apply(configuration: Dict[str, Any], host: Dict[str, Any], values: Dict[str, Any]) -> None:
    if not values:
        return
    host["compute_init_delays[us]"].update(values["delays"])
    host["speedup"] = values["speedup"]
    # not used by the optimizer, tells measured values from the defaults
    configuration["calibration"] = {"compiler": values["compiler"], "threads": host["threads"]}


def _get_values(host: Dict[str, Any]) -> Dict[str, Any]:
    return {key: host.get(key) for key in ("compute_init_delays[us]", "speedup", "processors")}


def _get_host_cpu(configuration: Dict[str, Any], path: str) -> Dict[str, Any]:
    for device in configuration["devices"]:
        if device["device_id"] == configuration["host_device"] and device["device_type"] == DeviceTypeEnum.CPU:
            return cast(Dict[str, Any], device)
    raise ValueError("The host device is no CPU or missing in: " + path)


def _get_default_threads(default: int) -> int:
    """OMP_NUM_THREADS (the first value of a list for nested regions) or ``default``."""
    value = os.environ.get("OMP_NUM_THREADS", "").split(",")[0].strip()
    return int(value) if value.isdecimal() and int(value) > 0 else default


def _get_cpu_count() -> int:
    return system_store.get_cpu_count()


def _load(path: str) -> Dict[str, Any]:
    with open(path, "r") as f:
        return cast(Dict[str, Any], json.load(f))


def _save(configuration: Dict[str, Any], path: str) -> None:
    content = json.dumps(configuration, indent=4)
    with open(path, "w") as f:
        f.write(content)
