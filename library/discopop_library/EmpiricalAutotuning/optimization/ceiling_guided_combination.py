# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Ceiling-guided batch search for parallelization suggestions (``-A 7``).

The other searches time every candidate on the tuning configuration. For a large input that is too expensive, and
timing on a small input misleads: the regions that dominate a large run may not matter on a small one. DiscoPoP
already estimates, for every suggestion, the share of the sequential runtime it parallelizes
(``Amdahl/regions.py``) and, from the shares, the Amdahl ceiling of any set of suggestions (``Amdahl/model.py``).
This search uses the ceilings to decide *what to run*:

* compile checks and correctness runs happen on a cheap configuration (``--correctness-config``, e.g. tiny),
* only combinations that compile, are correct there and promise a gain by their ceiling are timed on the tuning
  configuration (``-c``, e.g. large),
* a time budget (``--time-budget``) is a hard deadline for the whole tuner run, see below.

The search keeps an ``accepted`` set (starting empty) and walks forward. The *marginal gain* of a candidate ``c`` is
``g(c) = C(accepted + c) / C(accepted)`` with ``C`` the Amdahl ceiling at the thread count. Each round ranks the
compatible candidates by ``g``, builds a *batch* of the best ones (compile-checking lazily while it grows, so only
compiling combinations are ever run), checks the batch for correctness on the correctness configuration (bisecting a
failure), and times it once on the tuning configuration. A batch that is faster by the noise threshold is accepted; a
batch that is not is split in halves, which are tried next (a single candidate that does not pay off is excluded). A
batch that realized much less of its promised gain than the ceiling predicted is accepted *with a warning* naming the
members whose individual gain is below the batch's mean (the suspects); at the end one run without the suspects
decides whether they stay.

The search stops when the candidates are used up, when even all of them could no longer improve the ceiling by the
noise threshold ("headroom"), when the budget cannot pay for the next step, or at ``--max-measurements`` timed runs.

Time budget. ``--time-budget`` counts from the start of ``Autotuner.run`` (the reference run on the tuning
configuration and the correctness reference run are charged to it) and everything has to finish or stop within it; the
best result so far is reported if the search was not complete (``search_complete`` / ``stop_reason`` in
``results.json``). There is no final re-run and no reserve: the result is the accepted set *with the measurement the
search made of it*. Two mechanisms keep the deadline:

* gates: before a compile check, a correctness run or a timed run the step's estimate (the last duration of that kind;
  before the first compile check: allowed; the first correctness run: its reference's wall clock plus the last
  compile; a timed run: ``cost_estimate_fn``) has to fit into what is left, else the search stops (``budget``);
* caps: every subprocess of the search gets the time left as its limit (together with its own limit). A step stopped
  by that cap raises :class:`BudgetExhausted`, which ends the search like Ctrl-C does and is **never a verdict**: the
  candidate is not excluded, nothing is cached, no batch is recorded and no measurement is appended.

Limitations, on purpose:

* The share is derived from the *longest* hotspot detection run, i.e. the largest profiled input. It describes the
  tuning configuration only if that configuration was among the hotspot detection inputs and is the largest one. A
  share per configuration is a follow-up.
* The batch rule (stop adding candidates once the batch holds half of the log-gain left in the pool) batches the long
  tail but does not guarantee that a high-impact candidate is timed alone: if the top candidate holds less than half
  of the remaining log-gain, it is batched with the next ones. The split on a failed batch recovers from that, at the
  price of more timed runs.
* ``negligible`` candidates (gain below ``1 + noise / 10``) are judged once, against the empty set. The marginal
  gain of a disjoint region *grows* with the parallel fraction already reached, so a candidate that is negligible
  against the empty set is only dropped, never proven useless; this keeps the pool small.
* Candidates are compiled lazily, when a batch considers them (``accepted + batch + candidate``): a candidate that is
  never considered is never compiled. A candidate that fails with the batch but compiles with the accepted set alone
  is only left out of that batch; one that does not compile with the accepted set is excluded.
* The deadline cannot be guaranteed for the work around the subprocesses (copying and patching a candidate before its
  compile check or run), and a build or run that ignores SIGTERM of ``timeout`` ends later.
* An interaction failure (two halves of a batch are correct alone, not together) is only attributed to the batch
  level: the ``excluded`` list of its ``correctness_check`` events stays empty, a candidate excluded by it because it
  failed a second time appears in ``ceiling_stop`` and ``ceiling_search.json``.

Slow cap. A batch is accepted only if it is faster than the accepted set by the noise threshold, so a timed run that
takes longer than the accepted set's run can never be accepted, and letting it run to the normal timeout
(``2 x`` the reference) wastes budget: on miniFE (large input, 8 threads, 15 min) an accepted set ran 17 s while later
batches ran 67-79 s, about 6 of the 15 minutes. Every timed run (and the suspect run) therefore gets, in addition to
its normal timeout and the budget cap, the limit ``SLOW_MARGIN``: ``wall clock of the accepted set's run (the
reference's for the empty set) * (1 + SLOW_MARGIN) + SLOW_SLACK_S``. It bounds each execution of execute.sh (with
``--execution-repetitions N`` every repetition has this limit, and the accepted set's wall clock is that of one
execution), not the build and not the validation. The wall clock is used, not the runtime of the decision: the
runtime may be read from the program's output (``--execution-time-regex``) and is at most the wall clock, which also
holds start-up and I/O. A run stopped by this cap (and not by the budget cap or the normal timeout) is *too slow*: a
valid run that did not improve. A batch of several is split, a single candidate is excluded as ``ineffective``, never
as ``incorrect_on_target``; the batch record and the ``ceiling_batch`` event carry ``stopped_slow``. Its runtime is
only a lower bound (the elapsed time), so it is cached as such, appended to ``debug_stats`` as a
:class:`~discopop_library.EmpiricalAutotuning.output.progress.StoppedSlowEntry` (return code 0, not counted as valid,
invalid or failed; the ``measurement`` event and ``measurements.json`` carry ``stopped_slow``) and is never a
measurement of the set. The correctness runs are not affected.

Two configurations, one machinery: ``CodeConfiguration`` reads ``arguments.configuration`` everywhere (copies, builds,
kept build trees, the execute script). Compile checks and correctness runs therefore use
``dataclasses.replace(arguments, configuration=<correctness configuration>, execution_repetitions=1)`` and a copy made
with those arguments; timed runs use the original ``arguments`` and a copy made with them. A configuration object is
never applied, compiled or executed under the other configuration's arguments.

