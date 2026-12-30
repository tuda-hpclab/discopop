# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Measures how parallel loops behave on this computer, and applies what the user decides about the result."""

import json
import statistics
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import LoopPoint, ParallelLoopModel
from discopop_library.discopop_optimizer.classes.system import system_store

RELEVANT_TIME = 50  # us, of a sequential loop

# two measurements at the same time would disturb each other
_LOCK = threading.Lock()


@dataclass(frozen=True)
class ComputerMeasurement:
    threads: int
    values: Dict[str, Any]  # the simple ones for the number of threads, as in "host_values" of a system
    loop_models: Optional[Dict[str, Any]] = None  # the formulas, as in "parallel_loop_models" of a system
    problem: str = ""  # why there are no formulas


def read_models(loop_models: Dict[str, Any]) -> Dict[str, ParallelLoopModel]:
    """By the type of the loops. ``loop_models``: as in a system."""
    return {kind: ParallelLoopModel.from_json(model) for kind, model in loop_models[system_store.MODELS].items()}


def read_points(loop_models: Dict[str, Any]) -> Dict[str, List[LoopPoint]]:
    """The measured values. Formulas stored by an older version have none."""
    points = loop_models.get(system_store.POINTS, {})
    return {kind: [LoopPoint.from_json(p) for p in points.get(kind, [])] for kind in loop_models[system_store.MODELS]}


@dataclass(frozen=True)
class Decision:
    """What is to be stored; None: stays as it is."""

    values: Optional[Dict[str, Any]] = None
    loop_models: Optional[Dict[str, Any]] = None

    def store(self, dot_dp: str, threads: int) -> None:
        if self.values is not None:
            system_store.store_host_values(dot_dp, threads, self.values)
        if self.loop_models is not None:
            system_store.store_loop_models(dot_dp, self.loop_models)


def accept(measurement: ComputerMeasurement) -> Decision:
    return Decision(measurement.values, measurement.loop_models)


def decline(measurement: ComputerMeasurement) -> Decision:
    """The simple values are used. An empty set of formulas is stored, so they are not measured again by themselves."""
    compiler = measurement.values[system_store.COMPILER]
    return Decision(measurement.values, {system_store.COMPILER: compiler, system_store.MODELS: {}})


def keep() -> Decision:
    return Decision()


def is_needed(dot_dp: str, threads: int) -> bool:
    """Whether the formulas were neither measured nor declined, and can be measured."""
    # imported when needed: the start of the GUI does not have to wait for it
    from discopop_library.discopop_optimizer.classes.system import calibration

    try:
        return calibration.needs_loop_models(dot_dp, threads) and calibration.can_measure_loop_models()
    except system_store.SystemStoreError:
        return False  # reported by the prediction


def measure(threads: int, log: Callable[[str], object]) -> ComputerMeasurement:
    """Takes about 10 seconds. ``log`` gets the details line by line.
    Raises CalibrationFailure if there are not even the simple values."""
    from discopop_library.discopop_optimizer.classes.system import calibration

    with _LOCK:
        values = calibration.get_host_values(calibration.measure(threads, log))
        try:
            loop_models = calibration.measure_loop_models(log, log)
        except calibration.CalibrationFailure as failure:
            return ComputerMeasurement(threads, values, problem=str(failure))
    points = read_points(loop_models)
    for kind, model in read_models(loop_models).items():
        log(f"Formula for {kind} loops, typical deviation {get_deviation(model, points[kind]):.0%}:")
        log("  " + json.dumps(model.to_json()))
    return ComputerMeasurement(threads, values, loop_models)


def get_deviation(model: ParallelLoopModel, points: List[LoopPoint]) -> float:
    """The median deviation of the times of the parallel loops according to the formula from the measured ones. Loops
    which are too short to be worth being parallelized do not count."""
    deviations = []
    for point in points:
        time = point.sequential / point.threads + point.overhead
        overhead = model.get_overhead(point.threads, point.workload * model.time_per_workload, point.iterations)
        if time > 0 and point.sequential >= RELEVANT_TIME:
            deviations.append(abs(point.sequential / point.threads + float(overhead) - time) / time)
    return statistics.median(deviations) if deviations else 0.0
