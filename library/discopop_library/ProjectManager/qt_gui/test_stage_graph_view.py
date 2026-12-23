# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The view of the stage graph: what an event changes, following the search, the details of a job."""

from typing import Any, Dict, List

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QAbstractSlider, QApplication
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.plots.stage_graph import StageGraphModel
from discopop_library.ProjectManager.qt_gui.stage_graph_view import SELECT_JOB_TEXT, StageGraphView


def started(stage: int, jobs: int) -> Dict[str, Any]:
    return {
        "event": "stage_started",
        "stage": stage,
        "name": "Test",
        "jobs": [{"kind": "measure", "suggestions": [i]} for i in range(jobs)],
        "t": 0.0,
    }


def state(stage: int, job: int, name: str, **result: Any) -> Dict[str, Any]:
    return {"event": "job_state", "stage": stage, "job": job, "state": name, "t": 1.0, **result}


@pytest.fixture
def view(qtbot: QtBot) -> StageGraphView:
    view = StageGraphView()
    qtbot.addWidget(view)
    view.resize(500, 300)
    view.show()
    qtbot.waitExposed(view)
    return view


def visible_jobs(view: StageGraphView, stage: int) -> List[int]:
    """The jobs of the ``stage``-th box whose tiles are completely in the visible part."""
    area = view.view.mapToScene(view.view.viewport().rect()).boundingRect()
    jobs = view._items[stage].jobs
    return [i for i, item in enumerate(jobs) if area.contains(item.mapRectToScene(item.boundingRect()))]


def test_a_stage_is_added_when_it_is_entered(view: StageGraphView) -> None:
    assert view.stack.currentWidget() is view.empty_label
    view.ingest(started(1, 1))
    assert view.stack.currentWidget() is not view.empty_label
    view.ingest(started(2, 3))
    first, second = view._items
    assert len(second.jobs) == 3 and second.pos().x() > first.pos().x() + first.width
    assert len({(item.pos().x(), item.pos().y()) for item in second.jobs}) == 3


def test_the_view_follows_the_running_job(view: StageGraphView) -> None:
    view.ingest(started(1, 1))
    view.ingest(started(2, 200))
    assert 199 not in visible_jobs(view, 1)
    view.ingest(state(2, 199, "running"))
    assert 199 in visible_jobs(view, 1)
    view.ingest(started(3, 1))
    assert visible_jobs(view, 2) == [0]


def test_scrolling_ends_the_following_until_it_is_turned_on_again(view: StageGraphView) -> None:
    view.ingest(started(1, 1))
    view.ingest(started(2, 200))
    view.view.horizontalScrollBar().triggerAction(QAbstractSlider.SliderAction.SliderToMinimum)
    assert not view.follow_check.isChecked()
    view.ingest(state(2, 199, "running"))
    assert visible_jobs(view, 0) == [0] and 199 not in visible_jobs(view, 1)
    view.follow_check.setChecked(True)
    assert 199 in visible_jobs(view, 1)


def test_a_click_shows_the_details_and_they_follow_the_job(view: StageGraphView, qtbot: QtBot) -> None:
    view.ingest(started(1, 2))
    assert view.details.text() == SELECT_JOB_TEXT
    tile = view._items[0].jobs[1]
    position: QPoint = view.view.mapFromScene(tile.mapToScene(tile.boundingRect().center()))
    qtbot.mouseClick(view.view.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert view.selected_job() == (1, 1) and view.details.text() == "Test: Suggestions 1 • queued"
    view.ingest(state(1, 1, "failed", return_code=3))
    assert "run failed • return code 3" in view.details.text() and "run failed" in tile.toolTip()


def test_reading_the_run_again_keeps_the_selection(view: StageGraphView) -> None:
    events = [started(1, 2), state(1, 1, "valid", runtime=1.0)]
    view.set_model(StageGraphModel.from_events(events))
    view.select_job(1, 1)
    view.set_model(StageGraphModel.from_events(events))
    assert view.selected_job() == (1, 1)
    view.set_model(StageGraphModel())
    assert view.selected_job() is None and view.details.text() == SELECT_JOB_TEXT
    assert view.stack.currentWidget() is view.empty_label


def test_every_state_can_be_painted(view: StageGraphView) -> None:
    states = "queued preparing building running validating valid built invalid failed not_applied slow budget".split()
    states += ["cancelled", "other"]
    view.ingest(started(1, len(states)))
    for index, name in enumerate(states):
        view.ingest(state(1, index, name, runtime=1.0))
    view.ingest({"event": "stage_finished", "stage": 1, "cancelled": True, "t": 3.0})
    view.ingest({"event": "result", "suggestions": [5]})
    assert not view.grab().isNull()


def test_a_chain_grows_in_its_box_without_moving_its_tiles(view: StageGraphView) -> None:
    for number in range(1, 4):
        view.ingest(started(number, 1))
    assert len(view._items) == 1
    chain = view._items[0]
    places = [item.pos() for item in chain.jobs]
    for number in range(4, 30):
        view.ingest(started(number, 1))
    assert [item.pos() for item in chain.jobs[:3]] == places
    assert len({(item.x(), item.y()) for item in chain.jobs}) == len(chain.jobs) == 29
    # it follows the last step, and a click names the stage of the tile
    assert 28 in visible_jobs(view, 0) and 0 not in visible_jobs(view, 0)
    view.select_job(29, 0)
    assert view.selected_job() == (29, 0)
    view.ingest(state(29, 0, "running"))
    assert "running" in view.details.text() and chain.jobs[28].job.active and not chain.jobs[27].job.active
    assert not view.grab().isNull()


@pytest.mark.parametrize("window_color", ["#efefef", "#2b2b2b"])
def test_the_tiles_have_the_colors_of_the_palette(view: StageGraphView, qapp: QApplication, window_color: str) -> None:
    before = qapp.palette()
    try:
        qapp.setPalette(QPalette(QColor(window_color)))
        view.ingest(started(1, 1))
        tile = view._items[0].jobs[0]
        # a spot right of the text
        spot = view.view.mapFromScene(tile.mapToScene(tile.boundingRect().right() - 8, 8))
        assert view.view.viewport().grab().toImage().pixelColor(spot) == qapp.palette().color(QPalette.ColorRole.Base)
    finally:
        qapp.setPalette(before)


def test_the_header_has_room_for_the_numbers_of_the_slurm_jobs(view: StageGraphView) -> None:
    view.ingest(started(1, 2))
    narrow = view._items[0].width
    view.ingest({"event": "packages", "stage": 1, "phase": "build", "running": 12, "waiting": 12})
    item = view._items[0]
    assert item.width > narrow
    assert view.fontMetrics().horizontalAdvance(item.box.summary()) <= item.width - 24
