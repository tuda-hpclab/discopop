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
    assert first.finished and first.outcome() == "1.50x" and model.boxes[0].summary() == "1 / 2"
    assert first.details() == "Suggestions 1 • valid • runtime 2 s • speedup 1.50x • took 3.5 s in total"
    model.ingest(state(1, 1, "failed", 5.0, return_code=1, compilation_failed=True))
    model.ingest({"event": "stage_finished", "stage": 1, "cancelled": False, "t": 75.0})
    assert second.outcome() == "build failed" and "return code" not in second.details()
    assert model.boxes[0].summary() == "2 / 2 • 1:15 min"


def test_a_stopped_stage_shows_what_did_not_run() -> None:
    model = ingest(
        started(1, [[1], [2], [3]]),
        state(1, 0, "valid"),
        state(1, 1, "running"),
        {"event": "stage_finished", "stage": 1, "cancelled": True, "t": 2.0},
    )
    assert [job.state for job in model.stages[0].jobs] == ["valid", CANCELLED, CANCELLED]
    assert model.boxes[0].summary() == "1 / 3 • 2.0 s • stopped"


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
    job = StageJob("measure", [1], state="paused")
    assert job.outcome() == "paused" and state_symbol("paused") == "?" and state_color("paused")


@pytest.mark.parametrize("jobs, rows, columns", [(1, 5, 1), (5, 5, 1), (6, 5, 2), (300, 5, 10), (3, 0, 3)])
def test_the_tiles_fill_the_height_first(jobs: int, rows: int, columns: int) -> None:
    assert grid_columns(jobs, rows) == columns


def test_durations() -> None:
    assert [format_duration(s) for s in (0.72, 75, 3725)] == ["0.7 s", "1:15 min", "1:02:05 h"]


def step(number: int, suggestion: int, name: str = "Search", **job: Any) -> List[Dict[str, Any]]:
    """A stage with one job that has ended."""
    entered = started(number, [[suggestion]], float(number))
    entered["name"] = name
    entered["jobs"][0].update(job)
    ended = {"event": "stage_finished", "stage": number, "cancelled": False, "t": number + 0.5}
    return [entered, state(number, 0, "valid", number + 0.5, runtime=1.0), ended]


def test_the_steps_of_a_search_share_a_box() -> None:
    events = step(1, 0, "Reference") + step(2, 1) + step(3, 2) + step(4, 3) + step(5, 1, "Best combination")
    model = ingest(*events)
    assert [[stage.number for stage in box.stages] for box in model.boxes] == [[1], [2, 3, 4], [5]]
    assert model.boxes[1].chain and not model.boxes[0].chain
    assert model.boxes[1].title() == "2 - 4  Search"
    assert model.boxes[1].summary() == "3 steps • 2.5 s"
    model.ingest(started(6, [[1]]))
    assert model.boxes[-1].running and not model.boxes[1].running


def test_stages_with_several_jobs_are_never_joined() -> None:
    model = ingest(started(1, [[1], [2]]), started(2, [[1], [2]]), started(3, [[1]]), started(4, [[1]]))
    assert [len(box.stages) for box in model.boxes] == [1, 1, 2]


def test_only_the_measurement_of_the_result_is_marked() -> None:
    model = ingest(
        *step(1, 7, kind="compile"),
        *step(2, 7, kind="check"),
        *step(3, 7, configuration="small"),
        *step(4, 7, settings="hd_settings.json"),
        *step(5, 7),
        {"event": "result", "suggestions": [7]},
    )
    assert [stage.number for stage in model.stages if model.is_result(stage.jobs[0])] == [5]


def test_a_correctness_run_shows_no_time() -> None:
    check = ingest(*step(1, 7, kind="check", configuration="small")).stages[0].jobs[0]
    assert check.outcome() == "correct"
    assert check.details().startswith("Suggestions 7 • correct • configuration small • runtime 1 s")


def test_a_run_stopped_as_too_slow_has_no_speedup() -> None:
    model = ingest(started(1, [[1]]), state(1, 0, "slow", 9.0, runtime=8.0, speedup=0.2, return_code=124))
    job = model.stages[0].jobs[0]
    assert job.finished and job.outcome() == "too slow"
    assert job.details().startswith("Suggestions 1 • too slow • runtime more than 8 s • took")


def test_a_built_candidate_waiting_for_its_run_has_not_finished() -> None:
    """--local-workers: several candidates are built at the same time and then run one after the other."""
    job = StageJob("measure", [1], state="waiting")
    assert job.active and not job.finished and job.outcome() == "built, waiting"


def test_the_work_of_slurm_is_shown_while_the_stage_runs() -> None:
    def packages(phase: str, running: int, waiting: int) -> Dict[str, Any]:
        return {"event": "packages", "stage": 1, "phase": phase, "running": running, "waiting": waiting}

    model = ingest(started(1, [[1], [2]]), packages("build", 2, 1))
    assert model.boxes[0].summary() == "0 / 2 • Slurm builds: 2 running, 1 waiting"
    model.ingest(packages("run", 0, 2))
    assert model.boxes[0].summary() == "0 / 2 • Slurm runs: 2 waiting"
    model.ingest(state(1, 0, "valid", runtime=1.0, host="node7"))
    model.ingest(state(1, 1, "lost"))
    jobs = model.stages[0].jobs
    assert "on node7" in jobs[0].details()
    assert jobs[1].finished and jobs[1].outcome() == "no result"
    model.ingest({"event": "stage_finished", "stage": 1, "cancelled": False, "t": 3.0})
    assert model.boxes[0].summary() == "2 / 2 • 3.0 s"