The decision logic is :class:`CeilingSearch`, driven through callbacks and a clock, so that it is tested without
building anything (``test_ceiling_guided_combination.py``). :func:`execute_ceiling_guided_combination` binds the
callbacks to ``CodeConfiguration``.
"""

import dataclasses
import json
import math
import os
import time
from dataclasses import dataclass, field
from logging import Logger
from typing import Callable, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple, cast

from discopop_library.Amdahl.model import SuggestionRegion, set_ceiling
from discopop_library.Amdahl.regions import build_regions
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import CodeConfiguration
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.optimization.coordinate_descent_combination import (
    execute_coordinate_descent_combination,
)
from discopop_library.EmpiricalAutotuning.optimization.hotspot_guided_combination import build_exclusion_map
from discopop_library.EmpiricalAutotuning.output.intermediate import show_info_stats
from discopop_library.EmpiricalAutotuning.output.progress import (
    DebugStatEntry,
    ProgressReporter,
    StoppedSlowEntry,
    get_active_reporter,
)
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType, parse_hotspot_types
from discopop_library.HostpotLoader.detailed_hotspot_loader import load_detailed_hotspots
from discopop_library.HostpotLoader.hostpot_loader import AVERAGE_RUNTIME, FILEID, NAME, STARTLINE
from discopop_library.HostpotLoader.utilities import get_patterns_by_hotspot_type
from discopop_library.result_classes.DetectionResult import DetectionResult

# the reasons a candidate is excluded for, in the order they are reported
EXCLUSION_REASONS = (
    "compile",
    "compile_with_accepted",
    "incorrect",
    "incorrect_on_target",
    "ineffective",
    "negligible",
)

# A timed run is stopped once it runs longer than ``wall clock of the accepted set * (1 + SLOW_MARGIN) + SLOW_SLACK_S``.
# The margin and the slack keep a run that is as fast as the accepted set (a set can only be accepted if it is faster
# by the noise threshold) from being stopped by the noise of its wall clock, which includes start-up and I/O; the
# runtime the decision uses may be read from the program's output and is at most the wall clock.
SLOW_MARGIN = 0.1
SLOW_SLACK_S = 1.0


def slow_cap(accepted_wall_clock_s: float) -> float:
    """The limit of one execution of a timed run, from the wall clock of one execution of the accepted set."""
    return accepted_wall_clock_s * (1.0 + SLOW_MARGIN) + SLOW_SLACK_S


STOP_REASONS = ("headroom", "budget", "pool_empty", "max_measurements", "interrupted")

# the stop reasons of a search that did not look at everything it could have
INCOMPLETE_STOP_REASONS = ("budget", "max_measurements", "interrupted")


class BudgetExhausted(Exception):
    """A step was stopped (or not started) because the time budget ran out.

    Raised by the callbacks when the cap the budget put on a subprocess was what ended it. The step has no outcome:
    :class:`CeilingSearch` ends the search without excluding, caching or recording anything for it.
    """


class StoppedSlow(Exception):
    """A timed run was stopped by the slow cap: it is slower than the accepted set (too slow, not incorrect).

    Raised by ``measure_fn`` *after* it appended its one ``debug_stats`` entry. ``lower_bound_s`` is the elapsed time
    when the run was stopped: the run's runtime is at least that.
    """

    def __init__(self, lower_bound_s: float) -> None:
        super().__init__("stopped after " + str(lower_bound_s) + " s: slower than the accepted set")
        self.lower_bound_s = lower_bound_s


@dataclass(frozen=True)
class CheckResult:
    """Outcome of a correctness run on the correctness configuration."""

    valid: bool
    return_code: int = 0
    tsan: bool = True


@dataclass
class BatchRecord:
    """One timed batch, as kept in ``ceiling_search.json``."""

    index: int
    batch: List[int]
    base: List[int]
    expected_gain: Optional[float]
    measured_gain: Optional[float]
    gain_share: Optional[float]
    decision: str
    warning: Optional[str]
    suspects: List[int]
    # the runtime was taken from an earlier timed run of the same set, not measured again
    cached: bool = False
    # the run was stopped by the slow cap: slower than the accepted set, runtime only a lower bound (no measured gain)
    stopped_slow: bool = False


@dataclass
class SuspectOutcome:
    removed: List[int]
    kept_removal: bool
    runtime: float
    measured_speedup: Optional[float]


@dataclass
class CeilingSearch:
    """The decision logic of the ceiling-guided search, free of any build or run.

    Callbacks, all receiving the *complete* sorted suggestion set to apply (``accepted`` plus the batch):

    * ``compile_fn(ids) -> bool``: does the set compile on the correctness configuration?
    * ``check_fn(ids) -> CheckResult``: is it correct there? Must not append to ``debug_stats``: a correctness run's
      runtime on a small input is no measurement.
    * ``measure_fn(ids, slow_cap) -> (runtime, valid)``: time it on the tuning configuration, stopping the execution
      after ``slow_cap`` seconds (None: no such limit). Must append exactly one entry to ``debug_stats``, which emits
      the ``measurement`` event whose index the ``ceiling_batch`` event reports (read from
      ``reporter.measurement_count`` right after the call). A run stopped by ``slow_cap`` raises
      :class:`StoppedSlow` (after appending its entry) instead of returning.
    * ``wall_clock_fn(ids) -> seconds | None``: the wall clock of one execution of the timed set ``ids`` (the
      reference for the empty set), None if unknown; the slow cap derives from it.
    * ``cost_estimate_fn() -> seconds``: the expected cost of one timed run (compile and execute).

    A callback whose step was stopped by the time budget raises :class:`BudgetExhausted` (and records nothing).

    ``clock`` returns seconds; ``start`` is the clock reading the budget counts from (default: the start of
    :meth:`run`), so the caller can charge work done before the search proper (the reference runs).
    ``correctness_reference_s`` is the wall clock of the correctness configuration's reference run, the first
    estimate of a correctness run. ``budget_spent_before`` marks a budget that ran out before the search could start.
    """

    candidates: Sequence[int]
    regions: Dict[int, SuggestionRegion]
    threads: int
    exclusions: Dict[int, Set[int]]
    compile_fn: Callable[[Sequence[int]], bool]
    check_fn: Callable[[Sequence[int]], CheckResult]
    measure_fn: Callable[[Sequence[int], Optional[float]], Tuple[float, bool]]
    reference_runtime: float
    budget: Optional[float]
    clock: Callable[[], float]
    noise_threshold: float
    gain_warning_share: float
    max_measurements: int
    cost_estimate_fn: Callable[[], float]
    reporter: ProgressReporter
    correctness_config: str = ""
    wall_clock_fn: Optional[Callable[[Sequence[int]], Optional[float]]] = None
    start: Optional[float] = None
    correctness_reference_s: float = 0.0
    budget_spent_before: bool = False
    # results / state
    accepted: List[int] = field(default_factory=list)
    base_runtime: float = 0.0
    excluded: Dict[str, List[int]] = field(default_factory=lambda: {reason: [] for reason in EXCLUSION_REASONS})
    warnings: List[str] = field(default_factory=list)
    suspects: Set[int] = field(default_factory=set)
    suspect_outcome: Optional[SuspectOutcome] = None
    batches: List[BatchRecord] = field(default_factory=list)
    stop_reason: Optional[str] = None
    compile_checks: int = 0
    correctness_runs: int = 0
    timed_runs: int = 0
    spent_s: float = 0.0

    def __post_init__(self) -> None:
        self.base_runtime = self.reference_runtime
        self._dead: Set[int] = set()
        # candidates that were returned to the pool once after failing in an interaction: failing again excludes them
        self._retry: Set[int] = set()
        # batches to try next, ahead of the ranked pool: halves of a batch that failed or did not pay off
        self._forced: List[List[int]] = []
        self._start = 0.0
        # the duration of the last compile check and correctness run that were not cache hits: the gates' estimates
        self._last_compile_s: Optional[float] = None
        self._last_check_s: Optional[float] = None
        # Results by the frozenset of the full applied set (accepted + batch). A split whose first half is accepted
        # asks for the union that was already timed (and compiled, and checked): repeating it on the expensive
        # configuration would only produce a second noisy sample of the same thing. A hit calls no callback, counts
        # no run, emits no check event and costs no budget.
        self._compile_cache: Dict[FrozenSet[int], bool] = {}
        self._check_cache: Dict[FrozenSet[int], CheckResult] = {}
        # runtime, valid, index of the measurement event that produced it, stopped by the slow cap (the runtime is
        # then a lower bound)
        self._timed_cache: Dict[FrozenSet[int], Tuple[float, bool, int, bool]] = {}
        # what each candidate promises against the empty set; the ranking of the plan and of phase 0
        self.individual_gain = {c: self._gain_over([], [c]) for c in self.candidates}

    # -- the ceiling ---------------------------------------------------------------

    def _ceiling(self, ids: Sequence[int]) -> float:
        """Amdahl ceiling of a set at the thread count; the empty set has 1, an unknown share counts as none."""
        ceiling = set_ceiling(ids, self.threads, self.regions)
        return 1.0 if ceiling is None else ceiling

    def _gain_over(self, base: Sequence[int], extra: Sequence[int]) -> float:
        """``C(base + extra) / C(base)``: what adding ``extra`` to ``base`` promises."""
        return self._ceiling(sorted(set(base) | set(extra))) / self._ceiling(base)

    def _gain(self, candidates: Sequence[int]) -> float:
        return self._gain_over(self.accepted, candidates)

    # -- compatibility -------------------------------------------------------------

    def _region(self, suggestion_id: int) -> Optional[SuggestionRegion]:
        return self.regions.get(suggestion_id)

    def _compatible_pair(self, a: int, b: int) -> bool:
        """Whether two suggestions may be applied together: not mutually excluded, not nested in each other and not
        alternatives for the same code.

        A nested region (an inner loop of an accepted outer loop) would only add nested parallel regions, and
        ``parallel_fraction`` would hide it by counting it once, so its gain looks like zero but its cost is real.
        """
        if b in self.exclusions.get(a, ()) or a in self.exclusions.get(b, ()):
            return False
        ra, rb = self._region(a), self._region(b)
        if ra is None or rb is None:
            return True
        # nested through calls: one region runs inside a function only the other one calls (LULESH: 781 and 795 run
        # inside 776's loop), the same nested parallel region as an inner loop, just in another function
        if (rb.function is not None and rb.function in ra.exclusive_callees) or (
            ra.function is not None and ra.function in rb.exclusive_callees
        ):
            return False
        if ra.file_id != rb.file_id:
            return True
        if ra.start_line == rb.start_line:
            return False
        a_in_b = rb.start_line <= ra.start_line and ra.end_line <= rb.end_line
        b_in_a = ra.start_line <= rb.start_line and rb.end_line <= ra.end_line
        return not (a_in_b or b_in_a)

    def _compatible(self, candidate: int, members: Sequence[int], blocked: Optional[Set[int]] = None) -> bool:
        """Whether ``candidate`` may join ``members``; ``blocked`` holds candidates that failed to compile with
        the members of the batch being built (valid for this batch only)."""
        if blocked is not None and candidate in blocked:
            return False
        return all(self._compatible_pair(candidate, member) for member in members)

    # -- bookkeeping ---------------------------------------------------------------

    def _elapsed(self) -> float:
        return self.clock() - self._start

    def _remaining(self) -> Optional[float]:
        return None if self.budget is None else self.budget - self._elapsed()

    def _exclude(self, suggestion_id: int, reason: str) -> None:
        if suggestion_id in self._dead:
            return
        self._dead.add(suggestion_id)
        self.excluded[reason].append(suggestion_id)

    def _alive(self, suggestion_id: int) -> bool:
        return suggestion_id not in self._dead and suggestion_id not in self.accepted

    def _ranked(self, ids: Sequence[int]) -> List[int]:
        """Best marginal gain first; ties by suggestion id, so the order never depends on set iteration."""
        return sorted(ids, key=lambda c: (-round(self._gain([c]), 12), c))

    def _pool(self) -> List[int]:
        """The ranked candidates that may still join the accepted set."""
        return self._ranked([c for c in self.candidates if self._alive(c) and self._compatible(c, self.accepted)])

    def _greedy_set(self, pool: Sequence[int]) -> List[int]:
        """The pool made compatible with itself, greedily in rank order."""
        chosen: List[int] = []
        for candidate in pool:
            if self._compatible(candidate, chosen):
                chosen.append(candidate)
        return chosen

    def _max_reached(self) -> bool:
        return self.max_measurements > 0 and self.timed_runs >= self.max_measurements

    def _can_afford_timed_run(self) -> bool:
        """Whether the remaining budget covers one timed run (there is no final re-run to reserve for)."""
        remaining = self._remaining()
        if remaining is None:
            return True
        return remaining >= self.cost_estimate_fn()

    def _require(self, estimate: float) -> None:
        """Stop the search (``budget``) unless a step expected to take ``estimate`` seconds fits into the budget."""
        remaining = self._remaining()
        if remaining is not None and (remaining <= 0 or remaining < estimate):
            raise BudgetExhausted()

    def _check_estimate(self) -> float:
        if self._last_check_s is not None:
            return self._last_check_s
        return self.correctness_reference_s + (self._last_compile_s or 0.0)

    @property
    def complete(self) -> bool:
        """Whether the search ended because there was nothing left to look at (not by a limit or an interrupt)."""
        return (self.stop_reason or "pool_empty") not in INCOMPLETE_STOP_REASONS

    def _slow_cap(self) -> Optional[float]:
        """The limit of one execution of a timed run: from the wall clock of the accepted set (see :func:`slow_cap`)."""
        if self.wall_clock_fn is None:
            return None
        wall_clock = self.wall_clock_fn(list(self.accepted))
        if wall_clock is None or wall_clock <= 0:
            return None
        return slow_cap(wall_clock)

    def _measure(self, applied: Sequence[int]) -> Tuple[float, bool, int, bool]:
        """Run ``measure_fn``: (runtime, valid, index of the measurement event, stopped by the slow cap)."""
        try:
            runtime, valid = self.measure_fn(applied, self._slow_cap())
            slow = False
        except StoppedSlow as stopped:
            runtime, valid, slow = stopped.lower_bound_s, True, True
        self.timed_runs += 1
        return runtime, valid, self.reporter.measurement_count, slow

    def _runtime_improves(self, runtime: float, base_runtime: float) -> bool:
        return runtime > 0 and base_runtime > 0 and base_runtime / runtime >= 1.0 + self.noise_threshold

    # -- the search ----------------------------------------------------------------

    def run(self) -> None:
        self._start = self.clock() if self.start is None else self.start
        try:
            remaining = self._remaining()
            if self.budget_spent_before or (remaining is not None and remaining <= 0):
                self.stop_reason = "budget"
            else:
                self._phase0()
                self._main_loop()
                self._suspect_run()
        except BudgetExhausted:
            # the interrupted step has no outcome: nothing was excluded, cached or recorded for it
            self.stop_reason = "budget"
        except KeyboardInterrupt:
            self.stop_reason = "interrupted"
        self.spent_s = self._elapsed()
        self.reporter.ceiling_stop(
            self.stop_reason or "pool_empty",
            self.spent_s,
            self.budget,
            self.compile_checks,
            self.correctness_runs,
            self.timed_runs,
            self.excluded,
            self.complete,
        )

    def _phase0(self) -> None:
        """Drop negligible candidates. Nothing is compiled here: batches compile lazily."""
        threshold = 1.0 + self.noise_threshold / 10.0
        for candidate in self._ranked_at_start():
            if self.individual_gain[candidate] <= threshold:
                self._exclude(candidate, "negligible")

    def _ranked_at_start(self) -> List[int]:
        return sorted(self.candidates, key=lambda c: (-round(self.individual_gain[c], 12), c))

    def plan(self) -> List[Dict[str, object]]:
        """The candidates for the ``ceiling_plan`` event: id, runtime share, individual gain; best gain first."""
        return [
            {
                "id": c,
                "share": self._share(c),
                "gain": round(self.individual_gain[c], 4),
            }
            for c in self._ranked_at_start()
        ]

    def _share(self, suggestion_id: int) -> Optional[float]:
        region = self.regions.get(suggestion_id)
        return None if region is None or region.time_share is None else round(region.time_share, 4)

    def _compile(self, ids: Sequence[int], excluded: Optional[List[int]] = None) -> bool:
        key = frozenset(ids)
        if key in self._compile_cache:
            return self._compile_cache[key]
        # before the first compile there is no estimate: allowed as long as any budget is left
        self._require(self._last_compile_s or 0.0)
        started = self.clock()
        ok = self.compile_fn(sorted(ids))
        self._last_compile_s = self.clock() - started
        self._compile_cache[key] = ok
        self.compile_checks += 1
        # the exclusion is decided by the caller, after the event: report it by name here
        self.reporter.compile_check(sorted(ids), ok, self.clock() - started, [] if ok else (excluded or []))
        return ok

    def _main_loop(self) -> None:
        while True:
            if self._max_reached():
                self.stop_reason = "max_measurements"
                return
            if not self._can_afford_timed_run():
                self.stop_reason = "budget"
                return
            forced = self._next_forced()
            if forced is not None:
                batch = self._build_batch(forced, None)
            else:
                pool = self._pool()
                if not pool:
                    self.stop_reason = "pool_empty"
                    return
                pool_gain = self._gain(self._greedy_set(pool))
                if pool_gain < 1.0 + self.noise_threshold:
                    self.stop_reason = "headroom"
                    return
                batch = self._build_batch(pool, pool_gain)
            if not batch:
                continue
            verified = self._verify(batch)
            if not verified:
                continue
            self._time_batch(verified)
            if self.stop_reason is not None:
                return

    def _next_forced(self) -> Optional[List[int]]:
        """The next forced batch (a half of a failed batch) with its members that are still candidates, ranked."""
        while self._forced:
            members = [c for c in self._forced.pop(0) if self._alive(c) and self._compatible(c, self.accepted)]
            if members:
                return self._ranked(members)
        return None

    def _build_batch(self, pool: Sequence[int], pool_gain: Optional[float]) -> List[int]:
        """Grow a batch from the ranked pool, compiling ``accepted + batch + candidate`` when a candidate is considered.

        A candidate that does not compile together with the batch is compiled with the accepted set alone: if that
        fails it is excluded (``compile`` when nothing is accepted yet, else ``compile_with_accepted``), if not it is
        left out of this batch only. A free batch ends once it holds half of the log-gain left in the pool, but has at
        least one member; a forced batch takes everything that compiles. Candidates after the end of the batch are
        never compiled.
        """
        batch: List[int] = []
        blocked: Set[int] = set()
        target = None if pool_gain is None else 0.5 * math.log(pool_gain)
        reason = "compile_with_accepted" if self.accepted else "compile"
        for candidate in pool:
            if not self._alive(candidate) or not self._compatible(candidate, self.accepted + batch, blocked):
                continue
            # with an empty batch this is the compile of the candidate on the accepted set: its failure decides
            if self._compile(self.accepted + batch + [candidate], None if batch else [candidate]):
                batch.append(candidate)
                if target is not None and math.log(self._gain(batch)) >= target:
                    break
            elif self._compile(self.accepted + [candidate], [candidate]):
                # compiles on the accepted set, not with this batch: an interaction, kept for a later batch
                blocked.add(candidate)
            else:
                self._exclude(candidate, reason)
                if target is not None:
                    # The target was half of the pool's log-gain *including* this candidate. Compiles are lazy now, so
                    # the candidates that do not build are only found here; keeping the stale target would grow the
                    # batch until it matches a gain that is no longer available (on adi: three non-compiling
                    # candidates of 36% share each made one batch of every remaining candidate).
                    alive = [c for c in pool if self._alive(c)]
                    target = 0.5 * math.log(self._gain(self._greedy_set(alive))) if alive else 0.0
                    if batch and math.log(self._gain(batch)) >= target:
                        break
        return batch

    # -- correctness -----------------------------------------------------------------

    def _check(self, batch: Sequence[int]) -> bool:
        """One correctness run of ``accepted + batch``; a single candidate that fails with the accepted set is
        excluded (and named in the event)."""
        applied = sorted(set(self.accepted) | set(batch))
        excluded = list(batch) if len(batch) == 1 else []
        cached = self._check_cache.get(frozenset(applied))
        if cached is not None:
            result = cached
        else:
            # only sets that compile are run (a half of a split was not necessarily compiled yet; usually a cache hit)
            if not self._compile(applied, excluded):
                for suggestion_id in excluded:
                    self._exclude(suggestion_id, "compile_with_accepted" if self.accepted else "compile")
                return False
            self._require(self._check_estimate())
            started = self.clock()
            result = self.check_fn(applied)
            self._last_check_s = self.clock() - started
            self._check_cache[frozenset(applied)] = result
            self.correctness_runs += 1
            self.reporter.correctness_check(
                applied,
                self.correctness_config,
                result.valid,
                result.return_code,
                result.tsan,
                self.clock() - started,
                excluded if not result.valid else [],
            )
        excluded = excluded if not result.valid else []
        for suggestion_id in excluded:
            self._exclude(suggestion_id, "incorrect")
        return result.valid

    def _verify(self, batch: List[int]) -> List[int]:
        """The part of ``batch`` that is correct together with the accepted set (empty if none)."""
        if self._check(batch):
            return batch
        return self._bisect(batch)

    def _bisect(self, batch: List[int]) -> List[int]:
        """``batch`` failed as a whole: find what is correct in it.

        Both halves are verified (recursively). If their correct parts are correct together, that is the result. If
        they fail together although each passes alone (an interaction), the half with the larger gain is kept and
        the other goes back to the pool with a retry mark; a candidate that is sent back a second time is excluded,
        so an interaction cannot loop forever.
        """
        if len(batch) == 1:
            return []  # excluded by the check of the single candidate
        middle = len(batch) // 2
        left, right = batch[:middle], batch[middle:]
        verified_left = self._verify(left)
        verified_right = self._verify(right)
        if not verified_left:
            return verified_right
        if not verified_right:
            return verified_left
        combined = verified_left + verified_right
        if len(combined) < len(batch) and self._check(combined):
            return combined
        # both parts are correct alone but not together (the unreduced case was the failure itself)
        if self._gain(verified_left) >= self._gain(verified_right):
            kept, returned = verified_left, verified_right
        else:
            kept, returned = verified_right, verified_left
        for suggestion_id in returned:
            if suggestion_id in self._retry:
                self._exclude(suggestion_id, "incorrect")
            else:
                self._retry.add(suggestion_id)
        return kept

    # -- timing ----------------------------------------------------------------------

    def _time_batch(self, batch: List[int]) -> None:
        """Time ``accepted + batch`` on the tuning configuration and decide about the batch."""
        base = list(self.accepted)
        applied = sorted(set(base) | set(batch))
        cached_run = self._timed_cache.get(frozenset(applied))
        if cached_run is None:
            if self._max_reached():
                self.stop_reason = "max_measurements"
                return
            if not self._can_afford_timed_run():
                self.stop_reason = "budget"
                return
        expected = self._gain(batch)
        speedup_before = self._speedup(self.base_runtime)
        if cached_run is not None:
            runtime, valid, index, slow = cached_run
        else:
            runtime, valid, index, slow = self._measure(applied)
            self._timed_cache[frozenset(applied)] = (runtime, valid, index, slow)

        measured_gain: Optional[float] = None
        measured_speedup: Optional[float] = None
        # a run stopped by the slow cap has only a lower bound of its runtime: no measured gain
        if valid and not slow and runtime > 0 and self.base_runtime > 0:
            measured_gain = self.base_runtime / runtime
            measured_speedup = self._speedup(runtime)
        gain_share: Optional[float] = None
        warning: Optional[str] = None
        suspects: List[int] = []
        decision: str
        if not valid:
            if len(batch) == 1:
                self._exclude(batch[0], "incorrect_on_target")
                decision = "excluded"
            else:
                self._split(batch)
                decision = "split"
        elif not slow and self._runtime_improves(runtime, self.base_runtime):
            assert measured_gain is not None
            if expected > 1.0:
                gain_share = (measured_gain - 1.0) / (expected - 1.0)
            decision = "accepted"
            if len(batch) > 1 and gain_share is not None and gain_share < self.gain_warning_share:
                suspects = self._suspects_of(batch)
                warning = (
                    "batch "
                    + str(batch)
                    + " realized "
                    + str(round(gain_share, 2))
                    + " of the gain its ceiling promised ("
                    + str(round(measured_gain, 3))
                    + "x instead of "
                    + str(round(expected, 3))
                    + "x); suspects: "
                    + (str(suspects) if suspects else "none")
                )
                self.warnings.append(warning)
                self.suspects.update(suspects)
                decision = "accepted_with_warning"
            self.accepted = sorted(set(self.accepted) | set(batch))
            self.base_runtime = runtime
        else:
            if len(batch) == 1:
                self._exclude(batch[0], "ineffective")
                decision = "rejected"
            else:
                self._split(batch)
                decision = "split"

        predicted = None if speedup_before is None else speedup_before * expected
        self.reporter.ceiling_batch(
            index,
            batch,
            base,
            expected,
            measured_gain,
            gain_share,
            predicted,
            measured_speedup,
            decision,
            warning,
            suspects,
            cached=cached_run is not None,
            stopped_slow=slow,
        )
        self.batches.append(
            BatchRecord(
                index,
                list(batch),
                base,
                expected,
                measured_gain,
                gain_share,
                decision,
                warning,
                suspects,
                cached_run is not None,
                slow,
            )
        )

    def _speedup(self, runtime: float) -> Optional[float]:
        if self.reference_runtime <= 0 or runtime <= 0:
            return None
        return self.reference_runtime / runtime

    def _split(self, batch: Sequence[int]) -> None:
        """Try both halves of a batch next, the better ranked one first."""
        middle = len(batch) // 2
        self._forced[:0] = [list(batch[:middle]), list(batch[middle:])]

    def _suspects_of(self, batch: Sequence[int]) -> List[int]:
        """The members whose own gain is below the mean of the batch: where a disappointing batch most likely
        carries dead weight."""
        gains = {c: self._gain([c]) for c in batch}
        mean = sum(gains.values()) / len(gains)
        return sorted(c for c, gain in gains.items() if gain < mean)

    def _suspect_run(self) -> None:
        """One timed run of the accepted set without the suspects; they leave if that is clearly faster."""
        suspects = [c for c in self.accepted if c in self.suspects]
        rest = [c for c in self.accepted if c not in self.suspects]
        if not suspects or not rest or self.stop_reason == "interrupted":
            return
        cached_run = self._timed_cache.get(frozenset(rest))
        if cached_run is not None:
            runtime, valid, _index, slow = cached_run
        else:
            if self._max_reached() or not self._can_afford_timed_run():
                return
            if not self._compile(sorted(rest)):
                return  # a set that does not compile is not run; the suspects stay
            runtime, valid, index, slow = self._measure(sorted(rest))
            self._timed_cache[frozenset(rest)] = (runtime, valid, index, slow)
        # too slow: the suspects stay, and the runtime is only a lower bound, so no speedup is reported
        removed = valid and not slow and self._runtime_improves(runtime, self.base_runtime)
        speedup = self._speedup(runtime) if valid and not slow else None
        self.suspect_outcome = SuspectOutcome(suspects, removed, runtime, speedup)
        self.reporter.ceiling_suspects(suspects, removed, runtime, speedup)
        if removed:
            self.accepted = sorted(rest)
            self.base_runtime = runtime

    # -- result ----------------------------------------------------------------------

    def summary(self) -> Dict[str, object]:
        """The content of ``ceiling_search.json``."""
        return {
            "candidates": [entry for entry in sorted(self.plan(), key=lambda e: cast(int, e["id"]))],
            "excluded": {reason: sorted(ids) for reason, ids in self.excluded.items()},
            "accepted": sorted(self.accepted),
            "warnings": list(self.warnings),
            "suspects": (
                None
                if self.suspect_outcome is None
                else {
                    "removed": self.suspect_outcome.removed,
                    "kept_removal": self.suspect_outcome.kept_removal,
                    "runtime": self.suspect_outcome.runtime,
                    "measured_speedup": self.suspect_outcome.measured_speedup,
                }
            ),
            "budget": {"given_s": self.budget, "spent_s": round(self.spent_s, 2), "complete": self.complete},
            "stop_reason": self.stop_reason,
            "compile_checks": self.compile_checks,
            "correctness_runs": self.correctness_runs,
            "timed_runs": self.timed_runs,
            "batches": [dataclasses.asdict(record) for record in self.batches],
        }


# -- the binding to CodeConfiguration --------------------------------------------------


def _is_valid(result: ExecutionResult) -> bool:
    return result.return_code == 0 and result.result_valid and result.thread_sanitizer


@dataclass
class CeilingOutcome:
    """What the search hands to ``Autotuner.run``: the accepted set and the configuration it was measured in.

    ``configuration`` carries the search's own measurement of the set (``execution_result``); the reference
    configuration for the empty set. ``complete`` is False if a limit (budget, ``--max-measurements``) or an
    interrupt ended the search, i.e. the set is the best found so far.
    """

    accepted: List[int]
    configuration: CodeConfiguration
    stop_reason: str
    complete: bool
    budget_s: Optional[float]


def execute_ceiling_guided_combination(
    detection_result: DetectionResult,
    hotspot_information: Dict[HotspotType, List[Tuple[FILEID, STARTLINE, HotspotNodeType, NAME, AVERAGE_RUNTIME]]],
    logger: Logger,
    time_limit_s: int,
    reference_configuration: CodeConfiguration,
    arguments: AutotunerArguments,
    timeout_after: float,
    debug_stats: List[DebugStatEntry],
    get_unique_configuration_id: Callable[[], int],
    start_time: Optional[float] = None,
) -> Optional[CeilingOutcome]:
    """Run the search; returns the accepted set with its measurement, or None if it handed over to coordinate
    descent (or did not start).

    ``start_time`` is when the tuner run began (``time.time()``; default: now): the time budget counts from it. The
    result is used by ``Autotuner.run`` as it is, without a re-run.
    """
    logger.info("Executing ceiling-guided batch search.")
    run_start = time.time() if start_time is None else start_time
    reporter = get_active_reporter() or ProgressReporter(arguments.configuration)
    budget = arguments.time_budget if arguments.time_budget > 0 else None
    deadline = None if budget is None else run_start + budget
    correctness_config = arguments.correctness_config or arguments.configuration
    if arguments.correctness_config is None:
        logger.warning(
            "No --correctness-config given: compile checks and correctness runs use "
            + arguments.configuration
            + ", so the search saves no time on them."
        )

    try:
        considered_types = parse_hotspot_types(arguments.hotspot_types)
    except ValueError as error:
        logger.error("Could not parse --hotspot-types '" + arguments.hotspot_types + "': " + str(error))
        return None

    # -- candidates: the applicable suggestions of the considered hotspot types ---------
    by_type = get_patterns_by_hotspot_type(detection_result, hotspot_information)
    candidate_ids = sorted({s for hotspot_type in considered_types for s in by_type.get(hotspot_type, [])})
    hotspot_regions = load_detailed_hotspots(arguments.dot_dp_path)
    regions = (
        build_regions(detection_result, hotspot_regions, iteration_cap=arguments.iteration_cap)
        if hotspot_regions
        else {}
    )
    with_share = [c for c in candidate_ids if c in regions and regions[c].time_share is not None]
    without_share = [c for c in candidate_ids if c not in with_share]
    exclusions = build_exclusion_map(detection_result)

    auto_tuner_dir = os.path.join(os.getcwd(), "auto_tuner")
    result_path = os.path.join(auto_tuner_dir, "ceiling_search.json")

    fallback_reason: Optional[str] = None
    if not hotspot_regions:
        fallback_reason = "no hotspot detection results were found"
    elif not with_share:
        fallback_reason = "no suggestion has a known share of the runtime"
    if fallback_reason is not None:
        logger.warning(
            "The ceiling-guided search requires hotspot detection results, but "
            + fallback_reason
            + ". Falling back to coordinate descent (-A 5); the result is NOT produced by -A 7."
        )
        reporter.ceiling_plan(
            arguments.configuration,
            correctness_config,
            arguments.thread_count,
            [],
            without_share,
            budget,
            fallback_reason,
        )
        _write_result(result_path, {"fallback": fallback_reason})
        execute_coordinate_descent_combination(
            detection_result,
            hotspot_information,
            logger,
            time_limit_s,
            reference_configuration,
            arguments,
            timeout_after,
            debug_stats,
            get_unique_configuration_id,
            deadline=deadline,
        )
        return None

    # -- the two configurations ----------------------------------------------------------
    # Everything on the correctness configuration runs with its own arguments (see the module docstring).
    correctness_arguments = dataclasses.replace(arguments, configuration=correctness_config, execution_repetitions=1)
    budget_spent_before = False
    try:
        correctness_reference, correctness_timeout, correctness_reference_s = _correctness_reference(
            arguments, correctness_arguments, reference_configuration, get_unique_configuration_id, deadline
        )
    except BudgetExhausted:
        # the budget ran out before the search could start: it will report the reference as the result
        budget_spent_before = True
        correctness_reference, correctness_timeout, correctness_reference_s = reference_configuration, 3.0, 0.0
    # every configuration the search timed, by the set that was applied: the result keeps its own measurement
    timed_configurations: Dict[FrozenSet[int], CodeConfiguration] = {}

    def prepare(
        base_configuration: CodeConfiguration, args: AutotunerArguments, ids: Sequence[int]
    ) -> Optional[CodeConfiguration]:
        """A fresh copy with ``ids`` applied, or None (and the copy removed) if they do not apply."""
        copy = base_configuration.create_copy(args, "par_settings.json", get_unique_configuration_id)
        application = copy.apply_suggestions(args, list(ids))
        if application is not None and application.failure:
            logger.info("Could not apply suggestions " + str(list(ids)) + ". " + application.summary())
            if not args.skip_cleanup:
                copy.deleteFolder()
            return None
        return copy

    def time_left() -> Optional[float]:
        return None if deadline is None else deadline - time.time()

    # durations of the compile checks (copy, patch, build): the overhead estimate of a timed run before the first one
    compile_durations: List[float] = []

    def compile_fn(ids: Sequence[int]) -> bool:
        started = time.time()
        copy = prepare(correctness_reference, correctness_arguments, ids)
        if copy is None:
            return False
        try:
            # the time left caps the build; a build stopped by it is no compile failure
            cap = time_left()
            if cap is not None and cap <= 0:
                raise BudgetExhausted()
            compiled = copy.compile_only(correctness_arguments, arguments.thread_count, compile_timeout=cap)
            if not compiled and copy.budget_exhausted:
                raise BudgetExhausted()
            compile_durations.append(time.time() - started)
            return compiled
        finally:
            if not correctness_arguments.skip_cleanup:
                copy.deleteFolder()

    def check_fn(ids: Sequence[int]) -> CheckResult:
        copy = prepare(correctness_reference, correctness_arguments, ids)
        if copy is None:
            return CheckResult(False, 1, False)
        try:
            copy.execute(
                correctness_arguments,
                timeout=correctness_timeout,
                thread_count=arguments.thread_count,
                deadline=deadline,
            )
        finally:
            if not correctness_arguments.skip_cleanup:
                copy.deleteFolder()
        if copy.budget_exhausted:
            # stopped by the budget (build, run or validation): neither incorrect nor correct
            raise BudgetExhausted()
        result = cast(ExecutionResult, copy.execution_result)
        return CheckResult(_is_valid(result), result.return_code, result.thread_sanitizer)

    reference_result = cast(ExecutionResult, reference_configuration.execution_result)
    repetitions = max(1, arguments.execution_repetitions)

    def wall_clock_of(ids: Sequence[int]) -> Optional[float]:
        """Wall clock of one execution of the timed set (the reference for the empty set): the slow cap's basis."""
        timed = timed_configurations.get(frozenset(ids)) if ids else reference_configuration
        result = None if timed is None else timed.execution_result
        return None if result is None else result.wall_clock_runtime

    # what a timed run costs beyond its executions, from the last one (compile, validation). Before the first one the
    # last compile check stands in: counting the build as free let a run start that the budget then had to kill (adi,
    # 30 s budget: 4.5 s left for a 4.4 s run plus its build).
    overhead: List[float] = []

    def cost_estimate() -> float:
        if overhead:
            beyond_executions = overhead[-1]
        else:
            beyond_executions = compile_durations[-1] if compile_durations else 0.0
        return reference_result.wall_clock_runtime * repetitions + beyond_executions

    def measure_fn(ids: Sequence[int], slow_cap_s: Optional[float]) -> Tuple[float, bool]:
        started = time.time()
        copy = reference_configuration.create_copy(arguments, "par_settings.json", get_unique_configuration_id)
        application = copy.apply_suggestions(arguments, list(ids))
        if application is not None and application.failure:
            logger.info("Could not apply suggestions " + str(list(ids)) + ". " + application.summary())
            debug_stats.append((list(ids), 0.0, 1, False, False, copy.root_path, application.unapplied_ids))
            if not arguments.skip_cleanup:
                copy.deleteFolder()
            return 0.0, False
        copy.execute(
            arguments,
            timeout=timeout_after,
            thread_count=arguments.thread_count,
            deadline=deadline,
            slow_cap=slow_cap_s,
        )
        if not arguments.skip_cleanup:
            copy.deleteFolder()
        if copy.budget_exhausted:
            # stopped by the budget: not a measurement, so nothing is appended to debug_stats
            raise BudgetExhausted()
        result = cast(ExecutionResult, copy.execution_result)
        if copy.stopped_slow:
            # slower than the accepted set: no measurement of the set (so not kept as a timed configuration), but the
            # one entry every timed run appends, marked so that nothing counts it as valid, invalid or failed
            elapsed = max(result.wall_clock_runtime, slow_cap_s or 0.0)
            debug_stats.append(
                StoppedSlowEntry(
                    (list(ids), elapsed, 0, True, True, copy.root_path, result.failed_suggestions)  # type: ignore[arg-type]
                )
            )
            overhead.append(max(0.0, time.time() - started - elapsed))
            raise StoppedSlow(elapsed)
        timed_configurations[frozenset(ids)] = copy
        debug_stats.append(
            (
                list(ids),
                result.runtime,
                result.return_code,
                result.result_valid,
                result.thread_sanitizer,
                copy.root_path,
                result.failed_suggestions,
            )
        )
        overhead.append(max(0.0, time.time() - started - result.wall_clock_runtime * repetitions))
        return result.runtime, _is_valid(result)

    search = CeilingSearch(
        candidates=with_share,
        regions=regions,
        threads=arguments.thread_count,
        exclusions=exclusions,
        compile_fn=compile_fn,
        check_fn=check_fn,
        measure_fn=measure_fn,
        wall_clock_fn=wall_clock_of,
        reference_runtime=reference_result.runtime,
        budget=budget,
        clock=time.time,
        noise_threshold=arguments.noise_threshold,
        gain_warning_share=arguments.gain_warning_share,
        max_measurements=arguments.max_measurements,
        cost_estimate_fn=cost_estimate,
        reporter=reporter,
        correctness_config=correctness_config,
        start=run_start,
        correctness_reference_s=correctness_reference_s,
        budget_spent_before=budget_spent_before,
    )
    reporter.ceiling_plan(
        arguments.configuration, correctness_config, arguments.thread_count, search.plan(), without_share, budget
    )
    if without_share:
        logger.info("Suggestions without a known runtime share are not tried: " + str(without_share))
    logger.info("Press CTRL+C to stop the search.")
    search.run()

    logger.info(
        "Ceiling-guided search stopped ("
        + str(search.stop_reason)
        + ") after "
        + str(search.timed_runs)
        + " timed run(s), "
        + str(search.correctness_runs)
        + " correctness run(s) and "
        + str(search.compile_checks)
        + " compile check(s). Accepted: "
        + str(search.accepted)
    )
    for warning in search.warnings:
        logger.warning(warning)
    stop_reason = search.stop_reason or "pool_empty"
    if not search.complete:
        logger.warning(
            "Search stopped by "
            + {
                "budget": "the time budget",
                "max_measurements": "the limit of --max-measurements",
                "interrupted": "an interrupt",
            }[stop_reason]
            + "; reporting the best result so far: "
            + str(search.accepted)
        )
    _write_result(result_path, search.summary())
    show_info_stats(debug_stats, logger)
    accepted = list(search.accepted)
    configuration = reference_configuration if not accepted else timed_configurations.get(frozenset(accepted))
    if configuration is None:
        raise RuntimeError("The accepted set " + str(accepted) + " was never timed; this is a bug of the search.")
    return CeilingOutcome(accepted, configuration, stop_reason, search.complete, budget)


