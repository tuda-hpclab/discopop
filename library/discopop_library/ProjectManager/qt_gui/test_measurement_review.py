# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from typing import Any, Callable, Dict, List, Optional

import pytest
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from discopop_library.discopop_optimizer.classes.system import system_store as store
from discopop_library.ProjectManager.plots.overhead_chart import SPEEDUP
from discopop_library.ProjectManager.qt_gui.measurement_review import (
    FormulasWindow,
    MeasurementReview,
    measure_and_review,
)
from discopop_library.ProjectManager.services import computer_measurement as service
from discopop_library.ProjectManager.services.computer_measurement import ComputerMeasurement, Decision
from discopop_library.ProjectManager.services.test_computer_measurement import make_measurement


@pytest.fixture
def parent(qtbot: QtBot) -> QWidget:
    widget = QWidget()
    qtbot.addWidget(widget)
    return widget


def _create_system(entered: bool = False, models: Optional[Dict[str, Any]] = None) -> store.System:
    system = store.create_system()
    if entered:
        system["host_values"]["4"] = store.get_default_host_values(4)
    if models is not None:
        system["parallel_loop_models"] = {"compiler": "", "models": models}
    return system


@pytest.mark.parametrize(
    "system, buttons",
    [
        (None, ["Decline, Use Simple Values", "Accept"]),
        (_create_system(models={}), ["Decline, Use Simple Values", "Accept"]),
        (
            _create_system(models=(make_measurement().loop_models or {})["models"]),
            ["Decline, Use Simple Values", "Keep Previous Formulas", "Accept"],
        ),
        (_create_system(entered=True), ["Keep Entered Values", "Accept"]),
    ],
)
def test_the_offered_decisions(parent: QWidget, system: Optional[store.System], buttons: List[str]) -> None:
    review = MeasurementReview(make_measurement(), system, parent)
    shown = [b.text() for b in (review.decline_button, review.keep_button, review.accept_button) if not b.isHidden()]
    assert shown == buttons
    assert ("entered by hand" in review.values_label.text()) == ("Keep Entered Values" in buttons)


def test_the_surfaces(parent: QWidget) -> None:
    view = MeasurementReview(make_measurement(), None, parent).view
    axes = view.figure.axes
    assert [text.get_text() for text in view.figure.texts] == ["Do-all: overhead", "Reduction: overhead"]
    assert view.workload_label.text() == "256 ns" and "Do-all 0%" in view.deviation_label.text()

    axes[0].view_init(50, 10)  # rotated by the user
    view.workload_slider.setValue(2)
    view.quantity_radios[SPEEDUP].click()
    axes = view.figure.axes
    assert (axes[0].elev, axes[0].azim) == (50, 10) and view.figure.texts[1].get_text() == "Reduction: speedup"
    assert view.workload_label.text() == "4.1 µs"


def test_a_disturbed_measurement_is_pointed_out(parent: QWidget) -> None:
    view = MeasurementReview(make_measurement(noise=100.0), None, parent).view
    assert "consider measuring again" in view.deviation_label.text()


def test_formulas_without_the_measured_values(parent: QWidget) -> None:
    """Stored by an older version."""
    loop_models = make_measurement().loop_models
    assert loop_models is not None
    view = FormulasWindow({key: value for key, value in loop_models.items() if key != "points"}, parent).view
    view.workload_slider.setValue(5)
    assert "were not stored" in view.deviation_label.text() and len(view.figure.axes) == 2
    assert [text.get_text() for text in view.figure.legends[0].get_texts()] == ["formula"]


@pytest.mark.parametrize("answer", ["accept", "decline", "close", "error", "no formulas", "cancel"])
def test_the_measurement_ends_with_a_decision(
    parent: QWidget, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    measurement = make_measurement()
    ends: List[Any] = []
    texts: List[str] = []

    def measure(threads: int, log: Callable[[str], object]) -> ComputerMeasurement:
        assert threads == 4
        log("a measured value")
        if answer == "error":
            raise RuntimeError("no compiler")
        return ComputerMeasurement(4, measurement.values, problem="old") if answer == "no formulas" else measurement

    monkeypatch.setattr(service, "measure", measure)

    def end(result: Optional[ComputerMeasurement], decision: Optional[Decision], error: str) -> None:
        ends.append((result, decision, error))

    runner = measure_and_review(parent, 4, None, texts.append, end)
    if answer == "cancel":
        runner.cancel()
    if answer in ("accept", "decline", "close"):
        qtbot.waitUntil(lambda: bool(parent.findChildren(MeasurementReview)))
        [review] = parent.findChildren(MeasurementReview)
        assert review.isModal() and ends == []
        {"accept": review.accept_button.click, "decline": review.decline_button.click}.get(answer, review.close)()
    qtbot.waitUntil(lambda: bool(ends))
    [(result, decision, error)] = ends
    assert error == ("no compiler" if answer == "error" else "")
    assert (result is None) == (answer in ("error", "cancel"))
    expected = {"accept": service.accept(measurement), "decline": service.decline(measurement)}
    assert decision == expected.get(answer)
    summary = {
        "accept": "were accepted",
        "decline": "were declined",
        "close": "neither accepted nor declined",
        "error": "could not be measured: no compiler",
        "no formulas": "No formulas for the overhead of parallel loops: old",
        "cancel": "was stopped",
    }
    assert texts[0] == "a measured value\n" and summary[answer] in texts[-1]
    assert any("Traceback" in text for text in texts) == (answer == "error")
