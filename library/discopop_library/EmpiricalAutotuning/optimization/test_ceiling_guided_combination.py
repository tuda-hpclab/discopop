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

import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import pytest

from discopop_library.Amdahl.model import SuggestionRegion
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.optimization import ceiling_guided_combination as cgc
from discopop_library.EmpiricalAutotuning.optimization.ceiling_guided_combination import CeilingSearch, CheckResult
from discopop_library.EmpiricalAutotuning.output.progress import (
    DebugStatEntry,
    ProgressList,
    ProgressReporter,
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
    ) -> None:
        self.reporter = _Recorder()
        self.reporter.baseline(reference_runtime, True, THREADS)
        self.clock = _Clock()
        self.debug_stats: List[DebugStatEntry] = []
        self.compiled: List[List[int]] = []
        self.checked: List[List[int]] = []
        self.timed: List[List[int]] = []
        self.timed_cost = timed_cost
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
            reference_runtime=reference_runtime,
            budget=budget,
            clock=self.clock,
            noise_threshold=noise,
            gain_warning_share=warning_share,
            max_measurements=max_measurements,
            cost_estimate_fn=lambda: estimate,
            reporter=self.reporter,
            correctness_config="tiny",
        )

    def _compile(self, ids: Sequence[int]) -> bool:
        self.compiled.append(list(ids))
        return self._compile_ok(ids)

    def _check(self, ids: Sequence[int]) -> CheckResult:
        self.checked.append(list(ids))
        ok = self._check_ok(ids)
        return CheckResult(ok, 0 if ok else 1)

    def _measure(self, ids: Sequence[int]) -> Tuple[float, bool]:
        self.timed.append(list(ids))
        self.clock.now += self.timed_cost
        runtime, valid = self._runtime(ids)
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


def test_phase0_excludes_candidates_that_do_not_compile_alone() -> None:
    world = _World({1: 0.4, 2: 0.3}, compile_ok=lambda ids: 2 not in ids)
    search = world.run()
    assert search.excluded["compile"] == [2]
    first_two = world.reporter.of("compile_check")[:2]
    assert [(e["suggestions"], e["ok"], e["excluded"]) for e in first_two] == [([1], True, []), ([2], False, [2])]
    assert all(2 not in ids for ids in world.timed)


def test_batch_takes_the_best_candidate_alone_when_it_holds_half_the_log_gain() -> None:
    world = _World({1: 0.6, 2: 0.02, 3: 0.02}, max_measurements=1)
    world.run()
    assert world.timed == [[1]]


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


def test_budget_stop_reserves_the_final_rerun() -> None:
    world = _World({i: 0.1 for i in range(1, 9)}, budget=100.0, timed_cost=30.0, estimate=30.0)
    search = world.run()
    assert search.stop_reason == "budget"
    # a timed run starts only if it and the final re-run (30 s each) fit into what is left
    assert search.timed_runs == 2
    assert search.spent_s + 30.0 <= 100.0
    event = world.reporter.of("ceiling_stop")[0]
    assert event["reason"] == "budget" and event["budget_s"] == 100.0 and event["spent_s"] == 60.0


def test_budget_too_small_for_any_run() -> None:
    world = _World({1: 0.4}, budget=50.0, estimate=30.0)
    search = world.run()
    assert search.stop_reason == "budget"
    assert world.timed == []


def test_no_budget_means_unlimited() -> None:
    world = _World({1: 0.4}, budget=None, timed_cost=1e9, estimate=1e9)
    search = world.run()
    assert search.timed_runs == 1


def test_phase0_stops_when_the_budget_is_gone() -> None:
    world = _World({1: 0.4, 2: 0.3}, budget=10.0)

    original = world._compile

    def slow_compile(ids: Sequence[int]) -> bool:
        world.clock.now += 20.0
        return original(ids)

    world.search.compile_fn = slow_compile
    search = world.run()
    assert search.stop_reason == "budget"
    assert search.compile_checks == 1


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

    def interrupting(ids: Sequence[int]) -> Tuple[float, bool]:
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return original(ids)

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


# -- the binding to CodeConfiguration ------------------------------------------------------------------------------


class _FakeConfiguration:
    """Stands in for CodeConfiguration; records the configuration and repetitions of every operation."""

    log: List[Tuple[str, str, str, int]] = []
    broken_configurations: Set[str] = set()

    def __init__(self, owner: str, applied: Optional[List[int]] = None) -> None:
        self.owner = owner
        self.applied: List[int] = applied or []
        self.root_path = "/fake/" + owner
        self.execution_result: Optional[ExecutionResult] = None

    @classmethod
    def reference(cls, arguments: AutotunerArguments, get_id: Callable[[], int]) -> "_FakeConfiguration":
        configuration = cls(arguments.configuration)
        cls.log.append(("reference", configuration.owner, arguments.configuration, arguments.execution_repetitions))
        return configuration

    def _record(self, operation: str, arguments: AutotunerArguments) -> None:
        # the configuration object belongs to the configuration it was made for: every operation must agree
        self.log.append((operation, self.owner, arguments.configuration, arguments.execution_repetitions))

    def create_copy(
        self, arguments: AutotunerArguments, settings: str, get_id: Callable[[], int]
    ) -> "_FakeConfiguration":
        self._record("create_copy", arguments)
        return _FakeConfiguration(arguments.configuration)

    def apply_suggestions(self, arguments: AutotunerArguments, ids: List[int]) -> None:
        self._record("apply", arguments)
        self.applied = list(ids)
        return None

    def compile_only(self, arguments: AutotunerArguments, thread_count: int, is_initial: bool = False) -> bool:
        self._record("compile", arguments)
        return True

    def execute(
        self, arguments: AutotunerArguments, timeout: Optional[float], thread_count: int, is_initial: bool = False
    ) -> None:
        self._record("execute", arguments)
        if arguments.configuration in self.broken_configurations:
            self.execution_result = ExecutionResult(0.0, 1, False, False)
            return
        runtime = 10.0 * (0.9 ** len(self.applied))
        if arguments.configuration == "tiny":
            runtime /= 100
        self.execution_result = ExecutionResult(runtime, 0, True, True, wall_clock_runtime=runtime)

    def deleteFolder(self) -> None:
        pass