def _write_result(path: str, content: Dict[str, object]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w+") as f:
        json.dump(content, f, sort_keys=True, indent=4)


def _correctness_reference(
    arguments: AutotunerArguments,
    correctness_arguments: AutotunerArguments,
    reference_configuration: CodeConfiguration,
    get_unique_configuration_id: Callable[[], int],
    deadline: Optional[float] = None,
) -> Tuple[CodeConfiguration, float, float]:
    """The reference configuration of the correctness configuration, the timeout of its runs and its wall clock.

    Run once without suggestions (with the correctness configuration's own arguments) to verify that the
    configuration works at all, and to scale the timeout of the correctness runs from it: ``max(3, 2 * wall clock)``.
    With the tuning configuration as correctness configuration the existing reference serves. The run is capped by
    ``deadline`` (absolute ``time.time()``); a run stopped by it raises :class:`BudgetExhausted`.
    """
    from discopop_library.EmpiricalAutotuning.Autotuner import ReferenceConfigurationFailed, reference_failure_reason

    if correctness_arguments.configuration == arguments.configuration:
        reference_result = cast(ExecutionResult, reference_configuration.execution_result)
        return (
            reference_configuration,
            max(3.0, reference_result.wall_clock_runtime * 2),
            reference_result.wall_clock_runtime,
        )

    if deadline is not None and deadline - time.time() <= 0:
        raise BudgetExhausted()
    reference = CodeConfiguration.reference(correctness_arguments, get_unique_configuration_id)
    reference.execute(
        correctness_arguments,
        timeout=None,
        thread_count=correctness_arguments.thread_count,
        is_initial=True,
        deadline=deadline,
    )
    if not correctness_arguments.skip_cleanup:
        reference.deleteFolder()
    if reference.budget_exhausted:
        raise BudgetExhausted()
    result = cast(ExecutionResult, reference.execution_result)
    failure = reference_failure_reason(result)
    if failure is not None:
        raise ReferenceConfigurationFailed(
            "The correctness configuration "
            + correctness_arguments.configuration
            + " cannot be used for the ceiling-guided search: "
            + failure
            + ". Nothing was searched; fix it or choose another --correctness-config."
        )
    return reference, max(3.0, result.wall_clock_runtime * 2), result.wall_clock_runtime
