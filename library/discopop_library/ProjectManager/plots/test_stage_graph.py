# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The model of the stage graph, fed with the events the autotuner reports."""

from typing import Any, Dict, List, Sequence

import pytest

from discopop_library.ProjectManager.plots.stage_graph import (
    CANCELLED,
    StageGraphModel,
    StageJob,
    format_duration,
    grid_columns,
    state_color,
    state_symbol,
)


def started(stage: int, jobs: Sequence[List[int]], t: float = 0.0) -> Dict[str, Any]:
    return {
        "event": "stage_started",
        "stage": stage,
        "name": "Test",
        "jobs": [{"kind": "measure", "suggestions": ids} for ids in jobs],
        "t": t,
    }


def state(stage: int, job: int, name: str, t: float = 0.0, **result: Any) -> Dict[str, Any]:
    return {"event": "job_state", "stage": stage, "job": job, "state": name, "t": t, **result}


def ingest(*events: Dict[str, Any]) -> StageGraphModel:
    model = StageGraphModel()
    for event in events:
        model.ingest(event)
    return model


def test_a_stage_appears_when_it_is_entered() -> None:
    model = ingest(started(1, [[]]))
    assert [stage.number for stage in model.stages] == [1]
    model.ingest(started(2, [[1], [2]]))
    assert [stage.number for stage in model.stages] == [1, 2]
    assert [job.state for job in model.stages[1].jobs] == ["queued", "queued"]


def test_the_jobs_follow_their_states() -> None:
    model = ingest(started(1, [[1], [2]]), state(1, 0, "building", 1.0))
    first, second = model.stages[0].jobs
    assert first.active and not first.finished and not second.active
    model.ingest(state(1, 0, "valid", 4.5, runtime=2.0, speedup=1.5, return_code=0))
    assert first.finished and first.outcome() == "1.50x" and model.stages[0].summary() == "1 / 2"
    assert first.details() == "Suggestions 1 • valid • runtime 2 s • speedup 1.50x • took 3.5 s in total"
    model.ingest(state(1, 1, "failed", 5.0, return_code=1, compilation_failed=True))
    model.ingest({"event": "stage_finished", "stage": 1, "cancelled": False, "t": 75.0})
    assert second.outcome() == "build failed" and "return code" not in second.details()
    assert model.stages[0].summary() == "2 / 2 • 1:15 min"


def test_a_stopped_stage_shows_what_did_not_run() -> None:
    model = ingest(
        started(1, [[1], [2], [3]]),
        state(1, 0, "valid"),
        state(1, 1, "running"),
        {"event": "stage_finished", "stage": 1, "cancelled": True, "t": 2.0},
    )
    assert [job.state for job in model.stages[0].jobs] == ["valid", CANCELLED, CANCELLED]
    assert model.stages[0].summary() == "1 / 3 • 2.0 s • stopped"


def test_a_run_that_was_killed_counts_as_stopped() -> None:
    model = StageGraphModel.from_events([started(1, [[1]]), state(1, 0, "running")])
    assert model.stages[0].cancelled and model.stages[0].jobs[0].state == CANCELLED


def test_the_result_marks_the_jobs_that_measured_it() -> None:
    model = ingest(started(1, [[1], [2, 1]]), state(1, 0, "valid"), state(1, 1, "valid"))
    assert not any(model.is_result(job) for job in model.stages[0].jobs)
    model.ingest({"event": "result", "suggestions": [1, 2]})
    assert [model.is_result(job) for job in model.stages[0].jobs] == [False, True]


def test_a_search_without_a_result_marks_nothing() -> None:
    model = ingest(started(1, [[]]), state(1, 0, "valid"), {"event": "result", "suggestions": []})
    assert not model.is_result(model.stages[0].jobs[0])


def test_other_events_and_unknown_jobs_are_skipped() -> None:
    model = ingest(
        {"event": "measurement", "suggestions": [1]}, started(1, [[1]]), state(1, 7, "valid"), state(9, 0, "valid")
    )
    assert model.stages[0].jobs[0].state == "queued"


def test_a_state_of_a_newer_autotuner_is_shown_by_its_name() -> None:
    job = StageJob("measure", [1], state="lost")
    assert job.outcome() == "lost" and state_symbol("lost") == "?" and state_color("lost")


@pytest.mark.parametrize("jobs, rows, columns", [(1, 5, 1), (5, 5, 1), (6, 5, 2), (300, 5, 10), (3, 0, 3)])
def test_the_tiles_fill_the_height_first(jobs: int, rows: int, columns: int) -> None:
    assert grid_columns(jobs, rows) == columns


def test_durations() -> None:
    assert [format_duration(s) for s in (0.72, 75, 3725)] == ["0.7 s", "1:15 min", "1:02:05 h"]
