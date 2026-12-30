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

from discopop_library.ProjectManager.plots.evaluation_chart import (
    OVERALL_COLOR,
    describe_failures,
    describe_lines,
    render_evaluations,
)
from discopop_library.ProjectManager.plots.hotspot_data import sidecar_path
from discopop_library.ProjectManager.services import prediction_evaluation as service
from discopop_library.ProjectManager.services.optimizer_selection import ScalingPoint, SelectionMeasurement
from discopop_library.ProjectManager.services.prediction_evaluation import Predictions


@pytest.fixture
def selection(tmp_path: Path) -> Dict[str, Any]:
    """Two runs of the small and one of the large input; the third loop has no patch. Predicted for 2 of 3 threads."""

    def loop(suggestion: int, selected: bool, *saved_times: float) -> Dict[str, Any]:
        times = {str(run): time for run, time in enumerate(saved_times)}
        scaling = {run: [0.0, time, 1.5 * time] for run, time in times.items()} if selected else {}
        return {"suggestion": suggestion, "selected": selected, "saved_times": times, "scaling": scaling}

    for suggestion in ("1", "2", "4"):
        (tmp_path / "patch_generator" / suggestion).mkdir(parents=True)
        (tmp_path / "patch_generator" / suggestion / "a.patch").write_text("x")
    (tmp_path / "hotspot_detection").mkdir()
    runs = [{"run": run, "config": name} for run, name in enumerate(("small", "large", "small"))]
    Path(sidecar_path(str(tmp_path))).write_text(json.dumps({"runs": runs}))
    return {
        "loops": [
            loop(1, True, 0.0, 5.0, -0.2),
            loop(2, True, 0.4, 0.0),  # not executed in the last run
            loop(3, True, 1.0, 1.0, 1.0),
            loop(4, False, 1.0, 1.0, 1.0),
        ],
        "program_times": {"0": 1.0, "1": 10.0, "2": 1.0},
        "threads": 2,
    }


def _read(dot_dp: Path, selection: Any) -> Predictions:
    (dot_dp / "optimizer").mkdir(exist_ok=True)
    (dot_dp / "optimizer" / "selection.json").write_text(json.dumps(selection))
    return service.read_predictions(str(dot_dp))


def test_every_input_has_a_prediction_of_its_own(tmp_path: Path, selection: Dict[str, Any]) -> None:
    predictions = _read(tmp_path, selection)
    assert predictions.by_configuration == {
        "small": pytest.approx({1: 1.0, 2: 1 / 0.9, 3: 1 / 0.85}),
        "large": pytest.approx({1: 1.0, 2: 2.0, 3: 4.0}),
    }
    assert predictions.overall == pytest.approx({1: 1.0, 2: 12 / 6.8, 3: 12 / 4.2}) and predictions.threads == 2
    assert predictions.is_scaling_known


def test_a_loop_without_a_formula(tmp_path: Path, selection: Dict[str, Any]) -> None:
    """The others do not tell the speedup of the program for other numbers of threads."""
    selection["loops"][1]["scaling"] = {}
    predictions = _read(tmp_path, selection)
    assert predictions.by_configuration["large"] == {2: 2.0} and not predictions.is_scaling_known


def test_only_the_overall_prediction_is_known(tmp_path: Path, selection: Dict[str, Any]) -> None:
    """Without the log of the runs: they were measured outside of the GUI."""
    Path(sidecar_path(str(tmp_path))).unlink()
    predictions = _read(tmp_path, selection)
    assert predictions.by_configuration == {} and len(predictions.overall) == 3


def test_missing_and_damaged_predictions(tmp_path: Path, selection: Dict[str, Any]) -> None:
    assert service.read_predictions(str(tmp_path)) == Predictions()
    contents: Any = ([], {}, {"loops": 1}, {**selection, "threads": None}, {**selection, "program_times": []})
    for damaged in contents:
        assert _read(tmp_path, damaged) == Predictions()


def test_the_choice_of_threads() -> None:
    assert service.get_thread_choices(8, 4) == [1, 2, 4, 8]
    assert service.get_thread_choices(12, 6) == [1, 2, 4, 6, 8]


def test_entered_threads() -> None:
    assert service.parse_threads(" 24, 6 12,,6 ") == [6, 12, 24] and service.parse_threads("") == []
    assert [service.parse_threads(text) for text in ("0", "-2", "4x", "1.5")] == [None] * 4


def _measure(name: str, parallel: float, status: str = "valid", **values: Any) -> SelectionMeasurement:
    return SelectionMeasurement(name, status, 10.0, parallel, **values)


def test_the_measurements_are_compared_with_the_predictions() -> None:
    curve = {1: 1.0, 2: 2.0, 4: 2.5}
    predictions = Predictions({"large": curve, "unmeasured": curve}, curve, 4)
    scaling = (
        ScalingPoint(1, "valid", 10.0, 20.0),
        ScalingPoint(2, "valid", 12.0, 10.0),  # with a sequential run of its own
        ScalingPoint(8, "failed", 10.0, 0.0),
        ScalingPoint(16, "valid", 10.0, 4.0),  # not predicted
    )
    evaluations = service.evaluate(
        predictions,
        [
            _measure("large", 5.0, threads=4, scaling=scaling),
            _measure("other", 4.0, threads=4),
            _measure("cluster", 5.0, threads=4, machine="lab"),
        ],
    )
    # a single thread does not count
    deviations = [[round(deviation, 2) for deviation in evaluation.deviations] for evaluation in evaluations]
    assert deviations == [[-0.4, -0.2], [0.0], [], []]
    assert [e.configuration for e in evaluations if e.is_own_prediction] == ["large", "unmeasured"]
    summary = service.summarize(evaluations)
    assert "by 30% on average (2 measurements of 1 configuration), all of them are lower" in summary
    assert service.summarize(evaluations[1:]) == ""
    assert describe_failures(evaluations[0]) == "large, 8 threads: does not compile or run."
    assert describe_failures(evaluations[1]) == ""

    figure: Any = Figure()
    render_evaluations(figure, evaluations)
    [ax] = figure.axes
    lines = [line for line in ax.lines if len(line.get_xdata()) > 2 or line.get_linestyle() == "--"]
    colors = [line.get_color() for line in lines if line.get_linestyle() == "--"]
    # the prediction for all inputs only once, and the ones of the configurations in the color of the measurement
    assert colors[0] == OVERALL_COLOR and len(set(colors)) == 3
    assert [line.get_color() for line in lines if line.get_linestyle() == "-"] == [colors[1]]
    assert not ax.texts  # they would cover each other
    legend = describe_lines(evaluations)
    for text in (
        "large (30% off)",
        "other * (0% off)",
        "cluster *&",
        "unmeasured (not measured)",
        "all inputs together",
    ):
        assert text in legend

    render_evaluations(figure, evaluations[:1])
    texts: List[str] = [text.get_text() for text in figure.axes[0].texts]
    assert texts == ["1.20x\n-40%", "2.00x\n-20%", "2.50x"]
    assert "all inputs" not in describe_lines(evaluations[:1])
