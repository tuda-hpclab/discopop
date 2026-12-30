# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from matplotlib.figure import Figure

from discopop_library.ProjectManager.plots.evaluation_chart import render_evaluations
from discopop_library.ProjectManager.plots.hotspot_data import sidecar_path
from discopop_library.ProjectManager.services import prediction_evaluation as service
from discopop_library.ProjectManager.services.optimizer_selection import SelectionMeasurement
from discopop_library.ProjectManager.services.prediction_evaluation import Predictions


@pytest.fixture
def selection(tmp_path: Path) -> Dict[str, Any]:
    """Two runs of the small and one of the large input; the third loop has no patch."""

    def loop(suggestion: int, selected: bool, saved_share: float, *saved_times: float) -> Dict[str, Any]:
        times = {str(run): time for run, time in enumerate(saved_times)}
        return {"suggestion": suggestion, "selected": selected, "saved_share": saved_share, "saved_times": times}

    for suggestion in ("1", "2", "4"):
        (tmp_path / "patch_generator" / suggestion).mkdir(parents=True)
        (tmp_path / "patch_generator" / suggestion / "a.patch").write_text("x")
    (tmp_path / "hotspot_detection").mkdir()
    runs = [{"run": run, "config": name} for run, name in enumerate(("small", "large", "small"))]
    Path(sidecar_path(str(tmp_path))).write_text(json.dumps({"runs": runs}))
    return {
        "loops": [
            loop(1, True, 0.4, 0.0, 5.0, -0.2),
            loop(2, True, 0.1, 0.4, 0.0),  # not executed in the last run
            loop(3, True, 0.3, 1.0, 1.0, 1.0),
            loop(4, False, -0.1, 1.0, 1.0, 1.0),
        ],
        "program_times": {"0": 1.0, "1": 10.0, "2": 1.0},
        "threads": 4,
    }


def _read(dot_dp: Path, selection: Any) -> Predictions:
    (dot_dp / "optimizer").mkdir(exist_ok=True)
    (dot_dp / "optimizer" / "selection.json").write_text(json.dumps(selection))
    return service.read_predictions(str(dot_dp))


def test_every_input_has_a_prediction_of_its_own(tmp_path: Path, selection: Dict[str, Any]) -> None:
    predictions = _read(tmp_path, selection)
    assert predictions.by_configuration == {"small": pytest.approx(1 / 0.9), "large": 2.0}
    assert predictions.overall == pytest.approx(2.0) and predictions.threads == 4


@pytest.mark.parametrize("missing", ["run log", "times", "file"])
def test_only_the_overall_prediction_is_known(tmp_path: Path, selection: Dict[str, Any], missing: str) -> None:
    if missing == "run log":  # measured outside of the GUI
        Path(sidecar_path(str(tmp_path))).unlink()
    elif missing == "times":  # predicted by an older version
        del selection["program_times"]
    predictions = service.read_predictions(str(tmp_path)) if missing == "file" else _read(tmp_path, selection)
    assert predictions.by_configuration == {}
    assert predictions.overall == (None if missing == "file" else pytest.approx(2.0))


def test_damaged_predictions(tmp_path: Path, selection: Dict[str, Any]) -> None:
    contents: Any = ([], {}, {"loops": 1}, {**selection, "threads": None}, {**selection, "program_times": []})
    for damaged in contents:
        assert _read(tmp_path, damaged) == Predictions()


def _measure(name: str, parallel: float, status: str = "valid", **values: Any) -> SelectionMeasurement:
    return SelectionMeasurement(name, status, 10.0, parallel, **values)


def test_the_measurements_are_compared_with_the_predictions() -> None:
    predictions = Predictions({"small": 1.0, "large": 2.5, "unmeasured": 1.5}, 2.0, 4)
    evaluations = service.evaluate(
        predictions,
        [
            _measure("large", 5.0, threads=4),
            _measure("small", 12.5),  # by an older version
            _measure("other", 4.0, threads=4),
            _measure("wrong", 1.0, "invalid", threads=4),
            _measure("threads", 5.0, threads=8),
            _measure("cluster", 5.0, threads=4, machine="lab"),
        ],
    )
    deviations = [None if e.deviation is None else round(e.deviation, 2) for e in evaluations]
    assert deviations == [-0.2, -0.2, 0.25, None, None, None, None]
    assert [e.configuration for e in evaluations if e.is_own_prediction] == ["large", "small", "unmeasured"]
    assert [e.note for e in evaluations if e.note] == [
        "measured with 8 threads, predicted for 4",
        "measured on lab, predicted for this computer",
    ]
    summary = service.summarize(evaluations)
    assert "by 20% on average (2 configurations), all of them are lower" in summary
    assert service.summarize(evaluations[2:]) == ""

    figure: Any = Figure()
    render_evaluations(figure, evaluations)
    texts: List[str] = [text.get_text() for text in figure.axes[0].texts]
    assert texts[:2] == ["2.50x", "2.00x (-20%)"] and texts[4:8] == [
        "2.00x *",
        "2.50x (+25%)",
        "2.00x *",
        "wrong output",
    ]
    assert texts[-2:] == ["1.50x", "not measured"]
