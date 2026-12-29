# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Which suggestions ``-A 0`` measures one at a time.

``discopop_patch_repair`` compiles its candidates through ``-A 0 --compile-only
--search-space``, so a suggestion this algorithm leaves out is never built and never
reported. The builds themselves are out of scope here; the executor is a stub that
records the stages it is given.
"""

import logging
from types import SimpleNamespace
from typing import Any, Collection, Dict, List, Optional

import pytest

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.executor import Executor, JobResult, ResultCallback, Stage, StateCallback
from discopop_library.EmpiricalAutotuning.optimization import measure_only
from discopop_library.EmpiricalAutotuning.output.progress import DebugStatEntry
from discopop_library.HostpotLoader.HotspotType import HotspotType


class _Patterns:
    def __init__(self, ids: List[int], parts: Collection[int]) -> None:
        self.ids = ids
        self.parts = parts

    def get_pattern_ids(self) -> List[int]:
        return list(self.ids)

    def get_pattern_from_id(self, pattern_id: int) -> Any:
        # a part of another pattern (e.g. a task of a parallel region) has no patch of its own
        own = pattern_id not in self.parts
        return SimpleNamespace(applicable_pattern=own, standalone_pattern=own)


class _DetectionResult:
    def __init__(self, ids: List[int], parts: Collection[int]) -> None:
        self.patterns = _Patterns(ids, parts)


class _Executor(Executor):
    """Answers every job with a valid run; the suggestions in ``failing`` do not build."""

    def __init__(self, failing: Collection[int] = (), interrupted_after: Optional[int] = None) -> None:
        super().__init__(SimpleNamespace(configuration="tiny"), lambda: 0)  # type: ignore[arg-type]
        self.failing = failing
        self.interrupted_after = interrupted_after
        self.stages: List[List[List[int]]] = []

    def _run_jobs(self, stage: Stage, on_state: StateCallback, on_result: ResultCallback) -> None:
        self.stages.append([list(job.suggestions) for job in stage.jobs])
        for index, job in enumerate(stage.jobs):
            if index == self.interrupted_after:
                raise KeyboardInterrupt
            failed = any(s in self.failing for s in job.suggestions)
            execution = ExecutionResult(1.0, 1 if failed else 0, not failed, True, compilation_failed=failed)
            on_result(index, JobResult(job, execution, "copy"))


def _measured(
    monkeypatch: pytest.MonkeyPatch,
    hotspot_types: str,
    search_space: Optional[str],
    parts: Collection[int] = (),
    executor: Optional[_Executor] = None,
    debug_stats: Optional[List[DebugStatEntry]] = None,
) -> List[List[int]]:
    by_type: Dict[HotspotType, List[int]] = {HotspotType.YES: [1], HotspotType.MAYBE: [2], HotspotType.NO: [3]}
    monkeypatch.setattr(measure_only, "get_patterns_by_hotspot_type", lambda *a: by_type)
    monkeypatch.setattr(measure_only, "show_debug_stats", lambda *a: None)
    arguments = AutotunerArguments.__new__(AutotunerArguments)
    arguments.hotspot_types = hotspot_types
    arguments.search_space = search_space
    arguments.compile_only = False
    executor = executor or _Executor()
    measure_only.execute_measure_only(
        _DetectionResult([1, 2, 3, 4], parts),  # type: ignore[arg-type]
        {},
        logging.getLogger("test_measure_only"),
        arguments,
        0.0,
        [] if debug_stats is None else debug_stats,
        executor,
    )
    # the suggestions are independent of each other: all of them are jobs of one stage
    assert len(executor.stages) == 1
    return executor.stages[0]


def test_without_a_search_space_only_the_selected_buckets_are_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _measured(monkeypatch, "yes,maybe", None) == [[1], [2]]


def test_an_unclassified_suggestion_in_the_search_space_is_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _measured(monkeypatch, "yes,no,maybe", "1,2,3,4") == [[1], [2], [3], [4]]


def test_an_unclassified_suggestion_without_a_patch_of_its_own_is_not_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _measured(monkeypatch, "yes,no,maybe", "1,2,3,4", parts={4}) == [[1], [2], [3]]


def test_every_outcome_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    debug_stats: List[DebugStatEntry] = []
    _measured(monkeypatch, "yes,no,maybe", None, executor=_Executor(failing=[2]), debug_stats=debug_stats)
    assert [(entry[0], entry[2]) for entry in debug_stats] == [([1], 0), ([2], 1), ([3], 0)]


def test_an_interrupt_ends_the_search_and_keeps_what_was_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    debug_stats: List[DebugStatEntry] = []
    _measured(monkeypatch, "yes,no,maybe", None, executor=_Executor(interrupted_after=1), debug_stats=debug_stats)
    assert [entry[0] for entry in debug_stats] == [[1]]
