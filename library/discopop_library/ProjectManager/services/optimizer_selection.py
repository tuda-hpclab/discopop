# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The first steps of the autotuning: the optimizer predicts a selection of suggestions, the autotuner measures it.

``discopop_optimizer -o 1`` writes the loops it rated to ``<dot_dp>/optimizer/selection.json``. The selection is then
measured against the sequential program for one or more configurations; the results are kept next to it. They belong to
that prediction: a new one discards them. No GUI toolkit is imported.
"""

import json
import os
from dataclasses import asdict, dataclass, replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from discopop_library.discopop_optimizer.classes.system import system_store
from discopop_library.HostpotLoader.detailed_hotspot_loader import has_loop_entries, hotspots_json_path
from discopop_library.ProjectManager.plots.autotuning_chart import ProgressModel
from discopop_library.ProjectManager.plots.hotspot_data import load_json_file
from discopop_library.ProjectManager.services.apply_transaction import write_json_atomically
from discopop_library.ProjectManager.services.cost_tree import cost_tree_path
from discopop_library.ProjectManager.services.patches import discover_suggestion_ids
from discopop_library.ProjectManager.services.source_changes import changed_after

# a selection has to be faster than the sequential program by this share: the noise threshold of the autotuner
MIN_GAIN = 0.02

# single runs differ by more than that
MIN_REPETITIONS = 3

VALID = "valid"

# why a selection was not measured successfully; the statuses of plots/mode_style.autotuner_status
FAILURES = {
    "failed": "does not compile or run",
    "invalid": "wrong output",
    "not_applied": "the patches could not be applied",
}

NO_HOTSPOTS = "There is no hotspot data. Measure the configurations in the Hotspots stage first."
NO_ENTRIES = (
    "The hotspot data does not tell how often the loops are entered (measured by an older version). Measure the "
    "configurations again in the Hotspots stage."
)


@dataclass(frozen=True)
class RatedLoop:
    suggestion: str
    loop: str  # e.g. "lulesh.cc:1004 do_all"
    selected: bool
    saved_share: float  # of the time of the sequential program; negative: the parallel loop is slower
    excluded_by: Tuple[str, ...]  # the selected loops it can not be combined with

    @property
    def reason(self) -> str:
        if self.selected:
            return "selected"
        if self.excluded_by:
            return "excluded by " + ", ".join(self.excluded_by)
        return "does not pay off" if self.saved_share <= 0 else "not combinable with the selection"


@dataclass(frozen=True)
class Selection:
    loops: Tuple[RatedLoop, ...]
    # selected loops without a patch, which can neither be measured nor applied
    without_patch: Tuple[str, ...]
    suggestions: Tuple[str, ...]

    @property
    def saved_share(self) -> float:
        """Of all selected loops together."""
        return sum(loop.saved_share for loop in self.loops if loop.selected)


@dataclass(frozen=True)
class ScalingPoint:
    """The selection run with another number of threads."""

    threads: int
    status: str
    # seconds; every point has the time of the sequential program it was measured with
    sequential: float
    parallel: float

    @property
    def speedup(self) -> float:
        return self.sequential / self.parallel if self.parallel > 0 else 0.0


@dataclass(frozen=True)
class SelectionMeasurement:
    """The selection compared to the sequential program, for one configuration."""

    configuration: str
    status: str  # VALID or a key of FAILURES
    sequential: float  # seconds
    parallel: float
    threads: int = 0  # 0: not known, measured by an older version
    machine: str = ""  # the cluster, empty: this computer
    # only to evaluate the prediction: whether the selection is a good one is decided for ``threads``
    scaling: Tuple[ScalingPoint, ...] = ()

    @property
    def speedup(self) -> float:
        return self.sequential / self.parallel if self.parallel > 0 else 0.0

    @property
    def is_good(self) -> bool:
        return self.status == VALID and self.parallel <= self.sequential * (1 - MIN_GAIN)

    def describe(self) -> str:
        if self.status != VALID:
            return FAILURES.get(self.status, self.status)
        text = f"sequential {self.sequential:.3g} s → {self.parallel:.3g} s ({self.speedup:.2f}x)"
        if not self.is_good:
            text += ", not faster"
        return text


def _selection_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, "optimizer", "selection.json")


def _measurements_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, "optimizer", "selection_measurements.json")


def prediction_obstacle(dot_dp: str) -> Optional[str]:
    """Why the optimizer can not rate the loops, None if it can."""
    if not os.path.exists(hotspots_json_path(dot_dp)):
        return NO_HOTSPOTS
    try:
        return None if has_loop_entries(dot_dp) else NO_ENTRIES
    except (OSError, ValueError, KeyError, TypeError, AttributeError):  # damaged
        return NO_HOTSPOTS


def get_local_threads(threads: str) -> int:
    """The number of threads the autotuner uses on this computer for the setting ``threads`` (a number or "auto")."""
    return int(threads) if threads.isdecimal() and int(threads) > 0 else max(1, (os.cpu_count() or 2) // 2)


def discard_selection(dot_dp: str) -> None:
    if os.path.exists(_selection_path(dot_dp)):
        os.remove(_selection_path(dot_dp))
    if os.path.exists(cost_tree_path(dot_dp)):
        os.remove(cost_tree_path(dot_dp))
    discard_measurements(dot_dp)


def discard_measurements(dot_dp: str) -> None:
    if os.path.exists(_measurements_path(dot_dp)):
        os.remove(_measurements_path(dot_dp))


def read_selection(dot_dp: str) -> Optional[Selection]:
    """The last prediction, None if there is none."""
    try:
        with open(_selection_path(dot_dp), "r") as f:
            loops = tuple(
                RatedLoop(
                    str(entry["suggestion"]),
                    str(entry["loop"]),
                    bool(entry["selected"]),
                    float(entry["saved_share"]),
                    tuple(entry["excluded_by"]),
                )
                for entry in json.load(f)["loops"]
            )
    except (OSError, ValueError, KeyError, TypeError):
        return None
    available = set(discover_suggestion_ids(dot_dp))
    selected = [loop for loop in loops if loop.selected]
    return Selection(
        loops,
        tuple(loop.loop for loop in selected if loop.suggestion not in available),
        tuple(loop.suggestion for loop in selected if loop.suggestion in available),
    )


def _used_system_configuration(dot_dp: str) -> Optional[str]:
    """None for predictions of older versions, which do not name it."""
    try:
        with open(_selection_path(dot_dp), "r") as f:
            return os.path.join(dot_dp, json.load(f)["system_configuration"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def is_outdated(dot_dp: str) -> bool:
    """Whether the suggestions, the hotspot data, the applied suggestions or the used system configuration changed
    after the last prediction."""
    try:
        predicted_at = os.path.getmtime(_selection_path(dot_dp))
    except OSError:
        return False
    inputs = [os.path.join(dot_dp, "explorer", "patterns.json"), hotspots_json_path(dot_dp)]
    system = _used_system_configuration(dot_dp)
    if system == os.path.join(dot_dp, system_store.USED_CONFIGURATION):
        # by content: the system of the user is shared by all projects and holds every number of threads
        used = load_json_file(system)
        if used is None or not system_store.is_current(dot_dp, used):
            return True
    elif system is not None:
        inputs += [system, system_store.project_path(dot_dp)]
    for path in inputs:
        if os.path.exists(path) and os.path.getmtime(path) > predicted_at:
            return True
    return changed_after(dot_dp, predicted_at)


def read_measurements(dot_dp: str) -> Dict[str, SelectionMeasurement]:
    """configuration -> measurement of the last prediction."""
    try:
        with open(_measurements_path(dot_dp), "r") as f:
            measurements = [
                SelectionMeasurement(**{**e, "scaling": tuple(ScalingPoint(**p) for p in e.get("scaling", ()))})
                for e in json.load(f)
            ]
    except (OSError, ValueError, TypeError):
        return {}
    return {measurement.configuration: measurement for measurement in measurements}


def store_measurement(dot_dp: str, measurement: SelectionMeasurement) -> None:
    """Replaces the one of the same configuration, but keeps what it knew about other numbers of threads."""
    measurements = read_measurements(dot_dp)
    old = measurements.get(measurement.configuration)
    if old is not None and old.machine == measurement.machine:
        points = {point.threads: point for point in (*get_points(old), *measurement.scaling)}
        points.pop(measurement.threads, None)
        points.pop(0, None)
        measurement = replace(measurement, scaling=tuple(points[threads] for threads in sorted(points)))
    measurements[measurement.configuration] = measurement
    _write_measurements(dot_dp, measurements)


def get_points(measurement: SelectionMeasurement) -> List[ScalingPoint]:
    """For all numbers of threads, the one of the measurement included."""
    own = ScalingPoint(measurement.threads, measurement.status, measurement.sequential, measurement.parallel)
    return sorted([own, *measurement.scaling], key=lambda point: point.threads)


def discard_measurement(dot_dp: str, configuration: str) -> None:
    measurements = read_measurements(dot_dp)
    if measurements.pop(configuration, None) is not None:
        _write_measurements(dot_dp, measurements)


def _write_measurements(dot_dp: str, measurements: Dict[str, SelectionMeasurement]) -> None:
    entries: List[Dict[str, Any]] = [asdict(m) for m in measurements.values()]
    write_json_atomically(_measurements_path(dot_dp), entries)


def get_measurement(
    progress: ProgressModel, configuration: str, threads: int, machine: str
) -> Optional[SelectionMeasurement]:
    """What a run of the autotuner with a fixed combination measured, None if it did not get that far."""
    sequential = [m for m in progress.measurements if not m.suggestions]
    selected = [m for m in progress.measurements if m.suggestions]
    if not sequential or not selected:
        return None
    reference = float(sequential[0].runtime or 0)
    return SelectionMeasurement(
        configuration,
        selected[-1].status,
        reference,
        float(selected[-1].runtime or 0),
        threads,
        machine,
        tuple(ScalingPoint(count, status, reference, time) for count, (time, status) in progress.scaling.items()),
    )


def is_good(measurements: Sequence[SelectionMeasurement]) -> bool:
    """Whether the selection is a good solution: correct everywhere, and faster in all configurations together (the
    longer ones count more, as for the prediction)."""
    if not measurements or any(m.status != VALID for m in measurements):
        return False
    return sum(m.parallel for m in measurements) <= (1 - MIN_GAIN) * sum(m.sequential for m in measurements)
