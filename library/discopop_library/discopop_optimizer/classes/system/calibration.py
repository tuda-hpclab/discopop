# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Creates the system configuration with values measured on this machine, or updates the ones of an existing file.

The measurements are taken by the package discopop-openmp-microbench. The start-up delays decide which small loops are
worth being parallelized, and they depend on the machine, the number of threads and the OpenMP runtime."""

import json
import os
import warnings
from typing import Any, Dict, cast

from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.classes.system.devices.DeviceTypeEnum import DeviceTypeEnum
from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration


class CalibrationFailure(Exception):
    pass


def prepare_system_configuration(arguments: OptimizerArguments) -> None:
    """Creates the configuration file if there is none, with measured values unless arguments.calibrate is False. If
    they can not be measured, the defaults are used. An existing file is only changed if arguments.calibrate is True."""
    path = arguments.system_configuration_path
    if os.path.exists(path):
        if arguments.calibrate:
            _update_configuration(path)
        return
    threads = _get_default_threads()
    values: Dict[str, Any] = dict()
    if arguments.calibrate is not False:
        try:
            values = _measure(threads)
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


def _update_configuration(path: str) -> None:
    """Replaces the measured values of the host for its number of threads and keeps everything else."""
    configuration = _load(path)
    host = _get_host_cpu(configuration, path)
    old = json.dumps(_get_values(host))
    values = _measure(int(host["threads"]))
    host["processors"] = _get_cpu_count()
    _apply(configuration, host, values)
    _save(configuration, path)
    print("Updated " + path + "\n  old: " + old + "\n  new: " + json.dumps(_get_values(host)))


def _measure(threads: int) -> Dict[str, Any]:
    """The values for the given number of threads. Raises CalibrationFailure."""
    try:
        import discopop_openmp_microbench as microbench  # type: ignore
    except ImportError as error:
        raise CalibrationFailure("the package discopop-openmp-microbench is not installed") from error
    print(f"Measuring the start-up delays of parallel loops with {threads} thread(s)...")
    try:
        result = microbench.calibrate(threads=threads)
    except microbench.CalibrationError as error:
        raise CalibrationFailure(str(error)) from error
    print(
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


def _get_default_threads() -> int:
    """OMP_NUM_THREADS (the first value of a list for nested regions) or all CPUs."""
    value = os.environ.get("OMP_NUM_THREADS", "").split(",")[0].strip()
    return int(value) if value.isdecimal() and int(value) > 0 else _get_cpu_count()


def _get_cpu_count() -> int:
    """The CPUs this process may use. macOS does not know the affinity."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def _load(path: str) -> Dict[str, Any]:
    with open(path, "r") as f:
        return cast(Dict[str, Any], json.load(f))


def _save(configuration: Dict[str, Any], path: str) -> None:
    content = json.dumps(configuration, indent=4)
    with open(path, "w") as f:
        f.write(content)
