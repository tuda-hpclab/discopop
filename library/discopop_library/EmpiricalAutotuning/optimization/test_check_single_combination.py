# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The refinement of ``-s``: which jobs it runs, and that the copies it compares are deleted."""

import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.executor import Executor, Job, JobResult, ResultCallback, Stage, StateCallback
from discopop_library.EmpiricalAutotuning.optimization import check_single_combination as csc
from discopop_library.EmpiricalAutotuning.output.progress import DebugStatEntry

ARGUMENTS: Any = SimpleNamespace(
    configuration="tiny",
    compile_only=False,
    skip_removal_pass=False,
    scaling_threads=None,
    allow_plots=False,
    hotspot_types="yes",
)


class _Executor(Executor):
    """Every job is valid; a job that keeps its tree leaves a directory."""

    def __init__(self, directory: Path, interrupted_at: Optional[int] = None) -> None:
        super().__init__(ARGUMENTS, lambda: 0)
        self.directory = directory
        self.interrupted_at = interrupted_at
        self.jobs: List[Job] = []

    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        for index, job in enumerate(stage.jobs):
            if len(self.jobs) == self.interrupted_at:
                raise KeyboardInterrupt
            self.jobs.append(job)
            tree = self.directory / str(len(self.jobs))
            if job.keep_tree:
                tree.mkdir()
            on_result(index, JobResult(job, ExecutionResult(1.0, 0, True, True), str(tree)))


@pytest.fixture
def compared(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """The commands of the comparison, which names suggestion 2 as slow."""
    commands: List[str] = []

    def run(command: str, **_kwargs: Any) -> Any:
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout=b"[2]\n", stderr=b"")

    monkeypatch.setattr(csc, "subprocess", SimpleNamespace(run=run))
    monkeypatch.setattr(csc, "get_patterns_by_hotspot_type", lambda *_args: {})
    return commands


def _check(executor: _Executor) -> List[DebugStatEntry]:
    debug_stats: List[DebugStatEntry] = []
    nothing: Dict[Any, Any] = {}
    detection_result: Any = None
    reference: Any = None
    csc.check_single_combination(
        detection_result,
        nothing,
        logging.getLogger("test_check_single"),
        0,
        reference,
        ARGUMENTS,
        7.0,
        debug_stats,
        executor,
        [1, 2],
    )
    return debug_stats


def test_the_refinement_measures_the_selection_without_the_slow_suggestions(
    tmp_path: Path, compared: List[str]
) -> None:
    executor = _Executor(tmp_path)
    debug_stats = _check(executor)
    assert [(job.suggestions, job.settings, job.timeout) for job in executor.jobs] == [
        ((1, 2), "par_settings.json", 7.0),
        ((1, 2), "hd_settings.json", None),
        ((), "hd_settings.json", None),
        ((1,), "par_settings.json", 7.0),
    ]
    assert compared == [f"hotspot_comparator -b {tmp_path}/3/.discopop -u {tmp_path}/2/.discopop"]
    # the instrumented runs are no measurements
    assert [entry[0] for entry in debug_stats] == [[1, 2], [1]]
    assert os.listdir(tmp_path) == []


def test_an_interrupted_refinement_leaves_no_copies(tmp_path: Path, compared: List[str]) -> None:
    executor = _Executor(tmp_path, interrupted_at=2)
    with pytest.raises(KeyboardInterrupt):
        _check(executor)
    assert len(executor.jobs) == 2 and compared == [] and os.listdir(tmp_path) == []
