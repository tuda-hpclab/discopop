# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The description of the computer which the optimizer reads (``optimizer/system_configuration*.json``).

Only the values of the host CPU can be edited. Everything else (unknown keys, disabled devices, ...) is kept when
saving. No GUI toolkit is imported.
"""

import json
import math
from dataclasses import dataclass, fields
from typing import Any, Dict, List, Optional, Tuple, cast

from discopop_library.discopop_optimizer.classes.system.devices.DeviceTypeEnum import DeviceTypeEnum
from discopop_library.discopop_optimizer.classes.system.system_utils import DEFAULT_HOTSPOT_SLOWDOWN
from discopop_library.ProjectManager.services.apply_transaction import write_json_atomically

_DELAYS = "compute_init_delays[us]"

# the fields of HostValues the calibration measures
MEASURED = ("speedup", "doall_delay", "reduction_delay")

LABELS = {
    "speedup": "Speedup",
    "doall_delay": "Do-all start-up delay",
    "reduction_delay": "Reduction start-up delay",
    "hotspot_slowdown": "Hotspot slowdown",
}


class SystemSetupError(ValueError):
    pass


@dataclass(frozen=True)
class Device:
    device_id: int
    kind: str  # "CPU" or "GPU"
    enabled: bool


@dataclass(frozen=True)
class HostValues:
    speedup: float
    doall_delay: float  # us
    reduction_delay: float  # us
    hotspot_slowdown: float


@dataclass(frozen=True)
class SystemSetup:
    path: str
    devices: Tuple[Device, ...]
    host_id: int
    threads: int
    values: HostValues
    # the compiler of the measurement, None if the values are defaults or were edited
    measured_with: Optional[str]


def load(path: str) -> SystemSetup:
    """Raises SystemSetupError."""
    document = _read(path)
    try:
        host = _host(document)
        delays = host[_DELAYS]
        calibration = document.get("calibration")
        return SystemSetup(
            path,
            tuple(
                Device(int(d["device_id"]), DeviceTypeEnum(d["device_type"]).name, bool(d.get("enabled", True)))
                for d in document["devices"]
            ),
            int(host["device_id"]),
            int(host["threads"]),
            HostValues(
                float(host["speedup"]),
                float(delays["doall"]),
                # as the optimizer does
                float(delays.get("reduction", delays["doall"])),
                float(document.get("hotspot_slowdown", DEFAULT_HOTSPOT_SLOWDOWN)),
            ),
            None if calibration is None else str(calibration.get("compiler", "")),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise SystemSetupError(f"Not a valid system configuration: {path}\n{type(error).__name__}: {error}") from error


def validate(setup: SystemSetup, values: HostValues) -> List[str]:
    """Why ``values`` can not be saved, empty if they can."""
    errors = [
        f"{LABELS[field.name]} has to be a number greater than 0."
        for field in fields(values)
        if not (math.isfinite(getattr(values, field.name)) and getattr(values, field.name) > 0)
    ]
    # only for an edited value: a measured speedup can be slightly above the number of threads
    if values.speedup != setup.values.speedup and math.isfinite(values.speedup) and values.speedup > setup.threads:
        errors.append(f"{LABELS['speedup']} can not be higher than the number of threads ({setup.threads}).")
    return errors


def save(setup: SystemSetup, values: HostValues) -> SystemSetup:
    """Writes the values which differ from the ones of ``setup`` into the file, and returns its new content. Raises
    SystemSetupError or OSError."""
    errors = validate(setup, values)
    if errors:
        raise SystemSetupError("\n".join(errors))
    changed = {f.name for f in fields(values) if getattr(values, f.name) != getattr(setup.values, f.name)}
    # read again: the file may have changed since it was loaded
    load(setup.path)
    document = _read(setup.path)
    host = _host(document)
    if "speedup" in changed:
        host["speedup"] = values.speedup
    if "doall_delay" in changed:
        host[_DELAYS]["doall"] = values.doall_delay
    # without a value of its own, the reduction would follow the do-all
    if "reduction_delay" in changed or ("doall_delay" in changed and "reduction" not in host[_DELAYS]):
        host[_DELAYS]["reduction"] = values.reduction_delay
    if "hotspot_slowdown" in changed:
        document["hotspot_slowdown"] = values.hotspot_slowdown
    if changed.intersection(MEASURED):
        document.pop("calibration", None)  # no longer measured
    if changed:
        write_json_atomically(setup.path, document, indent=4)
    return load(setup.path)


def _read(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r") as f:
            return cast(Dict[str, Any], json.load(f))
    except (OSError, ValueError) as error:
        raise SystemSetupError(f"Could not read {path}\n{error}") from error


def _host(document: Dict[str, Any]) -> Dict[str, Any]:
    for device in document["devices"]:
        if device["device_id"] == document["host_device"] and device["device_type"] == DeviceTypeEnum.CPU:
            return cast(Dict[str, Any], device)
    raise ValueError("the host device is no CPU or missing")
