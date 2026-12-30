# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from typing import Any, Dict, List

from discopop_library.ProjectManager.services.evaluation_progress import EvaluationProgress


def _state(state: str, job: int = 0, **values: Any) -> Dict[str, Any]:
    return {"event": "job_state", "job": job, "state": state, **values}


def _stage(*jobs: Dict[str, Any]) -> Dict[str, Any]:
    return {"event": "stage_started", "jobs": list(jobs)}


def test_the_runs_of_all_configurations_are_counted() -> None:
    now = [100.0]
    progress = EvaluationProgress(["small", "large"], 4, 2, lambda: now[0])
    assert progress.total == 10
    texts: List[str] = []
    selected = {"suggestions": [3]}
    for event in (
        _stage({"suggestions": []}),
        _state("building"),
        _state("valid", runtime=2.0),
        _stage(selected),
        _state("running"),
        _state("valid", runtime=1.0),
        _stage({**selected, "threads": 1}, {**selected, "threads": 8}),
        _state("running", 1),
        _state("failed", 1, runtime=None),
        _state("queued"),
    ):
        progress.ingest(event)
        texts.append(progress.describe())
    assert texts[1].startswith("small (1 of 2 configurations): compiling the sequential program… 0 of 10")
    assert "running the selection with 4 threads… 1 of 10" in texts[4]
    assert "running the selection with 8 threads… 2 of 10" in texts[7]
    assert "waiting… 3 of 10 measurements done, 0 s" in texts[9]

    # the first one ended early
    now[0] += 65
    progress.enter("large")
    assert progress.describe() == "large (2 of 2 configurations): starting… 5 of 10 measurements done, 1:05 min"


def test_a_single_configuration() -> None:
    progress = EvaluationProgress(["tiny"], 1, 0)
    progress.ingest(_stage({"suggestions": [3]}))
    progress.ingest(_state("running"))
    assert progress.describe().startswith("tiny: running the selection with 1 thread… 0 of 3")
