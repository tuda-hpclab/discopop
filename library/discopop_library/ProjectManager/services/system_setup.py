# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""What the window "Set Up System" edits: the devices of the computer the prediction assumes, stored for the user or
for the project (``discopop_optimizer/classes/system/system_store.py``). No GUI toolkit is imported.
"""

import copy
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from discopop_library.ProjectManager.services.computer_measurement import Decision
from discopop_library.discopop_optimizer.classes.system import system_store as store
from discopop_library.discopop_optimizer.classes.system.devices.DeviceTypeEnum import DeviceTypeEnum
from discopop_library.discopop_optimizer.classes.system.system_store import PROJECT, USER, SystemStoreError
from discopop_library.discopop_optimizer.classes.system.system_utils import get_default_system_configuration

__all__ = ["PROJECT", "USER", "SystemDraft", "SystemSetup", "SystemStoreError"]


@dataclass(frozen=True)
class Field:
    """A number greater than 0 of a device; ``path``: its keys in the description of the device."""

    label: str
    hint: str
    path: Tuple[str, ...]


SPEEDUP = Field(
    "Speedup",
    "How much faster a compute-bound loop runs in parallel; at most the number of threads.",
    (store.SPEEDUP,),
)
HOST_FIELDS = (
    SPEEDUP,
    Field("Do-all start-up delay", "µs to start and end a parallel loop.", (store.DELAYS, "doall")),
    Field(
        "Reduction start-up delay",
        "µs to start and end a parallel loop with a reduction.",
        (store.DELAYS, "reduction"),
    ),
)
GPU_FIELDS = (
    Field("Speedup", "How much faster a loop runs than sequentially on the host.", (store.SPEEDUP,)),
    Field(
        "Start-up delay",
        "µs to start and end a loop on the device.",
        (store.DELAYS, "target_teams_distribute_parallel_for"),
    ),
)
TO_DEVICE = Field("Host to device", "MB/s", ("transfer_speeds", "H2D_MB/s"))
FROM_DEVICE = Field("Device to host", "MB/s", ("transfer_speeds", "D2H_MB/s"))
CONNECTION_FIELDS = (
    TO_DEVICE,
    FROM_DEVICE,
    Field("Transfer delay", "µs to start a transfer, on average.", ("transfer_init_delays[us]", "average")),
)


class SystemDraft:
    """A system with changes that are not saved yet. The values of the host are those for ``threads``."""

    def __init__(self, system: Optional[store.System], threads: int) -> None:
        self.system = copy.deepcopy(system) if system is not None else store.create_system()
        self.original = copy.deepcopy(self.system)
        self.threads = threads

    @property
    def is_modified(self) -> bool:
        return self.system != self.original

    @property
    def host_id(self) -> int:
        return int(self.system["host_device"])

    @property
    def device_ids(self) -> List[int]:
        """The host first."""
        ids = [int(device["device_id"]) for device in self.system["devices"]]
        return sorted(ids, key=lambda i: i != self.host_id)

    @property
    def host_values(self) -> Optional[Dict[str, Any]]:
        """None: they were not measured yet, which the next prediction does."""
        values: Optional[Dict[str, Any]] = self.system[store.HOST_VALUES].get(str(self.threads))
        return values

    def get_device(self, device_id: int) -> Dict[str, Any]:
        device: Dict[str, Any] = next(d for d in self.system["devices"] if d["device_id"] == device_id)
        return device

    def get_name(self, device_id: int) -> str:
        device = self.get_device(device_id)
        default = (
            "Host CPU" if device_id == self.host_id else f"{DeviceTypeEnum(device['device_type']).name} {device_id}"
        )
        return str(device.get("name") or default)

    def is_enabled(self, device_id: int) -> bool:
        return bool(self.get_device(device_id).get("enabled", True))

    def get_fields(self, device_id: int) -> Tuple[Field, ...]:
        return HOST_FIELDS if device_id == self.host_id else GPU_FIELDS + CONNECTION_FIELDS

    def get(self, device_id: int, field: Field) -> Optional[float]:
        if device_id == self.host_id:
            values: Any = self.host_values or store.get_default_host_values(self.threads)
            if field.path == (store.DELAYS, "reduction") and "reduction" not in values[store.DELAYS]:
                return float(values[store.DELAYS]["doall"])  # as the optimizer does
        else:
            values = self.get_device(device_id)
        for key in field.path:
            if not isinstance(values, dict) or key not in values:
                return None
            values = values[key]
        return float(values)

    def set(self, device_id: int, field: Field, value: float) -> None:
        """NaN for a text which is no number: it can not be saved."""
        if value == self.get(device_id, field):
            return
        if device_id == self.host_id:
            # all shown values are stored, and none counts as measured any more
            shown = {f: self.get(device_id, f) for f in HOST_FIELDS}
            target = copy.deepcopy(self.host_values) or store.get_default_host_values(self.threads)
            target[store.COMPILER] = None
            for other, number in shown.items():
                _set(target, other, number)
            self.system[store.HOST_VALUES][str(self.threads)] = target
        else:
            target = self.get_device(device_id)
        _set(target, field, value)

    def apply(self, decision: Decision) -> None:
        """What the user decided about a measurement."""
        if decision.values is not None:
            self.system[store.HOST_VALUES][str(self.threads)] = decision.values
        if decision.loop_models is not None:
            self.system[store.LOOP_MODELS] = decision.loop_models

    @property
    def loop_models(self) -> Optional[Dict[str, Any]]:
        """The accepted formulas, as in ``parallel_loop_models``. Values entered by hand can take precedence."""
        loop_models: Dict[str, Any] = self.system.get(store.LOOP_MODELS, {})
        return loop_models if loop_models.get(store.MODELS) else None

    @property
    def has_loop_models(self) -> bool:
        """Whether the prediction uses the formulas instead of the values of the host."""
        return bool(store.get_loop_models(self.system, self.threads))

    def set_name(self, device_id: int, name: str) -> None:
        device = self.get_device(device_id)
        device.pop("name", None)
        if name.strip() and name.strip() != self.get_name(device_id):
            device["name"] = name.strip()

    def set_enabled(self, device_id: int, enabled: bool) -> None:
        if device_id != self.host_id and enabled != self.is_enabled(device_id):
            self.get_device(device_id)["enabled"] = enabled

    def add_gpu(self, template: Optional[int] = None) -> int:
        """A copy of the device ``template``, by default of the first example. Returns its ID."""
        if template is None:
            devices = get_default_system_configuration()["devices"]
            device = next(d for d in devices if d["device_type"] == DeviceTypeEnum.GPU)
        else:
            device = copy.deepcopy(self.get_device(template))
            if "name" in device:
                device["name"] += " (copy)"
        # the ID is the device number of OpenMP: those of the others do not change
        device["device_id"] = min(set(range(len(self.device_ids) + 1)) - set(self.device_ids))
        device["enabled"] = True
        self.system["devices"].append(device)
        return int(device["device_id"])

    def remove(self, device_id: int) -> None:
        if device_id != self.host_id:
            self.system["devices"].remove(self.get_device(device_id))

    def get_errors(self) -> List[str]:
        """Why the system can not be saved."""
        errors = []
        for device_id in self.device_ids:
            values = {field: self.get(device_id, field) for field in self.get_fields(device_id)}
            # a device of an older file may have no connection at all
            has_connection = any(values.get(field) is not None for field in CONNECTION_FIELDS)
            for field, value in values.items():
                if value is None and field in CONNECTION_FIELDS and not has_connection:
                    continue
                if value is None or not (math.isfinite(value) and value > 0):
                    errors.append(f"{self.get_name(device_id)}: {field.label} has to be a number greater than 0.")
        host = self.host_values
        # only an entered value: a measured speedup can be slightly above the number of threads
        if host is not None and host.get(store.COMPILER) is None and host[store.SPEEDUP] > self.threads:
            errors.append(f"The speedup can not be higher than the number of threads ({self.threads}).")
        return errors


class SystemSetup:
    """The settings of a project: which system it uses, the systems of both scopes and the hotspot slowdown."""

    def __init__(self, dot_dp: str, threads: int) -> None:
        """Raises SystemStoreError."""
        self.dot_dp = dot_dp
        self.threads = threads
        settings = store.load_project_settings(dot_dp)
        self.stored_scope = self.scope = settings.scope
        self.stored_slowdown = self.slowdown = settings.hotspot_slowdown
        self._drafts: Dict[str, SystemDraft] = {}
        user_system = store.load_user_system()
        for scope, system in ((USER, user_system), (PROJECT, settings.system)):
            if system is not None or scope == self.scope:
                self._drafts[scope] = SystemDraft(system, threads)

    @property
    def draft(self) -> SystemDraft:
        return self._drafts[self.scope]

    def get_path(self) -> str:
        return store.user_path() if self.scope == USER else store.project_path(self.dot_dp)

    def select_scope(self, scope: str) -> None:
        """Use the system of the user or of the project; the first time, it starts as a copy of the other one."""
        if scope not in self._drafts:
            self._drafts[scope] = SystemDraft(self.draft.system, self.threads)
        self.scope = scope

    @property
    def is_modified(self) -> bool:
        return (
            self.scope != self.stored_scope
            or self.slowdown != self.stored_slowdown
            or any(draft.is_modified for draft in self._drafts.values())
        )

    def get_errors(self) -> List[str]:
        errors = self.draft.get_errors()
        if not (math.isfinite(self.slowdown) and self.slowdown > 0):
            errors.append("The hotspot slowdown has to be a number greater than 0.")
        return errors

    def save(self) -> "SystemSetup":
        """Stores the system of the selected scope and returns the new state. Raises SystemStoreError or OSError."""
        errors = self.get_errors()
        if errors:
            raise SystemStoreError("\n".join(errors))
        settings = store.load_project_settings(self.dot_dp)
        stored = settings.system if self.scope == PROJECT else store.load_user_system()
        is_new = stored is None and (self.draft.is_modified or self.scope != self.stored_scope)
        system = self.draft.system if stored is None else _merge(self.draft, stored)
        if self.scope == USER and (is_new or (stored is not None and system != stored)):
            store.save_user_system(system)
        changed = store.ProjectSettings(
            self.scope, self.slowdown, system if self.scope == PROJECT else copy.deepcopy(settings.system)
        )
        if changed != settings:
            store.save_project_settings(self.dot_dp, changed)
        return SystemSetup(self.dot_dp, self.threads)


def _set(target: Dict[str, Any], field: Field, value: Optional[float]) -> None:
    for key in field.path[:-1]:
        target = target.setdefault(key, {})
    target[field.path[-1]] = value


def _merge(draft: SystemDraft, stored: store.System) -> store.System:
    """The changes of the draft in ``stored``: a prediction, or the window of another project, may have changed the
    file since it was read."""
    result = copy.deepcopy(stored)
    for key, value in draft.system.items():
        if key != store.HOST_VALUES and value != draft.original.get(key):
            result[key] = copy.deepcopy(value)
    for threads, values in draft.system[store.HOST_VALUES].items():
        if values != draft.original[store.HOST_VALUES].get(threads):
            result[store.HOST_VALUES][threads] = copy.deepcopy(values)
    return result
