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
    return SelectionMeasurement(name, status, sequential, parallel, output_checked=True)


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


@pytest.mark.parametrize(
    "previous, outdated, new, is_good, expected",
    [
        (None, False, {"speedup": 0.6}, False, None),  # no "best combination" which is slower
        (None, False, {"speedup": 2.0}, True, 2.0),
        ({"speedup": 3.0}, False, {"speedup": 2.0}, True, 3.0),
        ({"speedup": 1.5}, False, {"speedup": 2.0}, True, 2.0),
        ({"speedup": 3.0}, True, {"speedup": 2.0}, True, 2.0),  # of other suggestions
        ({"speedup": 3.0}, True, {"speedup": 1.0}, False, 3.0),
        ({"speedup": 1.5, "machine": "cluster"}, False, {"speedup": 2.0}, True, 1.5),
        ({"speedup": 3.0}, False, None, False, 3.0),  # stopped before it stored a result
    ],
)
def test_checking_a_selection_keeps_better_results(
    tmp_path: Path,
    previous: "dict[str, object] | None",
    outdated: bool,
    new: "dict[str, object] | None",
    is_good: bool,
    expected: "float | None",
) -> None:
    results, patterns = tmp_path / "auto_tuner" / "results.json", tmp_path / "explorer" / "patterns.json"
    for path in (results, patterns):
        path.parent.mkdir()
    patterns.write_text("{}")
    os.utime(patterns, (200, 200))
    if previous is not None:
        results.write_text(json.dumps({"a": previous}))
        os.utime(results, (100, 100) if outdated else (300, 300))
    before = PreviousResults(str(tmp_path))
    if new is not None:
        results.write_text(json.dumps({"a": new}))
    before.restore_unless_better("a", is_good)
    if expected is None:
        assert not results.exists()
        return
    assert json.loads(results.read_text())["a"]["speedup"] == expected
    if outdated and not is_good:
        assert results.stat().st_mtime == 100
