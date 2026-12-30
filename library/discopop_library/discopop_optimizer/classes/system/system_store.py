# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Where the description of the computer comes from that the optimizer assumes.

- The user has one *system* per computer, for all projects (``~/.discopop_config/systems/<host name>.json``).
- A project has its *settings* (``.discopop/project/system.json``): whether it uses the system of the user or one of
  its own, and the slowdown of the hotspot detection, which depends on the program.

A system is a system configuration (see ``system_utils.py``) without the slowdown. Its host has no speedup and no
start-up delays: they depend on the number of threads and are stored for each of them in ``host_values``:
``{"4": {"speedup": 3.6, "compute_init_delays[us]": {...}, "compiler": "clang++-19"}}``. ``compiler`` is the one of
the measurement, None if the values were entered by hand. A number of threads without values was not measured yet.

``parallel_loop_models`` holds the formulas for the overhead of parallel loops
(``Microbench/parallel_loop_model.py``), which are valid for all numbers of threads up to the one of the measurement:
``{"compiler": "clang++-19", "models": {"do_all": {...}, "reduction": {...}}, "points": {"do_all": [...], ...}}``. The
points are the measured values the formulas were derived from, to show them again. Without models, the formulas were
declined. They are preferred to the values above
unless these were entered by hand.

:func:`resolve` puts these together to the configuration the optimizer reads. Imported by the GUI as well: no heavy
imports here.
"""

import copy
import glob
import json
import os
import re
import socket
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import LoopPoint, ParallelLoopModel
from discopop_library.discopop_optimizer.classes.system.devices.DeviceTypeEnum import DeviceTypeEnum
from discopop_library.discopop_optimizer.classes.system.system_utils import (
    DEFAULT_HOTSPOT_SLOWDOWN,
    DEFAULT_START_UP_DELAYS,
    get_default_system_configuration,
)

USER = "user"
PROJECT = "project"

# the configuration of the last prediction, relative to the .discopop directory
USED_CONFIGURATION = "optimizer/used_system_configuration.json"

HOST_VALUES = "host_values"
SPEEDUP = "speedup"
DELAYS = "compute_init_delays[us]"
COMPILER = "compiler"
LOOP_MODELS = "parallel_loop_models"
MODELS = "models"
POINTS = "points"

System = Dict[str, Any]


class SystemStoreError(ValueError):
    """A file can not be used."""


@dataclass
class ProjectSettings:
    scope: str = USER
    hotspot_slowdown: float = DEFAULT_HOTSPOT_SLOWDOWN
    system: Optional[System] = None  # kept while the one of the user is used


def user_path() -> str:
    """One file per computer: the home directory can be shared."""
    name = re.sub(r"[^\w.-]", "_", socket.gethostname()).lstrip(".") or "localhost"
    return os.path.join(os.path.expanduser("~"), ".discopop_config", "systems", name + ".json")


def project_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, "project", "system.json")


def get_cpu_count() -> int:
    """The CPUs this process may use. macOS does not know the affinity."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def create_system() -> System:
    """This computer without measured values, and the examples of GPUs (disabled)."""
    system = get_default_system_configuration()
    del system["hotspot_slowdown"]
    host = get_host(system)
    host["threads"] = host["processors"] = get_cpu_count()
    del host[SPEEDUP], host[DELAYS]
    system[HOST_VALUES] = {}
    return system


def get_host(system: System) -> Dict[str, Any]:
    for device in system["devices"]:
        if device["device_id"] == system["host_device"] and device["device_type"] == DeviceTypeEnum.CPU:
            result: Dict[str, Any] = device
            return result
    raise ValueError("the host device is no CPU or missing")


def load_user_system() -> Optional[System]:
    """None if there is none yet. Raises SystemStoreError."""
    return _check(_read(user_path()), user_path()) if os.path.exists(user_path()) else None


def load_project_settings(dot_dp: str) -> ProjectSettings:
    """Raises SystemStoreError."""
    path = project_path(dot_dp)
    if not os.path.exists(path):
        return _import_older_files(dot_dp)
    document = _read(path)
    try:
        settings = ProjectSettings(
            document["scope"], float(document.get("hotspot_slowdown", DEFAULT_HOTSPOT_SLOWDOWN)), document.get("system")
        )
        if settings.scope not in (USER, PROJECT) or (settings.scope == PROJECT and settings.system is None):
            raise ValueError("no system for the scope " + str(settings.scope))
    except (KeyError, TypeError, ValueError) as error:
        raise SystemStoreError(f"Not valid: {path}\n{type(error).__name__}: {error}") from error
    if settings.system is not None:
        _check(settings.system, path)
    return settings


def save_user_system(system: System) -> None:
    _write(user_path(), system)


def save_project_settings(dot_dp: str, settings: ProjectSettings) -> None:
    document: Dict[str, Any] = {"scope": settings.scope, "hotspot_slowdown": settings.hotspot_slowdown}
    if settings.system is not None:
        document["system"] = settings.system
    _write(project_path(dot_dp), document)


def load_system(dot_dp: str) -> Optional[System]:
    """The one the project uses, None if the user has none yet. Raises SystemStoreError."""
    settings = load_project_settings(dot_dp)
    return settings.system if settings.scope == PROJECT else load_user_system()


def store_host_values(dot_dp: str, threads: int, values: Dict[str, Any]) -> None:
    """Adds the values for a number of threads to the system the project uses, which is created if necessary."""

    def add(system: System) -> None:
        delays = system[HOST_VALUES].get(str(threads), {}).get(DELAYS, {})
        system[HOST_VALUES][str(threads)] = {**values, DELAYS: {**delays, **values[DELAYS]}}

    _change_used_system(dot_dp, add)


