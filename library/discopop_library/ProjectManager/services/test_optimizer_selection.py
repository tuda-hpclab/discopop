# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
from pathlib import Path

import pytest

from discopop_library.ProjectManager.services import optimizer_selection as service
from discopop_library.ProjectManager.services.autotuner_results import PreviousResults
from discopop_library.ProjectManager.services.optimizer_selection import SelectionMeasurement


def measured(name: str, sequential: float, parallel: float, status: str = "valid") -> SelectionMeasurement:
    return SelectionMeasurement(name, status, sequential, parallel)


@pytest.mark.parametrize(
    "measurements, good",
    [
        ([], False),
        ([measured("a", 10.0, 9.7)], True),
        ([measured("a", 10.0, 9.9)], False),  # noise
        ([measured("large", 10.0, 5.0), measured("small", 1.0, 2.0)], True),  # the longer run counts more
        ([measured("large", 10.0, 11.0), measured("small", 1.0, 0.5)], False),
        ([measured("large", 10.0, 5.0), measured("small", 1.0, 0.5, "invalid")], False),  # wrong for one input
    ],
)
def test_is_good(measurements: "list[SelectionMeasurement]", good: bool) -> None:
    assert service.is_good(measurements) == good


def test_measurements_are_kept_per_configuration_until_the_next_prediction(tmp_path: Path) -> None:
    (tmp_path / "optimizer").mkdir()
    dot_dp = str(tmp_path)
    for measurement in (measured("a", 2.0, 1.0), measured("b", 2.0, 1.5), measured("a", 2.0, 0.5)):
        service.store_measurement(dot_dp, measurement)
    assert service.read_measurements(dot_dp) == {"a": measured("a", 2.0, 0.5), "b": measured("b", 2.0, 1.5)}
    service.discard_measurement(dot_dp, "a")
    assert service.read_measurements(dot_dp) == {"b": measured("b", 2.0, 1.5)}
    service.discard_selection(dot_dp)
    assert service.read_measurements(dot_dp) == {}


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"loops": [{"suggestion": 1}]}', '{"loops": [1]}'])
def test_broken_files_count_as_missing(tmp_path: Path, content: str) -> None:
    for path in (
        "optimizer/selection.json",
        "optimizer/selection_measurements.json",
        "hotspot_detection/Hotspots.json",
    ):
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(content)
    assert service.read_selection(str(tmp_path)) is None
    assert service.read_measurements(str(tmp_path)) == {}
    assert service.prediction_obstacle(str(tmp_path)) is not None


def test_a_change_of_the_input_makes_the_selection_outdated(tmp_path: Path) -> None:
    dot_dp = str(tmp_path / ".discopop")
    patterns = tmp_path / ".discopop" / "explorer" / "patterns.json"
    selection = tmp_path / ".discopop" / "optimizer" / "selection.json"
    for path in (patterns, selection):
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"loops": []}))
    os.utime(patterns, (100, 100))
    os.utime(selection, (200, 200))
    assert not service.is_outdated(dot_dp)
    os.utime(patterns, (300, 300))
    assert service.is_outdated(dot_dp)


@pytest.mark.parametrize("named", [True, False])
def test_a_change_of_the_used_system_makes_the_selection_outdated(tmp_path: Path, named: bool) -> None:
    """Predictions of older versions do not name the file they used."""
    system = tmp_path / "optimizer" / "system_configuration.json"
    selection = tmp_path / "optimizer" / "selection.json"
    system.parent.mkdir()
    system.write_text("{}")
    used = {"system_configuration": "optimizer/system_configuration.json"} if named else {}
    selection.write_text(json.dumps({"loops": [], **used}))
    os.utime(system, (100, 100))
    os.utime(selection, (200, 200))
    assert not service.is_outdated(str(tmp_path))
    os.utime(system, (300, 300))
    assert service.is_outdated(str(tmp_path)) == named


@pytest.mark.parametrize("previous", [None, {"speedup": 2.0}])
def test_measuring_a_selection_keeps_the_results_of_the_search(
    tmp_path: Path, previous: "dict[str, object] | None"
) -> None:
    results = tmp_path / "auto_tuner" / "results.json"
    results.parent.mkdir()
    if previous is not None:
        results.write_text(json.dumps({"a": previous}))
        os.utime(results, (100, 100))
    before = PreviousResults(str(tmp_path))
    before.restore("a")  # nothing was measured
    results.write_text(json.dumps({"a": {"speedup": 3.0}}))
    before.restore("a")
    if previous is None:
        assert not results.exists()
    else:
        assert json.loads(results.read_text()) == {"a": previous} and results.stat().st_mtime == 100
