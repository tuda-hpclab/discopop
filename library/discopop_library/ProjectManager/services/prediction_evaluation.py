# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""How well the prediction describes the program: the predicted speedups of the selection next to the measured ones,
over the numbers of threads. Speedups are compared, not times: the prediction ranks combinations relative to the
sequential program. The selection is always the one made for the number of threads of the prediction.

No GUI toolkit is imported.
"""

import os
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from discopop_library.ProjectManager.plots.hotspot_data import deserialize_log, load_json_file, sidecar_path
from discopop_library.ProjectManager.services.optimizer_selection import (
    VALID,
    ScalingPoint,
    SelectionMeasurement,
    get_points,
)
from discopop_library.ProjectManager.services.patches import discover_suggestion_ids

Curve = Dict[int, float]  # number of threads -> speedup


@dataclass(frozen=True)
class Predictions:
    """The predicted speedups of the selected suggestions which have a patch, i.e. of what is measured."""

    by_configuration: Dict[str, Curve] = field(default_factory=dict)  # those with hotspot data
    overall: Curve = field(default_factory=dict)  # for all runs of the hotspot detection together
    threads: Optional[int] = None  # the selection was made for; None: there is no prediction

    @property
    def is_scaling_known(self) -> bool:
        """Without the formulas of the computer, only the speedup for ``threads`` is predicted."""
        return len(self.overall) > 1


@dataclass(frozen=True)
class Evaluation:
    """The predicted and the measured speedups of a configuration."""

    configuration: str
    predicted: Curve
    is_own_prediction: bool  # False: the one for all inputs together, as there is no hotspot data of this one
    points: Tuple[ScalingPoint, ...] = ()
    machine: str = ""  # measured on this cluster, whereas the prediction is for this computer

    def get_deviation(self, point: ScalingPoint) -> Optional[float]:
        """Of the measured speedup from the predicted one, e.g. -0.1 if it is 10 % lower."""
        predicted = self.predicted.get(point.threads)
        if point.status != VALID or not predicted or self.machine:
            return None
        return point.speedup / predicted - 1

    @property
    def deviations(self) -> List[float]:
        """With a single thread, every prediction is close to 1: it does not tell how good it is."""
        deviations = [self.get_deviation(point) for point in self.points if point.threads > 1]
        return [deviation for deviation in deviations if deviation is not None]


def read_predictions(dot_dp: str) -> Predictions:
    data = load_json_file(os.path.join(dot_dp, "optimizer", "selection.json"))
    if data is None:
        return Predictions()
    available = set(discover_suggestion_ids(dot_dp))
    try:
        selected = [e for e in data["loops"] if e["selected"] and str(e["suggestion"]) in available]
        times = {int(run): float(time) for run, time in data["program_times"].items()}
        threads = int(data["threads"])
        by_configuration = {}
        for configuration, runs in _get_runs(dot_dp).items():
            curve = _get_curve(selected, times, runs & set(times), threads)
            if curve:
                by_configuration[configuration] = curve
        return Predictions(by_configuration, _get_curve(selected, times, times, threads), threads)
    except (KeyError, TypeError, ValueError, AttributeError):  # damaged, or by an older version
        return Predictions()


def _get_curve(selected: Sequence[Any], times: Dict[int, float], runs: Collection[int], threads: int) -> Curve:
    """The speedups in ``runs`` together."""
    total = sum(times[run] for run in runs)
    if total <= 0:
        return {}
    savings = {threads: sum(_sum(entry["saved_times"], runs) for entry in selected)}
    # a loop without a formula is only known for ``threads``; the formulas can cover different numbers of threads
    counts = min((len(values) for e in selected for values in e["scaling"].values()), default=0)
    if all(entry["scaling"] for entry in selected):
        for index in range(counts):
            savings[index + 1] = sum(
                _sum({run: values[index] for run, values in entry["scaling"].items()}, runs) for entry in selected
            )
    return {count: total / (total - saving) for count, saving in sorted(savings.items()) if saving < total}


def _sum(values: Dict[str, Any], runs: Collection[int]) -> float:
    """A loop has no value for a run which did not execute it."""
    return sum(float(value) for run, value in values.items() if int(run) in runs)


def _get_runs(dot_dp: str) -> Dict[str, Set[int]]:
    """configuration -> its runs of the hotspot detection."""
    data = load_json_file(sidecar_path(dot_dp))
    runs: Dict[str, Set[int]] = {}
    for run in deserialize_log(data).runs if data is not None else []:
        if run.config:
            runs.setdefault(run.config, set()).add(run.index)
    return runs


def get_thread_choices(cpus: int, predicted: int) -> List[int]:
    """Powers of two and the number of threads of the prediction."""
    return sorted({2**exponent for exponent in range(cpus.bit_length()) if 2**exponent <= cpus} | {predicted})


def parse_threads(text: str) -> Optional[List[int]]:
    """Numbers separated by commas or spaces, e.g. "6, 12"; None if there is anything else."""
    parts = text.replace(",", " ").split()
    if not all(part.isdecimal() and int(part) > 0 for part in parts):
        return None
    return sorted({int(part) for part in parts})


def evaluate(predictions: Predictions, measurements: Iterable[SelectionMeasurement]) -> List[Evaluation]:
    """The measured configurations, then the others with a prediction of their own."""
    result = []
    for measurement in measurements:
        own = predictions.by_configuration.get(measurement.configuration)
        points = tuple(get_points(measurement))
        result.append(
            Evaluation(
                measurement.configuration, own or predictions.overall, own is not None, points, measurement.machine
            )
        )
    measured = {evaluation.configuration for evaluation in result}
    for configuration, curve in predictions.by_configuration.items():
        if configuration not in measured:
            result.append(Evaluation(configuration, curve, True))
    return result


def summarize(evaluations: Sequence[Evaluation]) -> str:
    """How far the predictions of the measured configurations are off. Those without a prediction of their own do not
    tell how good the prediction is."""
    own = [evaluation for evaluation in evaluations if evaluation.is_own_prediction and evaluation.deviations]
    deviations = [deviation for evaluation in own for deviation in evaluation.deviations]
    if not deviations:
        return ""
    average = sum(abs(deviation) for deviation in deviations) / len(deviations)
    count = f"{len(deviations)} measurement{'' if len(deviations) == 1 else 's'} of "
    count += f"{len(own)} configuration{'' if len(own) == 1 else 's'}"
    text = f"The measured speedups differ from the predicted ones by {average:.0%} on average ({count})"
    if len(deviations) > 1 and all(deviation < 0 for deviation in deviations):
        text += ", all of them are lower"
    elif len(deviations) > 1 and all(deviation > 0 for deviation in deviations):
        text += ", all of them are higher"
    return text + "."