def store_loop_models(dot_dp: str, loop_models: Dict[str, Any]) -> None:
    """Replaces the formulas of the system the project uses, which is created if necessary."""
    _change_used_system(dot_dp, lambda system: system.update({LOOP_MODELS: loop_models}))


def _change_used_system(dot_dp: str, change: Callable[[System], None]) -> None:
    settings = load_project_settings(dot_dp)
    system = (settings.system if settings.scope == PROJECT else load_user_system()) or create_system()
    change(system)
    if settings.scope == PROJECT:
        settings.system = system
        save_project_settings(dot_dp, settings)
    else:
        save_user_system(system)


def get_default_host_values(threads: int) -> Dict[str, Any]:
    default = float(get_host(get_default_system_configuration())[SPEEDUP])
    # no loop is faster than its number of threads
    return {SPEEDUP: min(default, threads), DELAYS: dict(DEFAULT_START_UP_DELAYS), COMPILER: None}


def is_entered(system: System, threads: int) -> bool:
    """Whether the values for the number of threads were entered by hand."""
    values = system[HOST_VALUES].get(str(threads))
    return values is not None and values.get(COMPILER) is None


def get_loop_models(system: System, threads: int) -> Dict[str, Any]:
    """The formulas to be used for a number of threads, by the type of the suggestion."""
    if is_entered(system, threads):
        return {}
    models = system.get(LOOP_MODELS, {}).get(MODELS, {})
    return {kind: model for kind, model in models.items() if threads <= model["max_threads"]}


def resolve(dot_dp: str, threads: int) -> Dict[str, Any]:
    """The system configuration of the project for a number of threads, with default values if they were not
    measured. Raises SystemStoreError."""
    settings = load_project_settings(dot_dp)
    system = settings.system if settings.scope == PROJECT else load_user_system()
    configuration = copy.deepcopy(system) if system is not None else create_system()
    models = get_loop_models(configuration, threads)
    configuration.pop(LOOP_MODELS, None)
    stored = configuration.pop(HOST_VALUES).get(str(threads))
    values = stored or get_default_host_values(threads)
    host = get_host(configuration)
    host.update({"threads": threads, SPEEDUP: values[SPEEDUP], DELAYS: values[DELAYS]})
    if models:
        host[LOOP_MODELS] = models
    configuration["hotspot_slowdown"] = settings.hotspot_slowdown
    if values.get(COMPILER) is not None:
        configuration["calibration"] = {"compiler": values[COMPILER], "threads": threads}
    return configuration


def is_current(dot_dp: str, used: Dict[str, Any]) -> bool:
    """Whether a prediction with the configuration ``used`` would use the same values again."""
    try:
        current = resolve(dot_dp, int(get_host(used)["threads"]))
        return bool(_get_relevant(current) == _get_relevant(used))
    except (KeyError, TypeError, ValueError):
        return False


def _get_relevant(configuration: Dict[str, Any]) -> Any:
    devices = [
        {key: value for key, value in device.items() if key not in ("name", "enabled")}
        for device in configuration["devices"]
        if device.get("enabled", True)
    ]
    return devices, configuration["host_device"], configuration["hotspot_slowdown"]


def _import_older_files(dot_dp: str) -> ProjectSettings:
    """The files of older versions, one per number of threads, are a system of the project. They are only read."""
    directory = os.path.join(glob.escape(dot_dp), "optimizer")
    paths: List[str] = glob.glob(os.path.join(directory, "system_configuration.json"))
    paths += sorted(glob.glob(os.path.join(directory, "system_configuration_*_threads.json")))
    settings = ProjectSettings()
    for path in paths:
        document = _read(path)
        try:
            host = get_host(document)
            delays = host.pop(DELAYS)
            float(delays["doall"])
            values = {SPEEDUP: float(host.pop(SPEEDUP)), DELAYS: delays}
            calibration = document.pop("calibration", None)
            values[COMPILER] = None if calibration is None else str(calibration.get("compiler", ""))
            slowdown = float(document.pop("hotspot_slowdown", DEFAULT_HOTSPOT_SLOWDOWN))
            if settings.system is None:
                settings = ProjectSettings(PROJECT, slowdown, {**document, HOST_VALUES: {}})
            assert settings.system is not None
            settings.system[HOST_VALUES].setdefault(str(int(host["threads"])), values)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise SystemStoreError(f"Not valid: {path}\n{type(error).__name__}: {error}") from error
    return settings


def _check(system: Any, path: str) -> System:
    try:
        get_host(system)["threads"]
        for threads, values in system[HOST_VALUES].items():
            int(threads), float(values[SPEEDUP]), float(values[DELAYS]["doall"])
        for model in system.get(LOOP_MODELS, {}).get(MODELS, {}).values():
            ParallelLoopModel.from_json(model)
        for points in system.get(LOOP_MODELS, {}).get(POINTS, {}).values():
            for point in points:
                LoopPoint.from_json(point)
        ids = [device["device_id"] for device in system["devices"]]
        if len(set(ids)) != len(ids):
            raise ValueError("several devices have the same ID")
        result: System = system
        return result
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise SystemStoreError(f"Not valid: {path}\n{type(error).__name__}: {error}") from error


def _read(path: str) -> Any:
    try:
        with open(path, "r") as f:
            return json.load(f)
    except (OSError, ValueError) as error:
        raise SystemStoreError(f"Could not read {path}\n{error}") from error


def _write(path: str, document: Dict[str, Any]) -> None:
    """Replaces the file at once: other projects may read the one of the user."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.{os.getpid()}.tmp"
    with open(temporary, "w") as f:
        json.dump(document, f, indent=4)
    os.replace(temporary, path)


def write_used_configuration(path: str, configuration: Dict[str, Any]) -> None:
    _write(path, configuration)
