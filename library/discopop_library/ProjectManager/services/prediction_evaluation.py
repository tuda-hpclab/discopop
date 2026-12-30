# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""How well the prediction describes the measured behavior of the program: its speedups for the configurations next to
the measured ones. Speedups are compared, not times: the prediction ranks combinations relative to the sequential
program. No GUI toolkit is imported."""

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set

from discopop_library.ProjectManager.plots.hotspot_data import deserialize_log, load_json_file, sidecar_path
from discopop_library.ProjectManager.services.optimizer_selection import VALID, SelectionMeasurement
from discopop_library.ProjectManager.services.patches import discover_suggestion_ids


@dataclass(frozen=True)
class Predictions:
    """The predicted speedups of the selected suggestions which have a patch, i.e. of what is measured."""

    by_configuration: Dict[str, float] = field(default_factory=dict)  # those with hotspot data
    overall: Optional[float] = None  # for all runs of the hotspot detection together
    threads: Optional[int] = None  # None: not known, predicted by an older version


@dataclass(frozen=True)
class Evaluation:
    """A row of the overview."""

    configuration: str
    measurement: Optional[SelectionMeasurement]
    predicted: Optional[float]  # speedup
    is_own_prediction: bool  # False: the one for all inputs together, as there is no hotspot data of this one
    note: str = ""  # why the values can not be compared

    @property
    def deviation(self) -> Optional[float]:
        """Of the measured speedup from the predicted one, e.g. -0.1 if it is 10 % lower."""
        if self.measurement is None or self.measurement.status != VALID or not self.predicted or self.note:
            return None
        return self.measurement.speedup / self.predicted - 1


def read_predictions(dot_dp: str) -> Predictions:
    data = load_json_file(os.path.join(dot_dp, "optimizer", "selection.json"))
    if data is None:
        return Predictions()
    available = set(discover_suggestion_ids(dot_dp))
    try:
        selected = [e for e in data["loops"] if e["selected"] and str(e["suggestion"]) in available]
        overall = _get_speedup(sum(float(entry["saved_share"]) for entry in selected))
        if "program_times" not in data:  # an older version
            return Predictions(overall=overall)
        times = {int(run): float(time) for run, time in data["program_times"].items()}
        savings = {run: 0.0 for run in times}
        for entry in selected:
            for run, saving in entry["saved_times"].items():
                savings[int(run)] += float(saving)
        by_configuration = {}
        for configuration, runs in _get_runs(dot_dp).items():
            total = sum(times.get(run, 0.0) for run in runs)
            speedup = _get_speedup(sum(savings.get(run, 0.0) for run in runs) / total) if total > 0 else None
            if speedup is not None:
                by_configuration[configuration] = speedup
        return Predictions(by_configuration, overall, int(data["threads"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return Predictions()


def _get_speedup(saved_share: float) -> Optional[float]:
    return 1 / (1 - saved_share) if saved_share < 1 else None


def _get_runs(dot_dp: str) -> Dict[str, Set[int]]:
    """configuration -> its runs of the hotspot detection."""
    data = load_json_file(sidecar_path(dot_dp))
    runs: Dict[str, Set[int]] = {}
    for run in deserialize_log(data).runs if data is not None else []:
        if run.config:
            runs.setdefault(run.config, set()).add(run.index)
    return runs


def evaluate(predictions: Predictions, measurements: Sequence[SelectionMeasurement]) -> List[Evaluation]:
    """The measured configurations, then the others with a prediction of their own."""
    result = []
    for measurement in measurements:
        own = predictions.by_configuration.get(measurement.configuration)
        note = ""
        if measurement.machine:
            note = f"measured on {measurement.machine}, predicted for this computer"
        elif measurement.threads and predictions.threads and measurement.threads != predictions.threads:
            note = f"measured with {measurement.threads} threads, predicted for {predictions.threads}"
        result.append(
            Evaluation(measurement.configuration, measurement, own or predictions.overall, own is not None, note)
        )
    measured = {measurement.configuration for measurement in measurements}
    for configuration, speedup in predictions.by_configuration.items():
        if configuration not in measured:
            result.append(Evaluation(configuration, None, speedup, True))
    return result


def summarize(evaluations: Sequence[Evaluation]) -> str:
    """How far the predictions of the measured configurations are off. Those without a prediction of their own do not
    tell how good the prediction is."""
    deviations = [e.deviation for e in evaluations if e.is_own_prediction and e.deviation is not None]
    if not deviations:
        return ""
    average = sum(abs(deviation) for deviation in deviations) / len(deviations)
    count = f"{len(deviations)} configuration{'' if len(deviations) == 1 else 's'}"
    text = f"The measured speedups differ from the predicted ones by {average:.0%} on average ({count})"
    if len(deviations) > 1 and all(deviation < 0 for deviation in deviations):
        text += ", all of them are lower"
    elif len(deviations) > 1 and all(deviation > 0 for deviation in deviations):
        text += ", all of them are higher"
    return text + "."
