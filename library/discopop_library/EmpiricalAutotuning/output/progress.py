# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Structured progress channel for the empirical autotuner.

The autotuner emits one JSON object per search event via :class:`ProgressReporter`.
Each event is both

* printed to **stdout**, prefixed with :data:`PROGRESS_PREFIX`, so a consumer that
  already streams the autotuner's stdout (e.g. the Project Manager GUI) can update
  a live plot without extra IPC, and
* appended to a **``progress.jsonl``** file (one object per line) so the run can be
  re-visualized afterwards without re-running.

Event kinds (field ``event``):

* ``baseline``    -- the untuned reference measurement (``par_settings.json``).
* ``measurement`` -- one measured configuration, in search order. Carries
  ``application_failed`` / ``failed_suggestions`` when the configuration's patches
  could not be applied, in which case no runtime was measured at all.
* ``generation``  -- one evolutionary generation summary (evolutionary only).
* ``result``      -- the final best configuration + run statistics.
* ``stage_started`` / ``job_state`` / ``stage_finished`` -- the stages of the search and the states of their jobs, see
  :mod:`discopop_library.EmpiricalAutotuning.executor`. A job is identified by the number of its ``stage`` and its
  position ``job`` in the list ``jobs`` of ``stage_started``; it is waiting until its first ``job_state``. States:
  ``preparing``, ``building``, ``waiting`` (built, until no other candidate is built or run; --local-workers only),
  ``running``, ``validating``, then one of ``valid``, ``built`` (--compile-only), ``invalid``, ``failed``,
  ``not_applied``. ``t`` is the time in seconds since the start of the tuner.

The ceiling-guided search (``-A 7``) adds ``ceiling_plan``, ``compile_check``, ``correctness_check``, ``ceiling_batch``,
``ceiling_suspects`` and ``ceiling_stop`` (see optimization/ceiling_guided_combination.py). Only the timed runs on the
tuning configuration are ``measurement`` events; the compile and correctness checks run on another, smaller
configuration and are no speedups, so they get events of their own. A ``ceiling_batch`` names its timed run by the
``index`` of the ``measurement`` event of that run.

