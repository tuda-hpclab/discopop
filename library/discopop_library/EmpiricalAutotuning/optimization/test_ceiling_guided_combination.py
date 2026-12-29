# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Unit tests for the ceiling-guided batch search (-A 7).

The decision logic (``CeilingSearch``) is driven through fake callbacks and a fake clock: nothing is built or run.
The binding to ``CodeConfiguration`` is tested with a stand-in class that records under which arguments every
operation was made, which is what the two-configurations design must get right.
"""

import math
import json
import logging
import time
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import pytest

from discopop_library.EmpiricalAutotuning import search_clock
from discopop_library.Amdahl.model import SuggestionRegion
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning import executor as executor_module
from discopop_library.EmpiricalAutotuning.executor import LocalExecutor
from discopop_library.EmpiricalAutotuning.optimization import ceiling_guided_combination as cgc
from discopop_library.EmpiricalAutotuning.optimization.ceiling_guided_combination import (
    BudgetExhausted,
    CeilingOutcome,
    CeilingSearch,
    CheckResult,
    StoppedSlow,
)
from discopop_library.EmpiricalAutotuning.output.progress import (
    DebugStatEntry,
    ProgressList,
    ProgressReporter,
    StoppedSlowEntry,
    set_active_reporter,
)
from discopop_library.HostpotLoader.HotspotType import HotspotType

THREADS = 8


class _Recorder(ProgressReporter):
    """A reporter that keeps the events instead of printing them."""

    def __init__(self) -> None:
        super().__init__("large", None)
        self.events: List[Dict[str, Any]] = []

    def _emit(self, obj: Dict[str, Any]) -> None:
        obj.setdefault("config", self.configuration)
        self.events.append(obj)

    def of(self, kind: str) -> List[Dict[str, Any]]:
        return [e for e in self.events if e["event"] == kind]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _region(suggestion_id: int, share: Optional[float], start: int, end: int, file_id: int = 1) -> SuggestionRegion:
    return SuggestionRegion(suggestion_id, file_id, start, end, share)


# disjoint regions in one file unless a test needs nesting
def _regions(shares: Dict[int, float]) -> Dict[int, SuggestionRegion]:
    return {i: _region(i, share, 100 * i, 100 * i + 50) for i, share in shares.items()}


class _World:
    """Fake callbacks around a ``CeilingSearch``; records every call."""

    def __init__(
        self,
        shares: Dict[int, float],
        regions: Optional[Dict[int, SuggestionRegion]] = None,
        exclusions: Optional[Dict[int, Set[int]]] = None,
        compile_ok: Callable[[Sequence[int]], bool] = lambda ids: True,
        check_ok: Callable[[Sequence[int]], bool] = lambda ids: True,
        runtime: Optional[Callable[[Sequence[int]], Tuple[float, bool]]] = None,
        reference_runtime: float = 100.0,
        budget: Optional[float] = None,
        noise: float = 0.02,
        warning_share: float = 0.5,
        max_measurements: int = 0,
        timed_cost: float = 0.0,
        estimate: float = 0.0,
        candidates: Optional[List[int]] = None,
        compile_cost: float = 0.0,
        check_cost: float = 0.0,
        correctness_reference_s: float = 0.0,
        slow_stops: bool = True,
    ) -> None:
        self.reporter = _Recorder()
        self.reporter.baseline(reference_runtime, True, THREADS)
        self.clock = _Clock()
        self.debug_stats: List[DebugStatEntry] = []
        self.compiled: List[List[int]] = []
        self.checked: List[List[int]] = []
        self.timed: List[List[int]] = []
        # the slow cap every timed run was given, and the wall clock the world knows of each timed set
        self.slow_caps: List[Optional[float]] = []
        self._wall_clock: Dict[Tuple[int, ...], float] = {(): reference_runtime}
        self._slow_stops = slow_stops
        self.timed_cost = timed_cost
        self.compile_cost = compile_cost
        self.check_cost = check_cost
        self._compile_ok = compile_ok
        self._check_ok = check_ok
        # by default every suggestion in the set takes 10 percent off the runtime
        self._runtime = runtime or (lambda ids: (reference_runtime * (0.9 ** len(ids)), True))
        self.search = CeilingSearch(
            candidates=sorted(shares) if candidates is None else candidates,
            regions=regions if regions is not None else _regions(shares),
            threads=THREADS,
            exclusions=exclusions or {},
            compile_fn=self._compile,
            check_fn=self._check,
            measure_fn=self._measure,
            wall_clock_fn=lambda ids: self._wall_clock.get(tuple(ids)),
            reference_runtime=reference_runtime,
            budget=budget,
            clock=self.clock,
            noise_threshold=noise,
            gain_warning_share=warning_share,
            max_measurements=max_measurements,
            cost_estimate_fn=lambda: estimate,
            reporter=self.reporter,
            correctness_config="tiny",
            correctness_reference_s=correctness_reference_s,
        )

    def _compile(self, ids: Sequence[int]) -> bool:
        self.compiled.append(list(ids))
        self.clock.now += self.compile_cost
        return self._compile_ok(ids)

    def _check(self, ids: Sequence[int]) -> CheckResult:
        self.checked.append(list(ids))
        self.clock.now += self.check_cost
        ok = self._check_ok(ids)
        return CheckResult(ok, 0 if ok else 1)

    def _measure(self, ids: Sequence[int], slow_cap: Optional[float] = None) -> Tuple[float, bool]:
        self.timed.append(list(ids))
        self.slow_caps.append(slow_cap)
        runtime, valid = self._runtime(ids)
        if self._slow_stops and slow_cap is not None and runtime > slow_cap:
            # what the wrapper does for a run the slow cap stopped: it ran for the cap, one marked entry
            self.clock.now += min(self.timed_cost, slow_cap)
            entry = StoppedSlowEntry((list(ids), slow_cap, 0, True, True, "", []))  # type: ignore[arg-type]
            self.debug_stats.append(entry)
            self.reporter.measurement(list(ids), slow_cap, 0, True, True, stopped_slow=True)
            raise StoppedSlow(slow_cap)
        self.clock.now += self.timed_cost
        self._wall_clock[tuple(ids)] = runtime
        # what the wrapper does: one debug_stats entry, which is the measurement event
        self.debug_stats.append((list(ids), runtime, 0 if valid else 1, valid, True, "", []))
        self.reporter.measurement(list(ids), runtime, 0 if valid else 1, valid, True)
        return runtime, valid

    def run(self) -> CeilingSearch:
        self.search.run()
        return self.search


# -- ranking and the pool -----------------------------------------------------------------------------------


def test_plan_ranks_by_gain_then_id() -> None:
    world = _World({3: 0.2, 1: 0.2, 2: 0.4})
    plan = world.search.plan()
    assert [entry["id"] for entry in plan] == [2, 1, 3]
    assert plan[0]["share"] == 0.4
    gains = [float(str(entry["gain"])) for entry in plan]
    assert gains == sorted(gains, reverse=True)


def test_marginal_gain_grows_with_the_accepted_set() -> None:
    world = _World({1: 0.4, 2: 0.2})
    base = world.search._gain([2])
    world.search.accepted = [1]
    assert world.search._gain([2]) > base


def test_ranking_follows_the_marginal_gain_of_the_accepted_set() -> None:
    # the big candidate is accepted: the ranking of the rest is by gain over the accepted set
    world = _World({1: 0.5, 2: 0.1, 3: 0.2})
    world.search.accepted = [1]
    assert world.search._pool() == [3, 2]


def test_negligible_candidates_are_dropped_and_never_compiled() -> None:
    world = _World({1: 0.4, 2: 0.0005})
    search = world.run()
    assert search.excluded["negligible"] == [2]
    assert all(2 not in ids for ids in world.compiled + world.checked + world.timed)


# -- compatibility ------------------------------------------------------------------------------------------


def test_compatibility_exclusion_nesting_and_same_start_line() -> None:
    regions = {
        1: _region(1, 0.3, 10, 50),
        2: _region(2, 0.2, 20, 30),  # nested in 1
        3: _region(3, 0.2, 10, 20),  # same start line as 1 (and nested)
        4: _region(4, 0.1, 60, 70),
        5: _region(5, 0.1, 5, 15),  # overlaps 1 without being nested: compatible
        6: _region(6, 0.1, 60, 70, file_id=2),  # same lines as 4, other file
        7: _region(7, 0.1, 80, 90),
    }
    world = _World({}, regions=regions, exclusions={4: {7}}, candidates=sorted(regions))
    compatible = world.search._compatible
    assert not compatible(2, [1])  # nested in a member
    assert not compatible(1, [2])  # containing a member
    assert not compatible(3, [1])  # alternatives for the same code
    assert compatible(5, [1])
    assert compatible(6, [4])
    assert not compatible(7, [4])  # exclusion map, both directions
    assert not compatible(4, [7])
    assert not compatible(4, [1, 7])
    # a candidate that failed to compile with this batch is blocked for it
    assert not compatible(4, [1], blocked={4})
    assert compatible(4, [1])


def test_regions_nested_through_calls_are_not_combined() -> None:
    import dataclasses

    outer = dataclasses.replace(_region(1, 0.3, 10, 50), function="1:5", exclusive_callees=frozenset({"2:100"}))
    inner = dataclasses.replace(_region(2, 0.2, 110, 120, file_id=2), function="2:100")
    other = dataclasses.replace(_region(3, 0.1, 200, 210, file_id=2), function="2:190")
    world = _World({}, regions={1: outer, 2: inner, 3: other}, candidates=[1, 2, 3])
    compatible = world.search._compatible
    assert not compatible(2, [1])
    assert not compatible(1, [2])
    assert compatible(3, [1])


def test_pool_never_contains_regions_nested_in_the_accepted_set() -> None:
    regions = {1: _region(1, 0.4, 10, 50), 2: _region(2, 0.2, 20, 30), 3: _region(3, 0.1, 100, 120)}
    world = _World({}, regions=regions, candidates=[1, 2, 3])
    world.search.accepted = [1]
    assert world.search._pool() == [3]


def test_nested_candidates_are_not_batched_together() -> None:
    regions = {1: _region(1, 0.4, 10, 50), 2: _region(2, 0.2, 20, 30)}
    world = _World({}, regions=regions, candidates=[1, 2])
    search = world.run()
    assert all(not ({1, 2} <= set(ids)) for ids in world.timed)
    assert search.accepted == [1]


# -- phase 0 and the batch ------------------------------------------------------------------------------------


def test_a_candidate_that_does_not_compile_alone_is_excluded_when_a_batch_considers_it() -> None:
    world = _World({1: 0.4, 2: 0.3}, compile_ok=lambda ids: 2 not in ids)
    search = world.run()
    assert search.excluded["compile"] == [2]
    first = world.reporter.of("compile_check")[:3]
    # [1] joins the batch; [1, 2] fails together, and [2] fails alone (on the empty accepted set): excluded
    assert [(e["suggestions"], e["ok"], e["excluded"]) for e in first] == [
        ([1], True, []),
        ([1, 2], False, []),
        ([2], False, [2]),
    ]
    assert all(2 not in ids for ids in world.timed)


def test_batch_takes_the_best_candidate_alone_when_it_holds_half_the_log_gain() -> None:
    world = _World({1: 0.6, 2: 0.02, 3: 0.02}, max_measurements=1)
    world.run()
    assert world.timed == [[1]]


def test_batch_target_drops_the_gain_of_candidates_that_turn_out_not_to_compile() -> None:
    # The top candidate does not build; it is found out only when the batch considers it (lazy compiles). Half of the
    # log-gain of the pool *with* it is out of reach for the rest, so a stale target would batch every candidate.
    shares = {1: 0.45, 2: 0.35}
    shares.update({i: 0.02 for i in range(3, 9)})
    world = _World(shares, compile_ok=lambda ids: 1 not in ids, max_measurements=1)
    world.run()
    assert world.search.excluded["compile"] == [1]
    assert world.timed == [[2]]


def test_batch_takes_the_long_tail_together() -> None:
    world = _World({i: 0.05 for i in range(1, 9)}, max_measurements=1)
    world.run()
    # no single candidate holds half of the log-gain: several are batched
    assert len(world.timed[0]) > 1
    assert world.timed[0] == sorted(world.timed[0])


def test_batch_compile_failure_with_batch_members_skips_only_for_this_batch() -> None:
    # 2 and 3 do not compile together, each does alone
    world = _World(
        {1: 0.1, 2: 0.1, 3: 0.1, 4: 0.1},
        compile_ok=lambda ids: not ({2, 3} <= set(ids)),
        max_measurements=1,
    )
    search = world.run()
    assert 2 in world.timed[0] and 3 not in world.timed[0]
    # not excluded: it is back in the pool for the next batch
    assert 3 not in search._dead
    assert search.excluded["compile_with_accepted"] == []


def test_compile_failure_with_the_accepted_set_alone_excludes() -> None:
    # after 1 is accepted, 2 no longer compiles (it did alone in phase 0)
    world = _World({1: 0.6, 2: 0.05}, compile_ok=lambda ids: not ({1, 2} <= set(ids)))
    search = world.run()
    assert search.accepted == [1]
    assert search.excluded["compile_with_accepted"] == [2]
    failing = [e for e in world.reporter.of("compile_check") if not e["ok"]]
    assert failing[-1]["suggestions"] == [1, 2] and failing[-1]["excluded"] == [2]


# -- correctness ---------------------------------------------------------------------------------------------


def test_correctness_failure_of_a_single_candidate_excludes_it() -> None:
    world = _World({1: 0.4, 2: 0.3}, check_ok=lambda ids: 2 not in ids)
    search = world.run()
    assert search.excluded["incorrect"] == [2]
    assert search.accepted == [1]
    failing = [e for e in world.reporter.of("correctness_check") if not e["valid"]]
    assert any(e["suggestions"] == [2] and e["excluded"] == [2] for e in failing)
    assert all(e["correctness_config"] == "tiny" for e in world.reporter.of("correctness_check"))


def test_correctness_bisection_isolates_the_culprit() -> None:
    world = _World({i: 0.05 for i in range(1, 9)}, check_ok=lambda ids: 5 not in ids, max_measurements=1)
    search = world.run()
    assert search.excluded["incorrect"] == [5]
    assert 5 not in world.timed[0]
    assert len(world.timed[0]) > 1
    # bisection costs about 2 log2(n) runs (the culprit may sit in a half of a half)
    assert search.correctness_runs <= 10


def test_interaction_keeps_the_better_half_and_marks_the_other_for_retry() -> None:
    world = _World({1: 0.4, 2: 0.2}, check_ok=lambda ids: not ({1, 2} <= set(ids)))
    search = world.search
    assert search._verify([1, 2]) == [1]
    assert search._retry == {2}
    assert 2 not in search._dead


def test_interaction_excludes_a_candidate_that_fails_a_second_time() -> None:
    world = _World({1: 0.4, 2: 0.2}, check_ok=lambda ids: not ({1, 2} <= set(ids)))
    search = world.search
    search._retry.add(2)
    assert search._verify([1, 2]) == [1]
    assert search.excluded["incorrect"] == [2]


def test_interaction_search_end_to_end_terminates() -> None:
    world = _World({1: 0.4, 2: 0.2, 3: 0.1}, check_ok=lambda ids: not ({1, 2} <= set(ids)))
    search = world.run()
    assert 1 in search.accepted and 2 not in search.accepted
    assert search.stop_reason is not None


def test_bisection_rechecks_the_reduced_union() -> None:
    # 3 is bad alone; 1 and 2 are fine together
    world = _World({1: 0.3, 2: 0.2, 3: 0.1}, check_ok=lambda ids: 3 not in ids)
    search = world.search
    assert search._verify([1, 2, 3]) == [1, 2]
    assert search.excluded["incorrect"] == [3]


def test_correctness_runs_never_reach_debug_stats() -> None:
    world = _World({1: 0.4, 2: 0.3, 3: 0.2}, check_ok=lambda ids: 2 not in ids)
    search = world.run()
    assert search.correctness_runs > 0
    assert len(world.debug_stats) == search.timed_runs == len(world.timed)
    assert [entry[0] for entry in world.debug_stats] == world.timed


# -- timed runs ------------------------------------------------------------------------------------------------


def test_improvement_accepts_and_reports_the_batch() -> None:
    world = _World({1: 0.6, 2: 0.02, 3: 0.02}, max_measurements=1)
    search = world.run()
    assert search.accepted == [1]
    batch = world.reporter.of("ceiling_batch")[0]
    assert batch["batch"] == [1] and batch["base"] == [] and batch["decision"] == "accepted"
    assert batch["measured_gain"] == pytest.approx(1 / 0.9, abs=1e-3)
    assert batch["measured_speedup"] == pytest.approx(1 / 0.9, abs=1e-3)
    assert batch["predicted_speedup"] == pytest.approx(batch["expected_gain"], abs=1e-3)
    assert batch["warning"] is None and batch["suspects"] == []
    assert search.base_runtime == pytest.approx(90.0)


def test_index_of_a_batch_is_the_index_of_its_measurement_event() -> None:
    world = _World({1: 0.4, 2: 0.3, 3: 0.2, 4: 0.1})
    world.run()
    measurements = world.reporter.of("measurement")
    batches = world.reporter.of("ceiling_batch")
    assert batches
    for batch in batches:
        measurement = next(m for m in measurements if m["index"] == batch["index"])
        assert measurement["suggestions"] == sorted(set(batch["base"]) | set(batch["batch"]))
    assert len({b["index"] for b in batches}) == len(batches)
    # the reference measurement of the autotuner is the first one; here the first timed run comes first
    assert batches[0]["index"] == 1


def test_not_improved_single_candidate_is_rejected_and_excluded() -> None:
    world = _World({1: 0.4}, runtime=lambda ids: (100.0, True))
    search = world.run()
    assert search.excluded["ineffective"] == [1]
    assert world.reporter.of("ceiling_batch")[0]["decision"] == "rejected"
    assert search.accepted == []


def test_invalid_on_target_single_candidate_is_excluded() -> None:
    world = _World({1: 0.4}, runtime=lambda ids: (50.0, False))
    search = world.run()
    assert search.excluded["incorrect_on_target"] == [1]
    batch = world.reporter.of("ceiling_batch")[0]
    assert batch["decision"] == "excluded" and batch["measured_speedup"] is None


def test_batch_that_does_not_pay_off_is_split_and_the_halves_run_next() -> None:
    # only 1 helps; the batch [1, 2] with 2 alone useless is... judged as a whole first
    def runtime(ids: Sequence[int]) -> Tuple[float, bool]:
        if len(ids) > 1:
            return 100.0, False  # any combination is invalid on the target
        return 80.0, True

    world = _World({i: 0.05 for i in range(1, 5)}, runtime=runtime, max_measurements=3)
    search = world.run()
    decisions = [b["decision"] for b in world.reporter.of("ceiling_batch")]
    assert decisions[0] == "split"
    # the halves are tried next, ahead of the pool, each as its own timed run
    first, second = world.timed[0], world.timed[1]
    assert len(first) > 1 and set(second) < set(first)
    assert search.timed_runs == 3


def test_split_halves_are_forced_batches_that_take_everything_that_compiles() -> None:
    world = _World({1: 0.1, 2: 0.1, 3: 0.1, 4: 0.1})
    world.search._split([1, 2, 3, 4])
    assert world.search._next_forced() == [1, 2]
    assert world.search._next_forced() == [3, 4]
    assert world.search._next_forced() is None


_WARNING_SHARES = {1: 0.3, 2: 0.05, 3: 0.05, 4: 0.05, 5: 0.05, 6: 0.05}


def _only_member_one_helps(alone: float) -> Callable[[Sequence[int]], Tuple[float, bool]]:
    """Runtime where only suggestion 1 does anything (3 percent), and 1 alone takes ``alone``."""

    def runtime(ids: Sequence[int]) -> Tuple[float, bool]:
        if list(ids) == [1]:
            return alone, True
        return (100.0 / 1.03 if 1 in ids else 100.0), True

    return runtime


def test_accepted_with_warning_names_suspects_and_the_suspect_run_drops_them() -> None:
    # the first batch promises a lot but only member 1 contributes (3 percent, above the noise threshold)
    world = _World(_WARNING_SHARES, runtime=_only_member_one_helps(85.0))
    search = world.run()
    batch = world.reporter.of("ceiling_batch")[0]
    assert batch["decision"] == "accepted_with_warning" and 1 in batch["batch"] and len(batch["batch"]) > 1
    assert batch["gain_share"] is not None and batch["gain_share"] < 0.5
    # the members with an individual gain below the batch's mean (every member but the biggest)
    assert batch["suspects"] == [c for c in batch["batch"] if c != 1]
    assert str(batch["suspects"]) in batch["warning"]
    outcome = world.reporter.of("ceiling_suspects")[0]
    assert outcome["removed"] == batch["suspects"] and outcome["kept_removal"] is True
    assert outcome["runtime"] == 85.0 and outcome["measured_speedup"] == pytest.approx(100 / 85, abs=1e-3)
    assert search.accepted == [1]
    assert search.base_runtime == 85.0
    assert search.warnings


def test_suspects_stay_if_removing_them_is_not_clearly_faster() -> None:
    world = _World(_WARNING_SHARES, runtime=_only_member_one_helps(96.5))  # within the noise threshold
    search = world.run()
    outcome = world.reporter.of("ceiling_suspects")[0]
    assert outcome["kept_removal"] is False
    assert search.accepted == sorted(set(world.reporter.of("ceiling_batch")[0]["batch"]))
    assert search.base_runtime == pytest.approx(100.0 / 1.03)


def test_suspect_run_is_a_timed_run_but_gets_no_batch_event() -> None:
    world = _World(_WARNING_SHARES, runtime=_only_member_one_helps(85.0))
    search = world.run()
    assert world.timed[-1] == [1]
    assert len(world.reporter.of("ceiling_batch")) == search.timed_runs - 1


def test_suspect_run_is_skipped_when_the_budget_cannot_pay_for_it() -> None:
    world = _World(
        _WARNING_SHARES,
        runtime=_only_member_one_helps(85.0),
        budget=100.0,
        timed_cost=30.0,
        estimate=30.0,
    )
    world.run()
    assert any(b["decision"] == "accepted_with_warning" for b in world.reporter.of("ceiling_batch"))
    assert world.reporter.of("ceiling_suspects") == []


# -- stops ------------------------------------------------------------------------------------------------------


def test_headroom_stops_when_the_remaining_pool_cannot_improve_the_ceiling() -> None:
    world = _World({1: 0.004})  # above negligible, below the noise threshold
    search = world.run()
    assert search.stop_reason == "headroom"
    assert world.timed == []
    assert world.reporter.of("ceiling_stop")[0]["reason"] == "headroom"


def test_pool_empty_stop() -> None:
    world = _World({1: 0.4})
    search = world.run()
    assert search.stop_reason == "pool_empty"
    assert search.accepted == [1]


def test_max_measurements_counts_timed_runs_only() -> None:
    world = _World({i: 0.1 for i in range(1, 9)}, max_measurements=2)
    search = world.run()
    assert search.stop_reason == "max_measurements"
    assert search.timed_runs == 2
    assert search.compile_checks > 2 and search.correctness_runs >= 2


def test_budget_stop_needs_room_for_one_more_timed_run_and_nothing_else() -> None:
    world = _World({i: 0.1 for i in range(1, 9)}, budget=100.0, timed_cost=45.0, estimate=45.0)
    search = world.run()
    assert search.stop_reason == "budget"
    # no final re-run to reserve for: the second run starts with 55 s left, a third would have 10 s
    assert search.timed_runs == 2
    assert search.spent_s <= 100.0
    event = world.reporter.of("ceiling_stop")[0]
    assert event["reason"] == "budget" and event["budget_s"] == 100.0 and event["spent_s"] == 90.0
    assert event["complete"] is False


def test_budget_too_small_for_any_run() -> None:
    world = _World({1: 0.4}, budget=20.0, estimate=30.0)
    search = world.run()
    assert search.stop_reason == "budget"
    assert world.timed == []


def test_no_budget_means_unlimited() -> None:
    world = _World({1: 0.4}, budget=None, timed_cost=1e9, estimate=1e9)
    search = world.run()
    assert search.timed_runs == 1


def test_the_search_stops_when_the_budget_is_gone_during_the_compile_checks() -> None:
    world = _World({1: 0.4, 2: 0.3}, budget=10.0, compile_cost=20.0)
    search = world.run()
    assert search.stop_reason == "budget"
    # the first compile check had no estimate and started; the second would have had none left
    assert search.compile_checks == 1 and world.timed == []


def test_stop_event_lists_every_exclusion_reason_and_the_counters() -> None:
    world = _World({1: 0.4, 2: 0.0005})
    world.run()
    event = world.reporter.of("ceiling_stop")[0]
    assert set(event["excluded"]) == set(cgc.EXCLUSION_REASONS)
    assert event["excluded"]["negligible"] == [2]
    assert event["compile_checks"] == world.search.compile_checks
    assert event["correctness_runs"] == world.search.correctness_runs
    assert event["timed_runs"] == 1


def test_keyboard_interrupt_ends_the_search_and_keeps_the_result() -> None:
    world = _World({1: 0.4, 2: 0.3})
    original = world._measure
    calls: List[int] = []

    def interrupting(ids: Sequence[int], slow_cap: Optional[float]) -> Tuple[float, bool]:
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return original(ids, slow_cap)

    world.search.measure_fn = interrupting
    search = world.run()
    assert search.stop_reason == "interrupted"
    assert world.reporter.of("ceiling_stop")[0]["reason"] == "interrupted"


def test_summary_is_json_serializable_and_complete() -> None:
    import json

    world = _World({1: 0.4, 2: 0.3}, check_ok=lambda ids: 2 not in ids)
    search = world.run()
    summary = json.loads(json.dumps(search.summary()))
    assert set(summary) >= {
        "candidates",
        "excluded",
        "accepted",
        "warnings",
        "suspects",
        "budget",
        "stop_reason",
        "compile_checks",
        "correctness_runs",
        "timed_runs",
    }
    assert summary["excluded"]["incorrect"] == [2]
    assert summary["accepted"] == [1]
    assert {c["id"] for c in summary["candidates"]} == {1, 2}


# -- lazy compile checks -----------------------------------------------------------------------------------------


def test_a_candidate_no_batch_considered_is_never_compiled() -> None:
    world = _World({1: 0.6, 2: 0.02, 3: 0.02}, max_measurements=1)
    world.run()
    assert world.timed == [[1]]
    assert world.compiled == [[1]]


def test_a_failure_with_the_batch_that_compiles_alone_blocks_but_does_not_exclude() -> None:
    world = _World(
        {1: 0.1, 2: 0.1, 3: 0.1, 4: 0.1},
        compile_ok=lambda ids: not ({2, 3} <= set(ids)),
        max_measurements=1,
    )
    search = world.run()
    assert [3] in world.compiled  # compiled on top of the (empty) accepted set to tell the two cases apart
    assert 3 not in search._dead
    assert all(not ids for reason, ids in search.excluded.items())
    assert 3 not in world.timed[0]


def test_a_failure_alone_excludes_the_candidate_as_a_compile_failure() -> None:
    world = _World({1: 0.1, 2: 0.1, 3: 0.1, 4: 0.1}, compile_ok=lambda ids: 3 not in ids, max_measurements=1)
    search = world.run()
    assert search.excluded["compile"] == [3]
    assert all(3 not in ids for ids in world.timed)
    events = [e for e in world.reporter.of("compile_check") if not e["ok"]]
    assert events[-1]["suggestions"] == [3] and events[-1]["excluded"] == [3]


def test_a_half_of_a_split_is_compile_checked_before_it_is_run() -> None:
    # the right half {6} of the failed batch was never compiled alone by the batch build ([2] then [2, 6]); it does not
    world = _World(
        {2: 0.3, 6: 0.3},
        compile_ok=lambda ids: list(ids) != [6],
        check_ok=lambda ids: not ({2, 6} <= set(ids)),
    )
    search = world.run()
    assert [6] in world.compiled
    assert [6] not in world.checked and all(6 not in ids for ids in world.timed)
    assert search.excluded["compile"] == [6]


# -- the budget: gates, caps and what a stopped step is ---------------------------------------------------------


def test_a_compile_check_that_does_not_fit_is_not_started() -> None:
    world = _World({1: 0.4, 2: 0.3}, budget=50.0, compile_cost=30.0)
    search = world.run()
    # the first compile has no estimate and runs (30 s); the next one (30 s) does not fit into the 20 s left
    assert search.stop_reason == "budget" and len(world.compiled) == 1 and not search.complete


def test_a_correctness_run_that_does_not_fit_is_not_started() -> None:
    # estimate of the first correctness run: its reference's wall clock (100 s) plus the last compile (1 s)
    world = _World({1: 0.4}, budget=50.0, compile_cost=1.0, correctness_reference_s=100.0)
    search = world.run()
    assert search.stop_reason == "budget"
    assert world.checked == [] and world.timed == []


def test_a_timed_run_that_does_not_fit_is_not_started() -> None:
    world = _World({1: 0.4}, budget=100.0, estimate=150.0)
    search = world.run()
    assert search.stop_reason == "budget" and world.timed == [] and world.checked == []


def test_a_timed_run_needs_only_its_own_estimate_to_fit() -> None:
    world = _World({1: 0.4}, budget=100.0, estimate=100.0)
    world.run()
    assert world.timed == [[1]]


def _raising(exception: BaseException) -> Callable[..., Any]:
    def callback(*_args: Any, **_kwargs: Any) -> Any:
        raise exception

    return callback


def _nothing_decided(search: CeilingSearch) -> None:
    assert all(not ids for ids in search.excluded.values())
    assert search._dead == set()


def test_a_compile_stopped_by_the_budget_is_no_verdict() -> None:
    world = _World({1: 0.4, 2: 0.3})
    world.search.compile_fn = _raising(BudgetExhausted())
    search = world.run()
    assert search.stop_reason == "budget" and not search.complete
    _nothing_decided(search)
    assert search._compile_cache == {} and search.compile_checks == 0
    assert world.reporter.of("compile_check") == []
    assert search.accepted == []


def test_a_correctness_run_stopped_by_the_budget_is_no_verdict() -> None:
    world = _World({1: 0.4, 2: 0.3})
    world.search.check_fn = _raising(BudgetExhausted())
    search = world.run()
    assert search.stop_reason == "budget"
    _nothing_decided(search)
    assert search._check_cache == {} and search.correctness_runs == 0
    assert world.reporter.of("correctness_check") == [] and world.timed == []
    assert search.batches == []


def test_a_timed_run_stopped_by_the_budget_is_no_verdict_and_keeps_the_accepted_set() -> None:
    world = _World({1: 0.9, 2: 0.05})
    original = world.search.measure_fn

    def measure(ids: Sequence[int], slow_cap: Optional[float]) -> Tuple[float, bool]:
        if world.timed:
            raise BudgetExhausted()
        return original(ids, slow_cap)

    world.search.measure_fn = measure
    search = world.run()
    assert search.stop_reason == "budget"
    assert search.accepted == [1] and search.timed_runs == 1
    assert set(search._timed_cache) == {frozenset([1])}
    _nothing_decided(search)
    assert [b.decision for b in search.batches] == ["accepted"]
    assert len(world.debug_stats) == 1  # the interrupted run appended nothing
    assert len(world.reporter.of("ceiling_batch")) == 1
    stop = world.reporter.of("ceiling_stop")[0]
    assert stop["reason"] == "budget" and stop["complete"] is False


def test_a_complete_search_reports_complete() -> None:
    world = _World({1: 0.4})
    search = world.run()
    assert search.complete and world.reporter.of("ceiling_stop")[0]["complete"] is True
    assert search.summary()["budget"]["complete"] is True  # type: ignore[index]


@pytest.mark.parametrize("budget", [20.0, 55.0, 77.0, 100.0, 140.0, 400.0])
def test_when_steps_take_their_estimated_time_the_search_ends_within_the_budget(budget: float) -> None:
    world = _World(
        {i: 0.1 for i in range(1, 9)},
        budget=budget,
        compile_cost=2.0,
        check_cost=3.0,
        timed_cost=20.0,
        estimate=20.0,
        correctness_reference_s=3.0,
    )
    world.search.start = world.clock.now - 10.0  # ten seconds went into the reference runs
    search = world.run()
    assert search.spent_s <= budget
    assert search.stop_reason in ("budget", "headroom", "pool_empty")


# -- the binding to the executor ------------------------------------------------------------------------------------


class _FakeConfiguration:
    """Stands in for CodeConfiguration; records the configuration and repetitions of every operation."""

    log: List[Tuple[str, str, str, int]] = []
    broken_configurations: Set[str] = set()
    deadlines: List[Optional[float]] = []
    # (configuration, timeout, slow cap) of every execution
    limits: List[Tuple[str, Optional[float], Optional[float]]] = []

    # what a run of the tuning configuration costs the runtime of: replaces the default 10 * 0.9 ** n
    runtime_of: Optional[Callable[[List[int]], float]] = None
    exhausted_for: Set[str] = set()

    def __init__(self, owner: str, *_unused: Any) -> None:
        self.budget_exhausted = False
        self.kept_key = None
        self.owner = owner
        self.applied: List[int] = []
        self.root_path = "/fake/" + owner
        self.execution_result: Optional[ExecutionResult] = None
        self.stopped_slow = False

    def _record(self, operation: str, arguments: AutotunerArguments) -> None:
        # the configuration object belongs to the configuration it was made for: every operation must agree
        self.log.append((operation, self.owner, arguments.configuration, arguments.execution_repetitions))

    def create_copy(
        self, arguments: AutotunerArguments, settings: str, get_id: Callable[[], int], _slot: int = 0
    ) -> "_FakeConfiguration":
        self.log.append(
            ("create_copy", arguments.configuration, arguments.configuration, arguments.execution_repetitions)
        )
        return _FakeConfiguration(arguments.configuration)

    def apply_suggestions(self, arguments: AutotunerArguments, ids: List[int]) -> None:
        self._record("apply", arguments)
        self.applied = list(ids)
        return None

    def execute(
        self,
        arguments: AutotunerArguments,
        timeout: Optional[float],
        thread_count: int,
        is_initial: bool = False,
        deadline: Optional[float] = None,
        slow_cap: Optional[float] = None,
    ) -> None:
        self._record("compile" if arguments.compile_only else "execute", arguments)
        self.deadlines.append(deadline)
        if arguments.compile_only:
            self.budget_exhausted = "compile" in self.exhausted_for
            self.execution_result = ExecutionResult(0.0, 0, True, True, compiled_only=True)
            return
        self.limits.append((arguments.configuration, timeout, slow_cap))
        self.stopped_slow = False
        if arguments.configuration in self.broken_configurations:
            self.execution_result = ExecutionResult(0.0, 1, False, False)
            return
        if arguments.configuration in self.exhausted_for:
            # a step stopped by the budget: the result looks like a failed run, and says nothing
            self.budget_exhausted = True
            self.execution_result = ExecutionResult(0.0, 124, False, False)
            return
        runtime = 10.0 * (0.9 ** len(self.applied))
        if self.runtime_of is not None and arguments.configuration == "large":
            runtime = type(self).runtime_of(self.applied)  # type: ignore[misc]
        if arguments.configuration == "tiny":
            runtime /= 100
        if arguments.configuration == "large":
            # what CodeConfiguration does with the limits: the smaller one stops the run (the slow cap on a tie)
            if slow_cap is not None and runtime > slow_cap and (timeout is None or slow_cap <= timeout):
                self.stopped_slow = True
                self.execution_result = ExecutionResult(slow_cap, 124, False, False, wall_clock_runtime=slow_cap)
                return
            if timeout is not None and runtime > timeout:
                self.execution_result = ExecutionResult(timeout, 124, False, False, wall_clock_runtime=timeout)
                return
        self.execution_result = ExecutionResult(runtime, 0, True, True, wall_clock_runtime=runtime)

    def deleteFolder(self) -> None:
        pass


@pytest.fixture
def binding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Dict[str, Any]]:
    _FakeConfiguration.log = []
    _FakeConfiguration.broken_configurations = set()
    _FakeConfiguration.exhausted_for = set()
    _FakeConfiguration.runtime_of = None
    _FakeConfiguration.deadlines = []
    _FakeConfiguration.limits = []
    monkeypatch.chdir(tmp_path)
    search_clock.start()
    # the arguments check for the files of a real project
    monkeypatch.setattr(AutotunerArguments, "_AutotunerArguments__validate", lambda self: None)
    monkeypatch.setattr(AutotunerArguments, "_AutotunerArguments__validate_correctness_config", lambda self, name: None)
    monkeypatch.setattr(executor_module, "CodeConfiguration", _FakeConfiguration)
    monkeypatch.setattr(cgc, "load_detailed_hotspots", lambda _path: [object()])
    shares = {1: 0.5, 2: 0.2, 3: 0.1}
    monkeypatch.setattr(cgc, "build_regions", lambda _dr, _hs, **_kw: _regions(shares))
    monkeypatch.setattr(
        cgc,
        "get_patterns_by_hotspot_type",
        lambda _dr, _hi: {HotspotType.YES: [1, 2], HotspotType.MAYBE: [3], HotspotType.NO: [4]},
    )
    monkeypatch.setattr(cgc, "build_exclusion_map", lambda _dr: {})
    monkeypatch.setattr(cgc, "show_info_stats", lambda _stats, _logger: None)
    reporter = _Recorder()
    set_active_reporter(reporter)
    reference_runtime = 10.0
    reporter.baseline(reference_runtime, True, THREADS)
    reference = _FakeConfiguration("large")
    reference.execution_result = ExecutionResult(reference_runtime, 0, True, True, wall_clock_runtime=reference_runtime)
    yield {"reporter": reporter, "reference": reference, "tmp": tmp_path}
    set_active_reporter(None)


def _arguments(tmp_path: Path, **kwargs: Any) -> AutotunerArguments:
    defaults: Dict[str, Any] = dict(
        log_level="WARNING",
        write_log=False,
        dot_dp_path=str(tmp_path / ".discopop"),
        skip_cleanup=False,
        sanitize=False,
        configuration="large",
        suggestions=None,
        allow_plots=False,
        thread_count=THREADS,
        hotspot_types="yes,maybe,no",
        algorithm=7,
        execution_repetitions=3,
    )
    defaults.update(kwargs)
    return AutotunerArguments(**defaults)


def _run_binding(binding: Dict[str, Any], start_time: Optional[float] = None, **kwargs: Any) -> List[DebugStatEntry]:
    arguments = _arguments(binding["tmp"], **kwargs)
    debug_stats: List[DebugStatEntry] = ProgressList()
    binding["outcome"] = cgc.execute_ceiling_guided_combination(
        object(),  # type: ignore[arg-type]
        {},
        logging.getLogger("test_ceiling"),
        3600,
        binding["reference"],
        arguments,
        30.0,
        debug_stats,
        LocalExecutor(arguments, lambda: 0),
        start_time=start_time,
    )
    return debug_stats


def test_correctness_runs_use_the_replaced_arguments_and_timed_runs_the_original(binding: Dict[str, Any]) -> None:
    debug_stats = _run_binding(binding, correctness_config="tiny")
    log = _FakeConfiguration.log
    # the correctness reference ran first, without suggestions, under the correctness configuration
    assert [entry[0] for entry in log[:3]] == ["create_copy", "execute", "create_copy"]
    assert log[1] == ("execute", "tiny", "tiny", 1)
    for operation, owner, configuration, repetitions in log:
        # a configuration object is never used under the other configuration's arguments
        assert owner == configuration, (operation, owner, configuration)
        if configuration == "tiny":
            assert repetitions == 1
        else:
            assert configuration == "large" and repetitions == 3
    assert {c for _, _, c, _ in log} == {"tiny", "large"}
    # compile checks and correctness runs happened on tiny, the timed runs on large
    assert any(op == "compile" and cfg == "tiny" for op, _, cfg, _ in log)
    assert any(op == "execute" and cfg == "tiny" for op, _, cfg, _ in log)
    assert not any(op == "compile" and cfg == "large" for op, _, cfg, _ in log)
    # only the timed runs are measurements
    reporter = binding["reporter"]
    assert len(debug_stats) == len(reporter.of("measurement"))
    assert debug_stats
    assert all(entry[1] >= 1.0 for entry in debug_stats)  # a tiny runtime (<= 0.1 s) would be a leaked check
    batches = reporter.of("ceiling_batch")
    assert batches and all(any(m["index"] == b["index"] for m in reporter.of("measurement")) for b in batches)
    plan = reporter.of("ceiling_plan")[0]
    assert plan["target_config"] == "large" and plan["correctness_config"] == "tiny"
    assert plan["without_share"] == [4]
    assert [c["id"] for c in plan["candidates"]] == [1, 2, 3]
    assert (binding["tmp"] / ".discopop" / "auto_tuner" / "ceiling_search.json").exists()


def test_without_a_correctness_config_the_tuning_configuration_is_used(binding: Dict[str, Any]) -> None:
    _run_binding(binding)
    log = _FakeConfiguration.log
    assert not any(cfg == "tiny" for _, _, cfg, _ in log)
    # correctness runs still use one repetition, timed runs the given ones
    assert any(op == "execute" and reps == 1 for op, _, _, reps in log)
    assert any(op == "execute" and reps == 3 for op, _, _, reps in log)
    # the reference of the tuner serves as the reference of the correctness runs, too
    assert [op for op, _, _, _ in log[:4]] == ["create_copy", "apply", "compile", "create_copy"]


def test_a_broken_correctness_configuration_stops_before_the_search(binding: Dict[str, Any]) -> None:
    from discopop_library.EmpiricalAutotuning.Autotuner import ReferenceConfigurationFailed

    _FakeConfiguration.broken_configurations = {"tiny"}
    with pytest.raises(ReferenceConfigurationFailed, match="tiny"):
        _run_binding(binding, correctness_config="tiny")
    assert not any(op == "compile" for op, _, _, _ in _FakeConfiguration.log)


def test_missing_hotspot_data_falls_back_to_coordinate_descent(
    binding: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cgc, "load_detailed_hotspots", lambda _path: [])
    called: List[bool] = []
    monkeypatch.setattr(cgc, "execute_coordinate_descent_combination", lambda *a, **k: called.append(True))
    _run_binding(binding)
    assert called == [True]
    plan = binding["reporter"].of("ceiling_plan")[0]
    assert plan["fallback"] and "hotspot" in plan["fallback"]
    assert os.path.exists(binding["tmp"] / ".discopop" / "auto_tuner" / "ceiling_search.json")


def test_no_share_for_any_candidate_falls_back(binding: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cgc, "build_regions", lambda _dr, _hs, **_kw: {i: _region(i, None, 10, 20) for i in (1, 2, 3)})
    called: List[bool] = []
    monkeypatch.setattr(cgc, "execute_coordinate_descent_combination", lambda *a, **k: called.append(True))
    _run_binding(binding)
    assert called == [True]
    assert binding["reporter"].of("ceiling_plan")[0]["fallback"]


def test_iteration_cap_option_reaches_the_regions(binding: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[bool] = []

    def build(_dr: Any, _hs: Any, iteration_cap: bool = True) -> Dict[int, SuggestionRegion]:
        seen.append(iteration_cap)
        return _regions({1: 0.5, 2: 0.2, 3: 0.1})

    monkeypatch.setattr(cgc, "build_regions", build)
    _run_binding(binding)
    _run_binding(binding, iteration_cap=False)
    assert seen == [True, False]


def test_the_ceiling_counts_a_region_nested_through_calls_once() -> None:
    regions = {
        1: SuggestionRegion(1, 1, 10, 50, 0.5, "1:1", frozenset({"1:100"}), 4),
        2: SuggestionRegion(2, 1, 120, 130, 0.3, "1:100"),
    }
    world = _World({}, regions=regions, candidates=[1, 2])
    search = world.search
    # 1 alone caps at 4 iterations: 1 / (0.5 + 0.5 / 4) at 4 threads; 2 adds nothing, it runs inside 1
    assert search._ceiling([1]) == search._ceiling([1, 2]) == 1 / (0.5 + 0.5 * math.ceil(4 / THREADS) / 4)
    assert search._gain_over([1], [2]) == 1.0


def test_hotspot_types_restrict_the_candidates(binding: Dict[str, Any]) -> None:
    _run_binding(binding, hotspot_types="yes")
    plan = binding["reporter"].of("ceiling_plan")[0]
    assert sorted(c["id"] for c in plan["candidates"]) == [1, 2]


# -- memoization -----------------------------------------------------------------------------------------------


def test_split_then_accept_reuses_the_cached_union() -> None:
    # {2, 6} is slower than {} (invalid-free but useless as a pair); 2 alone helps, 6 alone does not
    def runtime(ids: Sequence[int]) -> Tuple[float, bool]:
        if list(ids) == [2]:
            return 80.0, True
        return 100.0, True

    world = _World({2: 0.3, 6: 0.3}, runtime=runtime, noise=0.02)
    search = world.run()
    assert world.timed.count([2, 6]) == 1  # the union is timed once, as the batch
    assert world.timed == [[2, 6], [2]]
    batches = world.reporter.of("ceiling_batch")
    assert [b["decision"] for b in batches] == ["split", "accepted", "rejected"]
    assert [b["cached"] for b in batches] == [False, False, True]
    # the cached event points at the measurement that produced the runtime
    assert batches[2]["index"] == batches[0]["index"]
    assert batches[2]["batch"] == [6] and batches[2]["base"] == [2]
    assert len(world.debug_stats) == 2
    assert search.excluded["ineffective"] == [6]


def test_compile_and_correctness_results_are_cached() -> None:
    world = _World({1: 0.4})
    search = world.search
    assert search._compile([1], [1]) and search._compile([1], [1])
    assert world.compiled == [[1]] and search.compile_checks == 1
    assert len(world.reporter.of("compile_check")) == 1
    assert search._check([1]) and search._check([1])
    assert world.checked == [[1]] and search.correctness_runs == 1
    assert len(world.reporter.of("correctness_check")) == 1


def test_cached_failed_check_still_excludes_a_single_candidate() -> None:
    world = _World({1: 0.4}, check_ok=lambda ids: False)
    search = world.search
    assert not search._check([1])
    search._dead.clear()
    search.excluded["incorrect"].clear()
    assert not search._check([1])
    assert world.checked == [[1]]
    assert search.excluded["incorrect"] == [1]


def test_phase0_compile_is_not_repeated_by_the_batch_build() -> None:
    world = _World({1: 0.6}, max_measurements=1)
    world.run()
    assert world.compiled == [[1]]


def test_cached_batch_does_not_count_towards_max_measurements() -> None:
    def runtime(ids: Sequence[int]) -> Tuple[float, bool]:
        return (80.0, True) if list(ids) == [2] else (100.0, True)

    world = _World({2: 0.3, 6: 0.3}, runtime=runtime, max_measurements=3)
    search = world.run()
    # two real timed runs; the third decision ([6] on top of [2]) is a cache hit and counts as none (limit 3 unreached)
    assert search.timed_runs == 2
    assert search.excluded["ineffective"] == [6]
    assert search.stop_reason == "pool_empty"


def test_suspect_run_uses_the_cache() -> None:
    world = _World(_WARNING_SHARES, runtime=_only_member_one_helps(85.0))
    search = world.search
    search._timed_cache[frozenset([1])] = (85.0, True, 7, False)
    search.accepted = [1, 2, 3]
    search.base_runtime = 100.0 / 1.03
    search.suspects = {2, 3}
    search._suspect_run()
    assert world.timed == [] and search.timed_runs == 0
    assert search.accepted == [1]
    assert world.reporter.of("ceiling_suspects")[0]["kept_removal"] is True


# -- the final selection ---------------------------------------------------------------------------------------


def test_wrapper_returns_the_accepted_set_and_none_on_fallback(
    binding: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = _call_binding(binding)
    assert outcome is not None and set(outcome.accepted) <= {1, 2, 3} and outcome.accepted
    assert outcome.complete and outcome.stop_reason in ("headroom", "pool_empty")
    monkeypatch.setattr(cgc, "load_detailed_hotspots", lambda _path: [])
    monkeypatch.setattr(cgc, "execute_coordinate_descent_combination", lambda *a, **k: None)
    assert _call_binding(binding) is None


def _call_binding(
    binding: Dict[str, Any], start_time: Optional[float] = None, **kwargs: Any
) -> Optional[CeilingOutcome]:
    _run_binding(binding, start_time=start_time, **kwargs)
    outcome = binding["outcome"]
    assert outcome is None or isinstance(outcome, CeilingOutcome)
    return outcome  # type: ignore[no-any-return]


# -- the result is the search's own measurement, no re-run ---------------------------------------------------------


def test_the_result_is_the_accepted_set_with_its_own_measurement_and_is_not_run_again(
    binding: Dict[str, Any],
) -> None:
    debug_stats = _run_binding(binding, correctness_config="tiny")
    outcome = binding["outcome"]
    assert outcome.accepted
    result = outcome.configuration.execution_result
    assert result is not None
    # the runtime of the accepted set as the timed run measured it (the fake: 10 s, 10 percent per suggestion)
    assert result.runtime == pytest.approx(10.0 * 0.9 ** len(outcome.accepted))
    assert [e[1] for e in debug_stats if e[0] == outcome.accepted] == [result.runtime]
    # every execution on the tuning configuration is one of the search's timed runs: nothing was repeated
    executed_on_large = [op for op, _, cfg, _ in _FakeConfiguration.log if op == "execute" and cfg == "large"]
    assert len(executed_on_large) == len(debug_stats)


def test_an_empty_accepted_set_returns_the_reference(binding: Dict[str, Any]) -> None:
    # nothing helps: every suggestion makes the run slower
    _FakeConfiguration.runtime_of = lambda applied: 10.0 * (1.2 ** len(applied))
    _run_binding(binding)
    outcome = binding["outcome"]
    assert outcome.accepted == [] and outcome.configuration is binding["reference"]


# -- the time budget -------------------------------------------------------------------------------------------


def test_the_budget_counts_from_the_start_of_the_tuner_run(binding: Dict[str, Any]) -> None:
    # the reference runs took 100 of the 120 seconds before the search started; one timed run costs 10 (wall clock
    # of the reference, times the three repetitions: 30), which no longer fits
    binding["reference"].execution_result = ExecutionResult(10.0, 0, True, True, wall_clock_runtime=10.0)
    _run_binding(binding, start_time=search_clock.now() - 100.0, time_budget=120)
    outcome = binding["outcome"]
    assert outcome.stop_reason == "budget" and not outcome.complete and outcome.accepted == []
    assert not any(op == "execute" and cfg == "large" for op, _, cfg, _ in _FakeConfiguration.log)
    stop = binding["reporter"].of("ceiling_stop")[0]
    assert stop["reason"] == "budget" and stop["complete"] is False and stop["spent_s"] >= 100.0
    summary = json.loads((binding["tmp"] / ".discopop" / "auto_tuner" / "ceiling_search.json").read_text())
    assert summary["budget"]["given_s"] == 120 and summary["budget"]["complete"] is False
    assert summary["budget"]["spent_s"] >= 100.0


def test_a_budget_used_up_by_the_reference_runs_stops_before_the_search(binding: Dict[str, Any]) -> None:
    _run_binding(binding, start_time=search_clock.now() - 500.0, time_budget=100, correctness_config="tiny")
    outcome = binding["outcome"]
    assert outcome.stop_reason == "budget" and outcome.accepted == []
    assert outcome.configuration is binding["reference"]
    # not even the correctness reference was run
    assert _FakeConfiguration.log == []


def test_the_deadline_is_handed_to_every_step_of_the_search(binding: Dict[str, Any]) -> None:
    # the budget is on the search clock, which a resumed search does not start at 0; the stages get time.time() values
    search_clock.set(500.0)
    _run_binding(binding, start_time=search_clock.now(), time_budget=3600, correctness_config="tiny")
    assert _FakeConfiguration.deadlines
    assert all(d is not None and abs(d - (time.time() + 3600)) < 30 for d in _FakeConfiguration.deadlines)
    _FakeConfiguration.deadlines = []
    _run_binding(binding)  # no budget: no deadline
    assert _FakeConfiguration.deadlines and all(d is None for d in _FakeConfiguration.deadlines)


@pytest.mark.parametrize("step", ["compile", "large"])
def test_a_step_stopped_by_the_budget_is_not_a_verdict(binding: Dict[str, Any], step: str) -> None:
    """A build (compile check) or a timed run killed by the cap: no exclusion, no measurement, the reference stays."""
    _FakeConfiguration.exhausted_for = {step}
    debug_stats = _run_binding(binding, time_budget=3600, correctness_config="tiny")
    outcome = binding["outcome"]
    assert outcome.stop_reason == "budget" and not outcome.complete
    assert outcome.accepted == [] and outcome.configuration is binding["reference"]
    summary = json.loads((binding["tmp"] / ".discopop" / "auto_tuner" / "ceiling_search.json").read_text())
    assert all(ids == [] for reason, ids in summary["excluded"].items() if reason != "negligible")
    assert summary["batches"] == []
    # the killed timed run is not a measurement (and so not a failed candidate)
    assert debug_stats == [] and binding["reporter"].of("measurement") == []


def test_a_correctness_reference_stopped_by_the_budget_stops_the_search_instead_of_failing_it(
    binding: Dict[str, Any],
) -> None:
    _FakeConfiguration.exhausted_for = {"tiny"}
    _run_binding(binding, time_budget=3600, correctness_config="tiny")
    outcome = binding["outcome"]
    assert outcome.stop_reason == "budget" and outcome.accepted == [] and not outcome.complete
    assert not any(op == "compile" for op, _, _, _ in _FakeConfiguration.log)


# -- the fallback --------------------------------------------------------------------------------------------


def test_the_fallback_gets_the_budget_deadline(binding: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cgc, "load_detailed_hotspots", lambda _path: [])
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(cgc, "execute_coordinate_descent_combination", lambda *a, **k: seen.append(k))
    started = search_clock.now()
    _run_binding(binding, start_time=started, time_budget=600)
    assert seen[0]["deadline"] == pytest.approx(started + 600)
    seen.clear()
    _run_binding(binding)
    assert seen[0]["deadline"] is None


# -- the slow cap -------------------------------------------------------------------------------------------------


def test_the_slow_cap_is_derived_from_the_wall_clock_of_the_accepted_set() -> None:
    assert cgc.slow_cap(10.0) == pytest.approx(10.0 * (1 + cgc.SLOW_MARGIN) + cgc.SLOW_SLACK_S)
    world = _World({1: 0.9, 2: 0.05}, max_measurements=2)
    world.run()
    # before anything is accepted: the reference's wall clock (100 s); then the accepted set's (90 s)
    assert world.slow_caps[0] == pytest.approx(cgc.slow_cap(100.0))
    assert world.slow_caps[1] == pytest.approx(cgc.slow_cap(90.0))


def test_without_a_known_wall_clock_there_is_no_slow_cap() -> None:
    world = _World({1: 0.9}, max_measurements=1)
    world.search.wall_clock_fn = None
    world.run()
    assert world.slow_caps == [None]


def test_the_suspect_run_gets_the_slow_cap_of_the_accepted_set() -> None:
    world = _World(_WARNING_SHARES, runtime=_only_member_one_helps(85.0))
    world.run()
    assert world.search.suspect_outcome is not None
    # the suspect run is the last timed run; the accepted set at that point took 100 / 1.03 s
    assert world.slow_caps[-1] == pytest.approx(cgc.slow_cap(100.0 / 1.03))


def _slow_unless_member_one() -> Callable[[Sequence[int]], Tuple[float, bool]]:
    """Suggestion 1 alone takes 50 s (faster than the 100 s reference); every other set 500 s: far over the cap."""

    def runtime(ids: Sequence[int]) -> Tuple[float, bool]:
        return (50.0 if list(ids) == [1] else 500.0), True

    return runtime


def test_a_single_candidate_stopped_by_the_slow_cap_is_ineffective_not_incorrect() -> None:
    world = _World({1: 0.6, 2: 0.3}, runtime=_slow_unless_member_one(), max_measurements=0)
    # [1, 2] together is stopped (split); 1 is accepted (50 s); 2 on top of it is the union that was stopped: too slow
    world.search.candidates = [1, 2]
    search = world.run()
    assert search.accepted == [1]
    assert search.excluded["ineffective"] == [2]
    assert search.excluded["incorrect_on_target"] == []
    slow = [b for b in search.batches if b.stopped_slow]
    assert [b.decision for b in slow] == ["split", "rejected"]
    assert all(b.measured_gain is None for b in slow) and slow[1].batch == [2]
    events = [e for e in world.reporter.of("ceiling_batch") if e.get("stopped_slow")]
    assert len(events) == 2 and all(e["measured_speedup"] is None for e in events)
    assert all("stopped_slow" not in e for e in world.reporter.of("ceiling_batch") if e not in events)


def test_a_batch_stopped_by_the_slow_cap_is_split_like_one_that_did_not_improve() -> None:
    def runtime(ids: Sequence[int]) -> Tuple[float, bool]:
        return (100.0 / 1.2 if ids == [1] else 900.0 if len(ids) > 1 else 100.0), True

    world = _World({i: 0.05 for i in range(1, 5)}, runtime=runtime, max_measurements=3)
    search = world.run()
    first = search.batches[0]
    assert first.stopped_slow and first.decision == "split" and len(first.batch) > 1
    assert world.timed[1] != world.timed[0]  # the halves come next
    assert search.excluded["incorrect_on_target"] == []


def test_a_run_stopped_by_the_slow_cap_is_cached_as_too_slow_and_never_counted_as_a_failure() -> None:
    world = _World({1: 0.6, 2: 0.3}, runtime=_slow_unless_member_one())
    world.search.candidates = [1, 2]
    search = world.run()
    cached = search._timed_cache[frozenset([1, 2])]
    # the lower bound (the cap of the reference, 100 s), valid, and marked
    assert cached[3] is True and cached[1] is True
    assert cached[0] == pytest.approx(cgc.slow_cap(100.0))
    # the union was requested a second time (as [2] on top of the accepted [1]) and reused without a run
    assert search.batches[-1].cached and search.batches[-1].stopped_slow
    assert world.timed.count([1, 2]) == 1
    # not a failure in any statistic
    assert progress_count(world.debug_stats) == (1, 0, 0, 0)
    stopped = [e for e in world.debug_stats if isinstance(e, StoppedSlowEntry)]
    assert len(stopped) == 1 and stopped[0][2] == 0
    measurement = [m for m in world.reporter.of("measurement") if m.get("stopped_slow")]
    assert len(measurement) == 1 and measurement[0]["valid"] is True and measurement[0]["return_code"] == 0
    assert len(world.debug_stats) == len(world.reporter.of("measurement"))


def test_a_suspect_run_stopped_by_the_slow_cap_keeps_the_suspects() -> None:
    def runtime(ids: Sequence[int]) -> Tuple[float, bool]:
        if list(ids) == [1]:
            return 900.0, True  # the run without the suspects is far slower than the accepted set
        return (100.0 / 1.03 if 1 in ids else 100.0), True

    world = _World(_WARNING_SHARES, runtime=runtime)
    world.run()
    outcome = world.search.suspect_outcome
    assert outcome is not None and not outcome.kept_removal and outcome.measured_speedup is None
    assert world.search.accepted != [1]


def test_the_budget_cap_still_wins_over_the_slow_cap() -> None:
    world = _World({1: 0.9, 2: 0.05})
    original = world.search.measure_fn
    seen: List[Optional[float]] = []

    def measure(ids: Sequence[int], slow_cap: Optional[float]) -> Tuple[float, bool]:
        seen.append(slow_cap)
        if len(seen) == 2:
            raise BudgetExhausted()  # the budget cap was the binding one
        return original(ids, slow_cap)

    world.search.measure_fn = measure
    search = world.run()
    assert search.stop_reason == "budget" and len(seen) == 2
    assert search.excluded["ineffective"] == [] and all(not b.stopped_slow for b in search.batches)
    _nothing_decided(search)


def progress_count(entries: List[DebugStatEntry]) -> Tuple[int, int, int, int]:
    from discopop_library.EmpiricalAutotuning.output.progress import count_outcomes

    return count_outcomes(entries)


# the binding: the limits of the execution


def test_the_binding_hands_the_slow_cap_of_the_accepted_set_to_every_timed_run(binding: Dict[str, Any]) -> None:
    _run_binding(binding, correctness_config="tiny")
    large = [(timeout, cap) for configuration, timeout, cap in _FakeConfiguration.limits if configuration == "large"]
    assert large and all(timeout == 30.0 for timeout, _cap in large)  # the normal timeout is untouched
    # reference wall clock 10 s: the first run is capped from it, later ones from the accepted set (10 * 0.9 ** n)
    assert large[0][1] == pytest.approx(cgc.slow_cap(10.0))
    assert all(cap is not None for _t, cap in large)
    # correctness runs have no slow cap
    assert all(cap is None for configuration, _t, cap in _FakeConfiguration.limits if configuration == "tiny")


def test_the_binding_marks_a_run_stopped_by_the_slow_cap(binding: Dict[str, Any]) -> None:
    # every set but the empty one takes 40 s: slower than the 10 s reference, capped after 12 s
    _FakeConfiguration.runtime_of = lambda applied: 40.0
    debug_stats = _run_binding(binding, correctness_config="tiny")
    outcome = binding["outcome"]
    assert outcome.accepted == [] and outcome.configuration is binding["reference"]
    summary = json.loads((binding["tmp"] / ".discopop" / "auto_tuner" / "ceiling_search.json").read_text())
    assert summary["excluded"]["incorrect_on_target"] == []
    assert summary["excluded"]["ineffective"] or any(b["stopped_slow"] for b in summary["batches"])
    assert debug_stats and all(isinstance(e, StoppedSlowEntry) for e in debug_stats)
    assert all(e[2] == 0 and e[1] == pytest.approx(cgc.slow_cap(10.0)) for e in debug_stats)
    events = binding["reporter"].of("measurement")
    assert len(events) == len(debug_stats) and all(e["stopped_slow"] for e in events)
    assert progress_count(debug_stats) == (0, 0, 0, 0)


def test_the_normal_timeout_keeps_its_meaning_when_it_is_the_smaller_limit(binding: Dict[str, Any]) -> None:
    # the reference takes 10 s (slow cap 12 s) but the normal timeout is 5 s: a run of 40 s ends by the timeout
    _FakeConfiguration.runtime_of = lambda applied: 40.0
    arguments = _arguments(binding["tmp"], correctness_config="tiny")
    debug_stats: List[DebugStatEntry] = ProgressList()
    binding["outcome"] = cgc.execute_ceiling_guided_combination(
        object(),  # type: ignore[arg-type]
        {},
        logging.getLogger("test_ceiling"),
        3600,
        binding["reference"],
        arguments,
        5.0,
        debug_stats,
        LocalExecutor(arguments, lambda: 0),
    )
    assert debug_stats and not any(isinstance(e, StoppedSlowEntry) for e in debug_stats)
    assert all(e[2] == 124 and not e[3] for e in debug_stats)  # a failure, as before
    summary = json.loads((binding["tmp"] / ".discopop" / "auto_tuner" / "ceiling_search.json").read_text())
    assert summary["excluded"]["incorrect_on_target"] and not any(b["stopped_slow"] for b in summary["batches"])


def test_measurements_json_marks_a_stopped_run(tmp_path: Path) -> None:
    from discopop_library.EmpiricalAutotuning.Autotuner import write_measurements

    entries: List[DebugStatEntry] = [
        ([1], 5.0, 0, True, True, "", []),
        StoppedSlowEntry(([2], 12.0, 0, True, True, "", [])),  # type: ignore[arg-type]
    ]
    write_measurements(str(tmp_path), entries)
    written = json.loads((tmp_path / "measurements.json").read_text())
    assert "stopped_slow" not in written[0] and written[1]["stopped_slow"] is True and written[1]["runtime"] == 12.0