@pytest.fixture
def binding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Dict[str, Any]]:
    _FakeConfiguration.log = []
    _FakeConfiguration.broken_configurations = set()
    monkeypatch.chdir(tmp_path)
    # the arguments check for the files of a real project
    monkeypatch.setattr(AutotunerArguments, "_AutotunerArguments__validate", lambda self: None)
    monkeypatch.setattr(AutotunerArguments, "_AutotunerArguments__validate_correctness_config", lambda self, name: None)
    monkeypatch.setattr(cgc, "CodeConfiguration", _FakeConfiguration)
    monkeypatch.setattr(cgc, "load_detailed_hotspots", lambda _path: [object()])
    shares = {1: 0.5, 2: 0.2, 3: 0.1}
    monkeypatch.setattr(cgc, "build_regions", lambda _dr, _hs: _regions(shares))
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


def _run_binding(binding: Dict[str, Any], **kwargs: Any) -> List[DebugStatEntry]:
    arguments = _arguments(binding["tmp"], **kwargs)
    debug_stats: List[DebugStatEntry] = ProgressList()
    ids = iter(range(1, 10_000))
    cgc.execute_ceiling_guided_combination(
        object(),  # type: ignore[arg-type]
        {},
        logging.getLogger("test_ceiling"),
        3600,
        binding["reference"],
        arguments,
        30.0,
        debug_stats,
        lambda: next(ids),
    )
    return debug_stats


def test_correctness_runs_use_the_replaced_arguments_and_timed_runs_the_original(binding: Dict[str, Any]) -> None:
    debug_stats = _run_binding(binding, correctness_config="tiny")
    log = _FakeConfiguration.log
    # the correctness reference ran once under the correctness configuration
    assert ("reference", "tiny", "tiny", 1) in log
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
    assert (binding["tmp"] / "auto_tuner" / "ceiling_search.json").exists()


def test_without_a_correctness_config_the_tuning_configuration_is_used(binding: Dict[str, Any]) -> None:
    _run_binding(binding)
    log = _FakeConfiguration.log
    assert not any(cfg == "tiny" for _, _, cfg, _ in log)
    # correctness runs still use one repetition, timed runs the given ones
    assert any(op == "execute" and reps == 1 for op, _, _, reps in log)
    assert any(op == "execute" and reps == 3 for op, _, _, reps in log)
    assert not any(op == "reference" for op, _, _, _ in log)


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
    assert os.path.exists(binding["tmp"] / "auto_tuner" / "ceiling_search.json")


def test_no_share_for_any_candidate_falls_back(binding: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cgc, "build_regions", lambda _dr, _hs: {i: _region(i, None, 10, 20) for i in (1, 2, 3)})
    called: List[bool] = []
    monkeypatch.setattr(cgc, "execute_coordinate_descent_combination", lambda *a, **k: called.append(True))
    _run_binding(binding)
    assert called == [True]
    assert binding["reporter"].of("ceiling_plan")[0]["fallback"]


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
    search._timed_cache[frozenset([1])] = (85.0, True, 7)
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
    accepted = _call_binding(binding)
    assert accepted is not None and set(accepted) <= {1, 2, 3} and accepted
    monkeypatch.setattr(cgc, "load_detailed_hotspots", lambda _path: [])
    monkeypatch.setattr(cgc, "execute_coordinate_descent_combination", lambda *a, **k: None)
    assert _call_binding(binding) is None


def _call_binding(binding: Dict[str, Any]) -> Optional[List[int]]:
    ids = iter(range(1, 10_000))
    return cgc.execute_ceiling_guided_combination(
        object(),  # type: ignore[arg-type]
        {},
        logging.getLogger("test_ceiling"),
        3600,
        binding["reference"],
        _arguments(binding["tmp"]),
        30.0,
        ProgressList(),
        lambda: next(ids),
    )


def test_selection_is_the_accepted_set_even_if_a_rejected_superset_was_faster() -> None:
    from discopop_library.EmpiricalAutotuning.Autotuner import selection_order

    stats: List[DebugStatEntry] = [
        ([2, 4, 8], 3.386, 0, True, True, "", []),
        ([0, 2, 4, 8], 3.359, 0, True, True, "", []),  # faster, but within the noise threshold
    ]
    assert selection_order(stats, None)[0][0] == [0, 2, 4, 8]  # the generic pick
    chosen = selection_order(stats, [2, 4, 8])
    assert [entry[0] for entry in chosen] == [[2, 4, 8]]
    assert chosen[0][2] == 0 and chosen[0][3] and chosen[0][4]
    # nothing accepted: the reference stays the result
    assert selection_order(stats, []) == []


def test_fallback_keeps_the_generic_selection() -> None:
    from discopop_library.EmpiricalAutotuning.Autotuner import selection_order

    stats: List[DebugStatEntry] = [([1], 5.0, 0, True, True, "", []), ([2], 4.0, 0, True, True, "", [])]
    assert [entry[0] for entry in selection_order(stats, None)] == [[2], [1]]