``measurement`` and ``result`` events additionally carry the Amdahl bound of their
suggestion set once :meth:`ProgressReporter.set_regions` was given the suggestions'
runtime shares: ``parallel_fraction``, ``amdahl_ceiling`` (at the baseline's thread count)
and ``amdahl_limit`` (unlimited threads). All three are null when unknown, and the
bounds hold relative to the unsuggested reference run, which is what ``speedup`` is
relative to as well.

The reference for speedups is the *full-parallel* reference configuration, so
``speedup = reference_runtime / runtime`` is a speedup relative to full
parallelization, not to sequential execution.

``ProgressList`` is a drop-in replacement for the ``debug_stats`` list used
throughout the optimization algorithms: appending an entry additionally emits a
``measurement`` event via the process-global active reporter. This keeps the
step-based algorithms (greedy, coordinate descent, linear, measure-only, single
combination) unchanged -- they already append every measured configuration to
``debug_stats``.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from discopop_library.Amdahl.model import (
    SuggestionRegion,
    finite_or_none,
    kept_region_records,
    parallel_fraction,
    set_ceiling,
    set_limit,
)
from discopop_library.EmpiricalAutotuning import search_clock
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.Types import SUGGESTION_ID
from discopop_library.StatusReporting.console import supports_redrawing

PROGRESS_PREFIX = "@@AT_PROGRESS "

# The entry tuple stored in ``debug_stats``:
# (applied_suggestions, runtime, return_code, result_valid, thread_sanitizer, path,
#  failed_suggestions)
# ``failed_suggestions`` holds the requested suggestions that never reached the code.
# A non-empty list means the entry is NOT a measurement of the suggestions it is
# labelled with -- the configuration was not run at all -- so it must be reported and
# counted separately from a parallel run that merely achieved no speedup.
DebugStatEntry = Tuple[List[SUGGESTION_ID], float, int, bool, bool, str, List[SUGGESTION_ID]]


class StoppedSlowEntry(DebugStatEntry):  # type: ignore[misc,valid-type]
    """A ``debug_stats`` entry of a timed run that the ``-A 7`` search stopped because it was slower than the accepted
    set (the slow cap, see ``ceiling_guided_combination``).

    Still the ordinary 7-tuple, so everything that reads entries keeps working: ``runtime`` is the elapsed time when
    the run was stopped (a lower bound of its runtime), the return code is 0 and the run counts as valid in the
    tuple. The *type* is the marker: the ``measurement`` event carries ``stopped_slow``, ``measurements.json`` writes
    ``"stopped_slow": true``, and ``count_outcomes`` leaves it out (it is neither valid, invalid nor failed: a run
    that is too slow is a decision of the search, not an outcome). It is not a measurement of its set, so no
    selection of a fastest entry may consider it (``-A 7`` reports its accepted set and does not select one).
    """


class ProgressReporter:
    """Emits autotuner search events to stdout and to ``progress.jsonl``."""

    def __init__(self, configuration: str, jsonl_path: Optional[str] = None) -> None:
        self.configuration = configuration
        self.reference_runtime: Optional[float] = None
        self._index = 0
        self.thread_count: Optional[int] = None
        self._regions: Optional[Dict[int, SuggestionRegion]] = None
        self._fh = open(jsonl_path, "w") if jsonl_path is not None else None

    # -- emission ----------------------------------------------------------------

    def _emit(self, obj: Dict[str, Any]) -> None:
        obj.setdefault("config", self.configuration)
        line = json.dumps(obj, sort_keys=True)
        # for a program that reads the output (the GUI); on an interactive console the lines would tear the progress
        # bars apart, and the stages are printed as text
        if not supports_redrawing(sys.stdout):
            print(PROGRESS_PREFIX + line, flush=True)
        if self._fh is not None:
            self._fh.write(line + "\n")
            self._fh.flush()

    def _speedup(self, runtime: float) -> Optional[float]:
        # A reference of 0.0 is not a fast baseline, it is the absence of one (no run
        # was measured, e.g. --compile-only). Dividing by it would report every
        # candidate as infinitely slower than a baseline that never happened.
        if self.reference_runtime is None or self.reference_runtime <= 0 or runtime <= 0:
            return None
        return round(self.reference_runtime / runtime, 4)

    @property
    def measurement_count(self) -> int:
        """Number of ``measurement`` events so far, i.e. the ``index`` of the latest one (0 before the first).

        A search that reports on a measurement it just appended to ``debug_stats`` (``ceiling_batch``) reads the
        index here instead of counting on its own, so the two can never drift apart.
        """
        return self._index

    def set_regions(self, regions: Optional[Dict[int, SuggestionRegion]]) -> None:
        """Provide the suggestions' runtime shares so events can carry Amdahl bounds."""
        self._regions = regions

    def amdahl_bounds(self, suggestions: List[SUGGESTION_ID]) -> Dict[str, Any]:
        """Parallel fraction, ceiling at the baseline's thread count and limit of a set of suggestions, with nesting
        and the iteration cap (see :mod:`discopop_library.Amdahl.model`); null where unknown."""
        if self._regions is None or self.thread_count is None:
            return {"parallel_fraction": None, "amdahl_ceiling": None, "amdahl_limit": None}
        ids = [int(s) for s in suggestions]
        return {
            "parallel_fraction": finite_or_none(parallel_fraction(ids, self._regions)),
            "amdahl_ceiling": finite_or_none(set_ceiling(ids, self.thread_count, self._regions)),
            "amdahl_limit": finite_or_none(set_limit(ids, self._regions)),
        }

    def amdahl_regions(self, suggestions: List[SUGGESTION_ID]) -> Optional[List[Dict[str, Any]]]:
        """``[{"share", "iterations"}]`` of the regions of the set that count (after nesting), None if unknown."""
        if self._regions is None:
            return None
        return kept_region_records([int(s) for s in suggestions], self._regions)

    # -- events ------------------------------------------------------------------

    def baseline(self, runtime: float, valid: bool, thread_count: int) -> None:
        self.reference_runtime = runtime
        self.thread_count = int(thread_count)
        self._emit(
            {
                "event": "baseline",
                "runtime": round(runtime, 4),
                "valid": bool(valid),
                "thread_count": int(thread_count),
            }
        )

    def measurement(
        self,
        suggestions: List[SUGGESTION_ID],
        runtime: float,
        return_code: int,
        valid: bool,
        tsan: bool,
        generation: Optional[int] = None,
        failed_suggestions: Optional[List[SUGGESTION_ID]] = None,
        stopped_slow: bool = False,
    ) -> None:
        """One timed configuration. ``stopped_slow``: the run was stopped for being slower than the accepted set, so
        ``runtime`` is a lower bound and ``speedup`` an upper bound (the event says ``"stopped_slow": true``; the key
        is absent otherwise)."""
        self._index += 1
        application_failed = bool(failed_suggestions)
        obj: Dict[str, Any] = {
            "event": "measurement",
            "index": self._index,
            "suggestions": [int(s) for s in suggestions],
            "runtime": round(runtime, 4),
            "return_code": int(return_code),
            "valid": bool(valid),
            "tsan": bool(tsan),
            # no runtime was measured for a configuration whose patches did not apply
            "speedup": None if application_failed else self._speedup(runtime),
            "application_failed": application_failed,
            "failed_suggestions": [int(s) for s in (failed_suggestions or [])],
        }
        if stopped_slow:
            obj["stopped_slow"] = True
        obj.update(self.amdahl_bounds(suggestions))
        if generation is not None:
            obj["generation"] = int(generation)
        self._emit(obj)

    def scaling(self, threads: int, execution: ExecutionResult) -> None:
        """The given suggestions were run with another number of threads than the one of the search."""
        self._emit(
            {
                "event": "scaling",
                "threads": threads,
                "runtime": round(execution.runtime, 4),
                "return_code": int(execution.return_code),
                "valid": bool(execution.result_valid),
                "tsan": bool(execution.thread_sanitizer),
                "application_failed": execution.application_failed,
            }
        )

    def _elapsed(self) -> float:
        return round(search_clock.elapsed(), 3)

    def stage_started(self, stage: int, name: str, jobs: List[Dict[str, Any]]) -> None:
        """A stage is entered. ``jobs``: ``kind`` and ``suggestions`` of each job, and the ``configuration`` and
        ``settings`` it uses if they are not those of the search."""
        self._emit(
            {
                "event": "stage_started",
                "stage": stage,
                "name": name,
                "jobs": jobs,
                "t": self._elapsed(),
            }
        )

    def job_state(
        self,
        stage: int,
        job: int,
        state: str,
        execution: Optional[ExecutionResult] = None,
        comparable: bool = True,
        host: Optional[str] = None,
    ) -> None:
        """A job entered ``state``. ``execution``: its result, if it has ended. ``comparable``: it ran what the
        reference ran, so its runtime gives a speedup (not on another configuration or with instrumentation).
        ``host``: the computer that executed it, if it was another one."""
        obj: Dict[str, Any] = {
            "event": "job_state",
            "stage": stage,
            "job": job,
            "state": state,
            "t": self._elapsed(),
        }
        if host is not None:
            obj["host"] = host
        if execution is not None and state != "lost":
            measured = not (execution.application_failed or execution.compilation_failed or execution.compiled_only)
            obj["return_code"] = int(execution.return_code)
            obj["compilation_failed"] = execution.compilation_failed
            obj["runtime"] = round(execution.runtime, 4) if measured else None
            obj["speedup"] = self._speedup(execution.runtime) if measured and comparable else None
        self._emit(obj)

    def packages(self, stage: int, phase: str, running: int, waiting: int, reason: str) -> None:
        """Slurm runs and queues this many packages of the stage. ``phase``: "build" or "run"."""
        self._emit(
            {"event": "packages", "stage": stage, "phase": phase, "running": running, "waiting": waiting}
            | ({"reason": reason} if reason else {})
        )

    def stage_finished(self, stage: int, cancelled: bool) -> None:
        """All jobs of the stage have ended, or it was ended early (``cancelled``)."""
        self._emit({"event": "stage_finished", "stage": stage, "cancelled": cancelled, "t": self._elapsed()})

    def generation(
        self,
        generation: int,
        max_fitness: float,
        avg_fitness: float,
        threshold: float,
        evaluated: int,
        generation_avg_fitness: Optional[float] = None,
    ) -> None:
        """Summarize one evolutionary generation.

        ``avg_fitness`` is the average over the surviving population, whereas
        ``generation_avg_fitness`` averages only the individuals actually measured
        in this generation -- i.e. exactly those reported as ``measurement`` events
        carrying this ``generation``, so it is directly comparable to the scattered
        points in the GUI plot.
        """
        obj: Dict[str, Any] = {
            "event": "generation",
            "generation": int(generation),
            "max_fitness": round(max_fitness, 4),
            "avg_fitness": round(avg_fitness, 4),
            "threshold": round(threshold, 4),
            "evaluated": int(evaluated),
        }
        if generation_avg_fitness is not None:
            obj["generation_avg_fitness"] = round(generation_avg_fitness, 4)
        self._emit(obj)

    def result(
        self,
        suggestions: List[SUGGESTION_ID],
        speedup: float,
        efficiency: float,
        runtime: float,
        valid_count: int,
        invalid_count: int,
        failed_count: int,
        optimization_time_s: float,
        not_applied_count: int = 0,
    ) -> None:
        obj = self.amdahl_bounds(suggestions)
        self._emit(
            {
                **obj,
                "event": "result",
                "not_applied_count": int(not_applied_count),
                "suggestions": [int(s) for s in suggestions],
                "speedup": round(speedup, 4),
                "efficiency": round(efficiency, 4),
                "runtime": round(runtime, 4),
                "valid_count": int(valid_count),
                "invalid_count": int(invalid_count),
                "failed_count": int(failed_count),
                "evaluated": self._index,
                "optimization_time_s": round(optimization_time_s, 2),
            }
        )

    def compile_summary(
        self,
        built: List[List[SUGGESTION_ID]],
        failed: List[List[SUGGESTION_ID]],
        not_applied: List[List[SUGGESTION_ID]],
        optimization_time_s: float,
    ) -> None:
        """Final event of a --compile-only run.

        Deliberately not a ``result`` event: that one carries a speedup and names a
        best configuration, and a compile-only run has measured neither. Consumers can
        tell the two modes apart by the event name alone.
        """
        self._emit(
            {
                "event": "compile_summary",
                "built": [[int(s) for s in entry] for entry in built],
                "failed": [[int(s) for s in entry] for entry in failed],
                "not_applied": [[int(s) for s in entry] for entry in not_applied],
                "built_count": len(built),
                "failed_count": len(failed),
                "not_applied_count": len(not_applied),
                "evaluated": self._index,
                "optimization_time_s": round(optimization_time_s, 2),
            }
        )

    # -- ceiling-guided search (-A 7) ------------------------------------------------

    def ceiling_plan(
        self,
        target_config: str,
        correctness_config: str,
        threads: int,
        candidates: List[Dict[str, Any]],
        without_share: List[SUGGESTION_ID],
        budget_s: Optional[float],
        fallback: Optional[str] = None,
    ) -> None:
        """The ranked candidates (``id``, ``share``, ``gain``) of the search, before anything is run.

        ``fallback`` names the reason the search was replaced by another algorithm; the event is emitted then too, so
        a consumer can tell why no ``ceiling_*`` event follows.
        """
        self._emit(
            {
                "event": "ceiling_plan",
                "target_config": target_config,
                "correctness_config": correctness_config,
                "threads": int(threads),
                "candidates": candidates,
                "without_share": [int(s) for s in without_share],
                "budget_s": None if budget_s is None else round(budget_s, 2),
                "fallback": fallback,
            }
        )

    def compile_check(
        self, suggestions: List[SUGGESTION_ID], ok: bool, seconds: float, excluded: List[SUGGESTION_ID]
    ) -> None:
        self._emit(
            {
                "event": "compile_check",
                "suggestions": [int(s) for s in suggestions],
                "ok": bool(ok),
                "seconds": round(seconds, 3),
                "excluded": [int(s) for s in excluded],
            }
        )

    def correctness_check(
        self,
        suggestions: List[SUGGESTION_ID],
        correctness_config: str,
        valid: bool,
        return_code: int,
        tsan: bool,
        seconds: float,
        excluded: List[SUGGESTION_ID],
    ) -> None:
        self._emit(
            {
                "event": "correctness_check",
                "suggestions": [int(s) for s in suggestions],
                "correctness_config": correctness_config,
                "valid": bool(valid),
                "return_code": int(return_code),
                "tsan": bool(tsan),
                "seconds": round(seconds, 3),
                "excluded": [int(s) for s in excluded],
            }
        )

    def ceiling_batch(
        self,
        index: int,
        batch: List[SUGGESTION_ID],
        base: List[SUGGESTION_ID],
        expected_gain: Optional[float],
        measured_gain: Optional[float],
        gain_share: Optional[float],
        predicted_speedup: Optional[float],
        measured_speedup: Optional[float],
        decision: str,
        warning: Optional[str],
        suspects: List[SUGGESTION_ID],
        cached: bool = False,
        stopped_slow: bool = False,
    ) -> None:
        """One timed batch; ``index`` is the ``index`` of the ``measurement`` event of its run.

        ``cached`` is true when the set had been timed before (a split whose first half was accepted asks for the
        union that was measured as the batch itself): no new measurement was made and ``index`` names the earlier
        one that produced the runtime.

        ``stopped_slow`` is true when the run was stopped for being slower than the accepted set: the batch has no
        measured gain (its runtime is only a lower bound) and counts as one that did not improve. The key is absent
        otherwise.
        """
        self._emit(
            {
                "event": "ceiling_batch",
                "index": int(index),
                "batch": [int(s) for s in batch],
                "base": [int(s) for s in base],
                "expected_gain": _rounded(expected_gain),
                "measured_gain": _rounded(measured_gain),
                "gain_share": _rounded(gain_share),
                "predicted_speedup": _rounded(predicted_speedup),
                "measured_speedup": _rounded(measured_speedup),
                "decision": decision,
                "warning": warning,
                "suspects": [int(s) for s in suspects],
                "cached": bool(cached),
                **({"stopped_slow": True} if stopped_slow else {}),
            }
        )

    def ceiling_suspects(
        self, removed: List[SUGGESTION_ID], kept_removal: bool, runtime: float, measured_speedup: Optional[float]
    ) -> None:
        self._emit(
            {
                "event": "ceiling_suspects",
                "removed": [int(s) for s in removed],
                "kept_removal": bool(kept_removal),
                "runtime": round(runtime, 4),
                "measured_speedup": _rounded(measured_speedup),
            }
        )

    def ceiling_stop(
        self,
        reason: str,
        spent_s: float,
        budget_s: Optional[float],
        compile_checks: int,
        correctness_runs: int,
        timed_runs: int,
        excluded: Dict[str, List[SUGGESTION_ID]],
        complete: Optional[bool] = None,
    ) -> None:
        """The end of the search. ``complete`` is False when a limit or an interrupt stopped it (the result is the
        best found so far); absent from the event when the caller does not say (older streams)."""
        self._emit(
            {
                "event": "ceiling_stop",
                "reason": reason,
                "spent_s": round(spent_s, 2),
                "budget_s": None if budget_s is None else round(budget_s, 2),
                "compile_checks": int(compile_checks),
                "correctness_runs": int(correctness_runs),
                "timed_runs": int(timed_runs),
                "excluded": {reason_name: [int(s) for s in ids] for reason_name, ids in excluded.items()},
                **({} if complete is None else {"complete": bool(complete)}),
            }
        )

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def _rounded(value: Optional[float]) -> Optional[float]:
    """``value`` rounded for the event, None (unknown) and non-finite values as null (not valid JSON)."""
    return finite_or_none(value)


# -- process-global active reporter ---------------------------------------------
# The evolutionary algorithm measures configurations via its ``fitness_cache``
# rather than ``debug_stats``, so it reaches the reporter through this handle
# instead of a threaded parameter. The autotuner runs as a single process per
# invocation, so a module global is safe here.

_ACTIVE_REPORTER: Optional[ProgressReporter] = None


def set_active_reporter(reporter: Optional[ProgressReporter]) -> None:
    global _ACTIVE_REPORTER
    _ACTIVE_REPORTER = reporter


def get_active_reporter() -> Optional[ProgressReporter]:
    return _ACTIVE_REPORTER


def report_connection(cluster: str, connected: bool) -> None:
    """The search pauses, as the connection to the cluster is lost, or it goes on. Not part of ``progress.jsonl``: it
    says nothing about a run that has ended. It may happen before there is a reporter."""
    if not supports_redrawing(sys.stdout):
        event = {"event": "connection", "cluster": cluster, "connected": connected}
        print(PROGRESS_PREFIX + json.dumps(event, sort_keys=True), flush=True)


class ProgressList(List[DebugStatEntry]):
    """A ``debug_stats`` list that emits a ``measurement`` event on append.

    Behaves exactly like a plain list otherwise; when no reporter is active
    (e.g. in unit tests), ``append`` is a normal list append.
    """

    def append(self, entry: DebugStatEntry) -> None:
        super().append(entry)
        reporter = get_active_reporter()
        if reporter is not None:
            suggestions, runtime, return_code, valid, tsan, _path = entry[:6]
            # tolerate entries without the failed-suggestions element (older callers)
            failed_suggestions = list(entry[6]) if len(entry) > 6 else []
            reporter.measurement(
                suggestions,
                runtime,
                return_code,
                valid,
                tsan,
                failed_suggestions=failed_suggestions,
                stopped_slow=isinstance(entry, StoppedSlowEntry),
            )


def count_outcomes(debug_stats: List[DebugStatEntry]) -> Tuple[int, int, int, int]:
    """Return (valid, invalid, failed, not_applied) counts over configurations.

    * not_applied -- the requested patches did not apply, so nothing was measured
    * failed      -- non-zero return code (compilation/execution error or timeout)
    * invalid     -- ran (return code 0) but the result or thread-sanitizer check failed
    * valid       -- ran and passed both validity and thread-sanitizer checks

    A run the ``-A 7`` search stopped as too slow (:class:`StoppedSlowEntry`) is none of these and not counted.
    """
    valid = invalid = failed = not_applied = 0
    for entry in debug_stats:
        if isinstance(entry, StoppedSlowEntry):
            continue
        _suggestions, _runtime, return_code, result_valid, tsan, _path = entry[:6]
        if len(entry) > 6 and entry[6]:
            not_applied += 1
        elif return_code != 0:
            failed += 1
        elif result_valid and tsan:
            valid += 1
        else:
            invalid += 1
    return valid, invalid, failed, not_applied
