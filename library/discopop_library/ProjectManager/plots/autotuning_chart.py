# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Accumulate the autotuner progress stream and render the live search plot.

:class:`ProgressModel` ingests the event dicts produced by the autotuner
(``baseline`` / ``measurement`` / ``generation`` / ``result``) and exposes the
summary tile values and the data the chart needs. :func:`render` draws into a
matplotlib figure, adapting to the algorithm:

* if generation events are present (evolutionary) -> best-so-far / population
  average / measured average / convergence threshold lines per generation, with
  the individuals measured in each generation scattered by validity. Note that
  the population average covers the surviving population while the measured
  average covers exactly the scattered points, so only the latter is expected to
  run through the middle of the dots;
* if ``ceiling_*`` events are present (algorithm 7, ceiling-guided batch search) -> the step
  plot below, extended: every timed batch shows its *predicted* speedup (hollow marker, from
  the Amdahl ceiling) linked to the *measured* one, coloured by the batch's decision, with
  ``accepted_with_warning`` marked distinctly; a strip under it lists the compile checks and
  the small-input correctness checks as pass / fail ticks in chronological order (they are
  no speedups and never touch the speedup axis);
* otherwise (greedy / coordinate descent / measure-only) -> the best-so-far
  speedup line with each measured configuration scattered by validity.

The model is matplotlib- and Tk-free so it can be unit-tested directly; only
:func:`render` touches a figure (passed in by the caller).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from discopop_library.ProjectManager.plots import mode_style
from discopop_library.ProjectManager.plots.data import best_so_far

# status of a measurement the -A 7 search stopped for being slower than the accepted set (event key ``stopped_slow``)
STOPPED_SLOW_STATUS = "stopped_slow"


@dataclass
class Measurement:
    index: int
    suggestions: List[int]
    speedup: Optional[float]
    runtime: Optional[float]
    status: str  # "valid" | "invalid" | "failed" | "not_applied" | "stopped_slow"
    generation: Optional[int]
    # Requested suggestions that never reached the code. When non-empty the search
    # step carries no measurement at all: the configuration was skipped because its
    # code was still the unmodified original.
    failed_suggestions: List[int] = field(default_factory=list)
    # Amdahl bounds of the suggestion set (estimates; None if unknown or from an older run):
    # at the search's thread count, and for unlimited threads.
    amdahl_ceiling: Optional[float] = None
    amdahl_limit: Optional[float] = None

    @property
    def stopped_slow(self) -> bool:
        """Stopped by the -A 7 slow cap: slower than the accepted set. ``runtime`` is a lower bound and ``speedup``
        an upper bound; not a failure (``status`` is ``stopped_slow``, never ``invalid``)."""
        return self.status == STOPPED_SLOW_STATUS

    @property
    def application_failed(self) -> bool:
        return self.status == mode_style.NOT_APPLIED_STATUS


@dataclass
class Generation:
    generation: int
    max_fitness: float
    avg_fitness: float
    threshold: float
    # Average over the individuals measured in this generation -- exactly the points
    # scattered for it. ``None`` for runs recorded before this field existed.
    generation_avg_fitness: Optional[float] = None


@dataclass
class Check:
    """One compile check or one small-input correctness run of the ceiling-guided search."""

    kind: str  # "compile" | "correctness"
    ok: bool
    suggestions: List[int]
    seconds: Optional[float]
    excluded: List[int] = field(default_factory=list)


@dataclass
class CeilingBatch:
    """One timed batch of the ceiling-guided search (``ceiling_batch`` event)."""

    index: int  # index of the measurement event of the timed run
    batch: List[int]
    base: List[int]
    expected_gain: Optional[float]
    measured_gain: Optional[float]
    gain_share: Optional[float]
    predicted_speedup: Optional[float]
    measured_speedup: Optional[float]
    decision: str
    warning: Optional[str]
    suspects: List[int]
    # number of checks that preceded this timed run: its position in the strip's chronological order
    checks_before: int = 0
    # the runtime came from the earlier timed run of the same suggestions (``index`` names that run's measurement)
    cached: bool = False
    # the run was stopped for being slower than the accepted set: no measured speedup, the batch did not improve
    stopped_slow: bool = False


# decision of a timed batch -> (label, colour, marker); colours are the state colours of the other charts plus
# two categorical hues, the shapes differ so the decision survives a greyscale print
DECISION_STYLES: Dict[str, Tuple[str, str, str]] = {
    "accepted": ("accepted", mode_style.STATUS_COLORS["valid"], "o"),
    "accepted_with_warning": ("accepted with warning", mode_style.CONFIG_PALETTE[3], "D"),
    "rejected": ("rejected (not faster)", mode_style.STATUS_COLORS["invalid"], "s"),
    "split": ("split and retried", mode_style.CONFIG_PALETTE[6], "^"),
    "excluded": ("excluded", mode_style.STATUS_COLORS["failed"], "X"),
}
DECISION_ORDER: Tuple[str, ...] = ("accepted", "accepted_with_warning", "rejected", "split", "excluded")
EXCLUSION_REASONS: Tuple[str, ...] = (
    "compile",
    "compile_with_accepted",
    "incorrect",
    "incorrect_on_target",
    "ineffective",
    "negligible",
)
# above this many timed batches the value labels in the step plot are left to the best batch
_MAX_LABELLED_BATCHES = 25
# above this many checks the tick marks get thinner
_DENSE_CHECKS = 80


def _format_duration(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 36000:
        return f"{seconds / 60:.0f}m"
    return f"{seconds / 3600:.1f}h"


@dataclass
class ProgressModel:
    """Running state of one autotuning search, built from progress events."""

    thread_count: int = 1
    measurements: List[Measurement] = field(default_factory=list)
    generations: List[Generation] = field(default_factory=list)
    result: Optional[Dict[str, Any]] = None
    # ceiling-guided search (algorithm 7); empty / None for every other algorithm
    ceiling_plan: Optional[Dict[str, Any]] = None
    checks: List[Check] = field(default_factory=list)
    batches: List[CeilingBatch] = field(default_factory=list)
    ceiling_suspects: Optional[Dict[str, Any]] = None
    ceiling_stop: Optional[Dict[str, Any]] = None
    cached_checks: int = 0
    # of a given combination: threads -> (runtime, status), see mode_style.autotuner_status
    scaling: Dict[int, Tuple[float, str]] = field(default_factory=dict)

    def ingest(self, event: Dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "baseline":
            self.thread_count = int(event.get("thread_count", self.thread_count))
        elif kind == "measurement":
            failed_suggestions = [int(s) for s in event.get("failed_suggestions", [])]
            application_failed = bool(event.get("application_failed", False)) or bool(failed_suggestions)
            self.measurements.append(
                Measurement(
                    index=int(event.get("index", len(self.measurements) + 1)),
                    suggestions=[int(s) for s in event.get("suggestions", [])],
                    speedup=event.get("speedup"),
                    runtime=event.get("runtime"),
                    status=(
                        STOPPED_SLOW_STATUS
                        if event.get("stopped_slow") and not application_failed
                        else mode_style.autotuner_status(
                            int(event.get("return_code", 0)),
                            bool(event.get("valid", False)),
                            bool(event.get("tsan", False)),
                            application_failed=application_failed,
                        )
                    ),
                    generation=event.get("generation"),
                    failed_suggestions=failed_suggestions,
                    amdahl_ceiling=event.get("amdahl_ceiling"),
                    amdahl_limit=event.get("amdahl_limit"),
                )
            )
        elif kind == "scaling":
            status = mode_style.autotuner_status(
                int(event["return_code"]),
                bool(event["valid"]),
                bool(event["tsan"]),
                application_failed=bool(event["application_failed"]),
            )
            self.scaling[int(event["threads"])] = (float(event["runtime"]), status)
        elif kind == "generation":
            self.generations.append(
                Generation(
                    generation=int(event["generation"]),
                    max_fitness=float(event["max_fitness"]),
                    avg_fitness=float(event["avg_fitness"]),
                    threshold=float(event["threshold"]),
                    generation_avg_fitness=(
                        float(event["generation_avg_fitness"])
                        if event.get("generation_avg_fitness") is not None
                        else None
                    ),
                )
            )
        elif kind == "result":
            self.result = event
        elif kind == "ceiling_plan":
            self.ceiling_plan = event
        elif kind in ("compile_check", "correctness_check") and event.get("cached"):
            # answered from the cache: nothing was run
            self.cached_checks += 1
        elif kind == "compile_check":
            self.checks.append(
                Check(
                    "compile",
                    bool(event.get("ok", False)),
                    [int(s) for s in event.get("suggestions") or []],
                    event.get("seconds"),
                    [int(s) for s in event.get("excluded") or []],
                )
            )
        elif kind == "correctness_check":
            self.checks.append(
                Check(
                    "correctness",
                    bool(event.get("valid", False)),
                    [int(s) for s in event.get("suggestions") or []],
                    event.get("seconds"),
                    [int(s) for s in event.get("excluded") or []],
                )
            )
        elif kind == "ceiling_batch":
            self.batches.append(
                CeilingBatch(
                    index=int(event.get("index", len(self.batches) + 1)),
                    batch=[int(s) for s in event.get("batch") or []],
                    base=[int(s) for s in event.get("base") or []],
                    expected_gain=event.get("expected_gain"),
                    measured_gain=event.get("measured_gain"),
                    gain_share=event.get("gain_share"),
                    predicted_speedup=event.get("predicted_speedup"),
                    measured_speedup=event.get("measured_speedup"),
                    decision=str(event.get("decision", "rejected")),
                    warning=event.get("warning"),
                    suspects=[int(s) for s in event.get("suspects") or []],
                    checks_before=len(self.checks),
                    cached=bool(event.get("cached", False)),
                    stopped_slow=bool(event.get("stopped_slow", False)),
                )
            )
        elif kind == "ceiling_suspects":
            self.ceiling_suspects = event
        elif kind == "ceiling_stop":
            self.ceiling_stop = event

    @classmethod
    def from_events(cls, events: Sequence[Dict[str, Any]]) -> "ProgressModel":
        model = cls()
        for event in events:
            model.ingest(event)
        return model

    def is_evolutionary(self) -> bool:
        return bool(self.generations)

    def _valid(self) -> List[Measurement]:
        return [m for m in self.measurements if m.status == "valid" and m.speedup is not None]

    def best_speedup(self) -> Optional[float]:
        valid = self._valid()
        return max((m.speedup for m in valid), default=None)  # type: ignore[type-var]

    def counts(self) -> Tuple[int, int, int, int]:
        """(valid, invalid, failed, not_applied) over all reported measurements."""
        valid = sum(1 for m in self.measurements if m.status == "valid")
        invalid = sum(1 for m in self.measurements if m.status == "invalid")
        failed = sum(1 for m in self.measurements if m.status == "failed")
        not_applied = sum(1 for m in self.measurements if m.status == mode_style.NOT_APPLIED_STATUS)
        return valid, invalid, failed, not_applied

    def not_applied_measurements(self) -> List[Measurement]:
        """The search steps whose patches could not be applied (never measured)."""
        return [m for m in self.measurements if m.status == mode_style.NOT_APPLIED_STATUS]

    def not_applied_warning(self) -> Optional[str]:
        """A warning line for the GUI, or None when every configuration was patched."""
        skipped = self.not_applied_measurements()
        if not skipped:
            return None
        ids = sorted({s for m in skipped for s in (m.failed_suggestions or m.suggestions)})
        return (
            "⚠ "
            + str(len(skipped))
            + " configuration(s) could not be patched and were not measured"
            + (" (suggestions: " + ", ".join(str(i) for i in ids) + ")" if ids else "")
            + "."
        )

    def is_ceiling(self) -> bool:
        """True for a ceiling-guided search that ran its own algorithm (not the fallback to another one)."""
        if self.batches or self.checks or self.ceiling_stop is not None:
            return True
        return self.ceiling_plan is not None and not self.ceiling_plan.get("fallback")

    def ceiling_fallback(self) -> Optional[str]:
        """The reason algorithm 7 handed over to the coordinate descent, or None."""
        if self.ceiling_plan is None:
            return None
        reason = self.ceiling_plan.get("fallback")
        return str(reason) if reason else None

    def ceiling_warnings(self) -> List[str]:
        """The warnings of the timed batches (poorly explained gains), in order."""
        return [b.warning for b in self.batches if b.warning]

    def failed_checks(self, kind: str) -> int:
        return sum(1 for c in self.checks if c.kind == kind and not c.ok)

    def _timed_runs(self) -> int:
        if self.ceiling_stop is not None and self.ceiling_stop.get("timed_runs") is not None:
            return int(self.ceiling_stop["timed_runs"])
        return sum(1 for b in self.batches if not b.cached) + (1 if self.ceiling_suspects is not None else 0)

    def _excluded_by_reason(self) -> Dict[str, int]:
        """Excluded suggestions per reason: the search's final account, else what the checks showed so far."""
        counts: Dict[str, int] = {}
        if self.ceiling_stop is not None and isinstance(self.ceiling_stop.get("excluded"), dict):
            for reason, ids in self.ceiling_stop["excluded"].items():
                if ids:
                    counts[reason] = len(ids)
            return counts
        seen: Dict[str, Set[int]] = {}
        for check in self.checks:
            reason = "compile" if check.kind == "compile" else "incorrect"
            seen.setdefault(reason, set()).update(check.excluded)
        return {reason: len(ids) for reason, ids in seen.items() if ids}

    def _budget_text(self) -> str:
        budget = None
        if self.ceiling_stop is not None and "budget_s" in self.ceiling_stop:
            budget = self.ceiling_stop.get("budget_s")
        elif self.ceiling_plan is not None:
            budget = self.ceiling_plan.get("budget_s")
        spent = self.ceiling_stop.get("spent_s") if self.ceiling_stop is not None else None
        prefix = ""
        if spent is None:
            # still running: what the events account for (checks and the timed runs' wall clock, a lower bound)
            spent = sum(c.seconds or 0.0 for c in self.checks) + sum(m.runtime or 0.0 for m in self.measurements)
            prefix = ">= " if (self.checks or self.measurements) else ""
            if not self.checks and not self.measurements:
                return "—"
        spent_text = prefix + _format_duration(float(spent))
        if budget:
            return f"{spent_text} of {_format_duration(float(budget))}"
        return f"{spent_text}, no budget"

    def accepted_series(self) -> List[Tuple[int, float]]:
        """(measurement index, speedup) of the reference and of every accepted batch: what the search keeps."""
        batch_indices = {b.index for b in self.batches if not b.cached}
        series: List[Tuple[int, float]] = []
        reference = next((m for m in self.measurements if m.index not in batch_indices and m.speedup is not None), None)
        if reference is not None and reference.speedup is not None and reference.status == "valid":
            series.append((reference.index, float(reference.speedup)))
        for batch in self.batches:
            if batch.cached or batch.measured_speedup is None:
                continue
            if batch.decision in ("accepted", "accepted_with_warning"):
                series.append((batch.index, float(batch.measured_speedup)))
        return series

    def _ceiling_speedup_tile(self) -> Tuple[str, str]:
        """The search's result once it exists, until then the speedup of its latest accepted batch."""
        if self.result is not None and self.result.get("speedup") is not None:
            return "Result speedup", f"{float(self.result['speedup']):.2f}×"
        series = self.accepted_series()
        return "Accepted speedup", f"{series[-1][1]:.2f}×" if series else "—"

    def _ceiling_summary_tiles(self) -> List[Tuple[str, str]]:
        correctness = [c for c in self.checks if c.kind == "correctness"]
        compiles = [c for c in self.checks if c.kind == "compile"]
        excluded = self._excluded_by_reason()
        reused = sum(1 for b in self.batches if b.cached)
        stopped = sum(1 for m in self.measurements if m.stopped_slow)
        excluded_text = (
            f"{sum(excluded.values())} ("
            + ", ".join(f"{n} {reason.replace('_', ' ')}" for reason, n in excluded.items())
            + ")"
            if excluded
            else "0"
        )
        reason = str(self.ceiling_stop.get("reason", "—")) if self.ceiling_stop is not None else "running"
        if self.ceiling_stop is None and not (self.measurements or self.checks):
            reason = "—"
        reason = reason.replace("_", " ")
        if self.ceiling_stop is not None and self.ceiling_stop.get("complete") is False:
            # a limit or an interrupt ended the search: the result is the best found so far, not the search's verdict
            reason += " — best so far"
        return [
            self._ceiling_speedup_tile(),
            ("Budget used", self._budget_text()),
            (
                "Timed runs",
                str(self._timed_runs())
                + (f" (+{reused} reused)" if reused else "")
                + (f" ({stopped} stopped: too slow)" if stopped else ""),
            ),
            ("Correctness runs (failed)", f"{len(correctness)} ({self.failed_checks('correctness')})"),
            ("Compile checks (failed)", f"{len(compiles)} ({self.failed_checks('compile')})"),
            ("Excluded", excluded_text),
            ("Warnings", str(len(self.ceiling_warnings()))),
            ("Stop reason", reason),
        ]

    def summary_tiles(self) -> List[Tuple[str, str]]:
        """(label, value) pairs for the summary tile row above the plot."""
        if self.is_ceiling():
            return self._ceiling_summary_tiles()
        best = self.best_speedup()
        valid, invalid, failed, not_applied = self.counts()
        ceiling_text = "—"
        if best is not None:
            best_measurement = max(self._valid(), key=lambda m: m.speedup)  # type: ignore[arg-type,return-value]
            runtime = best_measurement.runtime
            efficiency = best / self.thread_count if self.thread_count else None
            if best_measurement.amdahl_ceiling is not None:
                limit = best_measurement.amdahl_limit
                ceiling_text = f"{best_measurement.amdahl_ceiling:.2f}× / " + (f"{limit:.2f}×" if limit else "∞")
        else:
            runtime = None
            efficiency = None
        return [
            ("Best speedup", f"{best:.2f}×" if best is not None else "—"),
            ("Efficiency", f"{efficiency:.2f}" if efficiency is not None else "—"),
            ("Amdahl ceiling (N / ∞)", ceiling_text),
            ("Best runtime", f"{runtime:.2f} s" if runtime is not None else "—"),
            ("Evaluated", str(len(self.measurements))),
            ("Valid", str(valid)),
            ("Invalid / failed", f"{invalid} / {failed}"),
            ("Not applied", str(not_applied)),
        ]


def render(figure: Any, model: ProgressModel) -> None:
    """Draw ``model`` into ``figure`` (cleared first). Caller redraws the canvas."""
    figure.clear()
    ax = figure.add_subplot(111)

    if not model.measurements and not model.generations and not model.checks:
        ax.text(
            0.5,
            0.5,
            "Run the search to see live progress",
            ha="center",
            va="center",
            color=mode_style.REFERENCE_COLOR,
            fontsize=mode_style.ANNOTATION_SIZE,
        )
        ax.set_xticks([])
        ax.set_yticks([])
        return

    if model.is_evolutionary():
        _render_generations(ax, model)
    elif model.is_ceiling():
        figure.clear()
        # the legend below the strip is placed by this engine (the panels use it already)
        figure.set_layout_engine("constrained")
        grid = figure.add_gridspec(2, 1, height_ratios=[3.4, 1.3])
        step_ax = figure.add_subplot(grid[0])
        strip_ax = figure.add_subplot(grid[1])
        _render_ceiling(step_ax, strip_ax, model)
    else:
        _render_steps(ax, model)
        fallback = model.ceiling_fallback()
        if fallback:
            ax.set_title(
                "Ceiling-guided search not applicable (" + fallback + "): coordinate descent ran instead",
                loc="left",
                fontsize=mode_style.ANNOTATION_SIZE,
                color=mode_style.REFERENCE_COLOR,
            )


def _annotate_not_applied(ax: Any, model: ProgressModel) -> None:
    """Spell out the not-applied count in the plot, not only in the legend."""
    warning = model.not_applied_warning()
    if warning is None:
        return
    ax.text(
        0.99,
        0.02,
        warning,
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize=mode_style.ANNOTATION_SIZE,
        color=mode_style.status_color(mode_style.NOT_APPLIED_STATUS),
    )


def _baseline_line(ax: Any, x_right: float) -> None:
    ax.axhline(1.0, color=mode_style.REFERENCE_COLOR, linewidth=1.2, linestyle="--")
    ax.annotate(
        "full-parallel baseline 1×",
        xy=(x_right, 1.0),
        xytext=(-4, 4),
        textcoords="offset points",
        ha="right",
        fontsize=mode_style.ANNOTATION_SIZE,
        color=mode_style.REFERENCE_COLOR,
    )


def _scatter_by_status(ax: Any, xy_by_status: Dict[str, List[Tuple[float, float]]]) -> None:
    for status in mode_style.STATUS_ORDER:
        pts = xy_by_status.get(status)
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        not_applied = status == mode_style.NOT_APPLIED_STATUS
        ax.scatter(
            xs,
            ys,
            # a not-applied step has no measurement: give it a larger, distinctly
            # shaped marker so it cannot be read as a data point at speedup 0
            s=mode_style.AUTOTUNER_SCATTER_SIZE * (1.4 if not_applied else 1.0),
            marker=mode_style.status_marker(status),
            color=mode_style.status_color(status),
            edgecolors="white",
            linewidths=0.6,
            zorder=4 if not_applied else 3,
            label=mode_style.status_label(status),
        )


def _render_steps(ax: Any, model: ProgressModel) -> None:
    xy_by_status: Dict[str, List[Tuple[float, float]]] = {}
    for m in model.measurements:
        y = m.speedup if (m.status == "valid" and m.speedup is not None) else 0.0
        xy_by_status.setdefault(m.status, []).append((float(m.index), float(y)))
    _annotate_not_applied(ax, model)

    series = best_so_far([(m.index, m.speedup, m.status == "valid") for m in model.measurements])
    if series:
        ax.plot(
            [p[0] for p in series],
            [p[1] for p in series],
            color=mode_style.CONFIG_PALETTE[0],
            linewidth=2.2,
            zorder=2,
            label="best so far",
        )
    _scatter_by_status(ax, xy_by_status)
    x_right = float(model.measurements[-1].index) if model.measurements else 1.0
    _baseline_line(ax, x_right)
    top = _amdahl_overlay(ax, model)
    ax.set_xlabel("Configurations evaluated")
    ax.set_ylabel("Speedup ×")
    ax.set_ylim(bottom=0, top=top)
    mode_style.style_legend(ax.legend(loc="upper left", fontsize=mode_style.LEGEND_SIZE, ncol=2))
    mode_style.style_axes(ax)


def _decision_style(decision: str) -> Tuple[str, str, str]:
    return DECISION_STYLES.get(decision, (decision, mode_style.REFERENCE_COLOR, "o"))


def _render_ceiling(ax: Any, strip: Any, model: ProgressModel) -> None:
    """The step plot of a ceiling-guided search plus the strip of its checks."""
    from matplotlib.ticker import MaxNLocator

    # a reused batch (cached result) names the measurement of the earlier run: only real runs own a point
    by_index = {b.index: b for b in model.batches if not b.cached}
    # measurements no batch explains (the reference, the final re-run) keep their validity encoding
    xy_by_status: Dict[str, List[Tuple[float, float]]] = {}
    batch_measurement: Dict[int, Measurement] = {}
    # runs stopped for being slower than the accepted set: (index, speedup at most, runtime at least)
    stopped: List[Tuple[int, float, Optional[float]]] = []
    for m in model.measurements:
        if m.stopped_slow:
            if m.speedup is not None:
                stopped.append((m.index, float(m.speedup), m.runtime))
            continue
        if m.index in by_index:
            batch_measurement[m.index] = m
            continue
        y = m.speedup if (m.status == "valid" and m.speedup is not None) else 0.0
        xy_by_status.setdefault(m.status, []).append((float(m.index), float(y)))
    _annotate_not_applied(ax, model)

    # what the search keeps: the reference and the accepted batches (a rejected run can be faster, within noise)
    series = model.accepted_series()
    last_index = max([m.index for m in model.measurements] + [b.index for b in model.batches] + [1])
    if series:
        # a step: the accepted set's speedup holds until the next accepted batch
        ax.plot(
            [p[0] for p in series] + [last_index],
            [p[1] for p in series] + [series[-1][1]],
            color=mode_style.CONFIG_PALETTE[0],
            linewidth=2.2,
            zorder=2,
            drawstyle="steps-post",
            label="accepted set",
        )
    _scatter_by_status(ax, xy_by_status)

    # per batch: where the Amdahl ceiling said the speedup would land (hollow) and where it landed (filled)
    heights: List[float] = []
    points: Dict[str, List[Tuple[float, float]]] = {}
    predicted_x: List[float] = []
    predicted_y: List[float] = []
    invalid: List[CeilingBatch] = []
    reused: List[CeilingBatch] = []
    for batch in model.batches:
        if batch.cached:
            reused.append(batch)
            continue
        measurement = batch_measurement.get(batch.index)
        measured = batch.measured_speedup
        if measured is None and measurement is not None and measurement.status == "valid":
            measured = measurement.speedup
        if batch.stopped_slow:
            # drawn as a stopped run (above), not as a batch without a measurement: it is not invalid
            y = 0.0
        elif measured is None:
            # no measurement (invalid run): drawn at the bottom edge once the axis is known, never as 0x
            invalid.append(batch)
            y = 0.0
        else:
            y = float(measured)
            points.setdefault(batch.decision, []).append((float(batch.index), y))
            heights.append(y)
        if batch.predicted_speedup is not None:
            predicted_x.append(float(batch.index))
            predicted_y.append(float(batch.predicted_speedup))
            heights.append(float(batch.predicted_speedup))
            if measured is not None:
                colour = _decision_style(batch.decision)[1]
                ax.plot(
                    [batch.index, batch.index],
                    [y, batch.predicted_speedup],
                    color=colour,
                    linewidth=1.3,
                    alpha=0.7,
                    zorder=2,
                )
    if predicted_x:
        ax.scatter(
            predicted_x,
            predicted_y,
            s=mode_style.AUTOTUNER_SCATTER_SIZE,
            marker="o",
            facecolors="none",
            edgecolors=mode_style.REFERENCE_COLOR,
            linewidths=1.5,
            zorder=3,
            label="predicted (Amdahl ceiling)",
        )
    if stopped:
        _mark_stopped_slow(ax, stopped)
        heights += [y for _i, y, _r in stopped]
    labelled: Set[str] = set()
    for decision in DECISION_ORDER + tuple(d for d in points if d not in DECISION_ORDER):
        pts = points.get(decision)
        if not pts:
            continue
        label, colour, marker = _decision_style(decision)
        warned = decision == "accepted_with_warning"
        ax.scatter(
            [p[0] for p in pts],
            [p[1] for p in pts],
            s=mode_style.AUTOTUNER_SCATTER_SIZE * (1.5 if warned else 1.0),
            marker=marker,
            color=colour,
            edgecolors="black" if warned else "white",
            linewidths=1.2 if warned else 0.6,
            zorder=5,
            label="measured: " + label,
        )
        labelled.add(decision)
    _label_batches(ax, model)

    # the baseline is named in the legend: text on the plot would sit on the data
    ax.axhline(1.0, color=mode_style.REFERENCE_COLOR, linewidth=1.2, linestyle="--", label="sequential baseline 1×")
    top = _amdahl_overlay(ax, model)
    heights += [float(m.speedup) for m in model.measurements if m.status == "valid" and m.speedup is not None]
    if top is None:
        top = max(heights + [1.0]) * 1.15
    else:
        top = max(top, max(heights + [1.0]) * 1.15)
    # a little room below zero: an invalid batch sits at 0 and must not be cut in half by the axis
    bottom = -0.05 * top
    ax.set_ylim(bottom=bottom, top=top)
    _mark_invalid_and_reused(ax, invalid, reused, bottom, labelled)
    ax.set_ylabel("Speedup ×")
    ax.set_xlabel("Timed run (measurement index)")
    ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=12))
    first_index = min([m.index for m in model.measurements] + [b.index for b in model.batches] + [last_index])
    ax.set_xlim(first_index - 0.5, max(last_index + 0.5, first_index + 2.5))
    plan = model.ceiling_plan or {}
    if plan:
        ax.set_title(
            f"Ceiling-guided search: timed on {plan.get('target_config', '?')}, checked on "
            f"{plan.get('correctness_config') or plan.get('target_config', '?')}, {plan.get('threads', '?')} threads",
            loc="left",
            fontsize=mode_style.ANNOTATION_SIZE,
        )
    # above the plot: inside it the legend would cover the ceiling lines and the first batches
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        # a figure legend below the strip, placed by the layout engine: it keeps its full width and covers neither
        # the title nor the data
        compact = ax.figure.get_figheight() < 5.0
        # not mode_style.style_legend: it would enlarge the font again
        ax.figure.legend(
            handles,
            labels,
            loc="outside lower center",
            fontsize=mode_style.LEGEND_SIZE - (3 if compact else 1),
            ncol=3,
        )
    mode_style.style_axes(ax)
    _render_check_strip(strip, model)
    _note_suspects(strip, model)


def _mark_stopped_slow(ax: Any, stopped: List[Tuple[int, float, Optional[float]]]) -> None:
    """Runs the search stopped for being slower than the accepted set: an open down triangle at the speedup the stop
    time allows at most ("at most", the real run would be slower), labelled with the time they ran for."""
    colour = mode_style.REFERENCE_COLOR
    ax.scatter(
        [i for i, _y, _r in stopped],
        [y for _i, y, _r in stopped],
        s=mode_style.AUTOTUNER_SCATTER_SIZE * 1.3,
        marker="v",
        facecolors="none",
        edgecolors=colour,
        linewidths=1.6,
        zorder=5,
        label="stopped: slower than accepted (at most)",
    )
    compact = ax.figure.get_figheight() < 5.0
    for index, y, runtime in stopped:
        if runtime is None:
            continue
        ax.annotate(
            f"> {runtime:.0f}s" if compact else f"stopped: slower than accepted (> {runtime:.0f} s)",
            xy=(index, y),
            xytext=(0, -16),
            textcoords="offset points",
            ha="center",
            fontsize=mode_style.ANNOTATION_SIZE - 3,
            color=colour,
        )


def _mark_invalid_and_reused(
    ax: Any, invalid: List[CeilingBatch], reused: List[CeilingBatch], bottom: float, labelled: Set[str]
) -> None:
    """Batches without a measurement sit on the bottom edge, labelled "invalid"; reused ones get a ring."""
    for batch in invalid:
        label, colour, marker = _decision_style(batch.decision)
        ax.scatter(
            [batch.index],
            [bottom],
            s=mode_style.AUTOTUNER_SCATTER_SIZE * 1.2,
            marker=marker,
            color=colour,
            edgecolors="white",
            linewidths=0.6,
            zorder=5,
            clip_on=False,
            label=None if batch.decision in labelled else "measured: " + label,
        )
        labelled.add(batch.decision)
        ax.annotate(
            "invalid",
            xy=(batch.index, bottom),
            xytext=(0, 9),
            textcoords="offset points",
            ha="center",
            fontsize=mode_style.ANNOTATION_SIZE - 2,
            color=colour,
        )
    for batch in reused:
        label, colour, _marker = _decision_style(batch.decision)
        y = float(batch.measured_speedup) if batch.measured_speedup is not None else bottom
        ax.scatter(
            [batch.index],
            [y],
            s=mode_style.AUTOTUNER_SCATTER_SIZE * 3.0,
            marker="o",
            facecolors="none",
            edgecolors=colour,
            linewidths=1.6,
            zorder=4,
        )
        ax.annotate(
            "reused" if ax.figure.get_figheight() < 5.0 else "reused: " + label,
            xy=(batch.index, y),
            xytext=(0, 14),
            textcoords="offset points",
            ha="center",
            fontsize=mode_style.ANNOTATION_SIZE - 3,
            color=colour,
        )


def _label_batches(ax: Any, model: ProgressModel) -> None:
    """Value labels of the measured speedups (all of them while few, else the best one)."""
    measured = [(b, b.measured_speedup) for b in model.batches if b.measured_speedup is not None and not b.cached]
    if len(measured) > _MAX_LABELLED_BATCHES:
        best = max(measured, key=lambda pair: float(pair[1]))  # type: ignore[arg-type]
        measured = [best]
    for batch, value in measured:
        ax.annotate(
            f"{float(value):.2f}×",  # type: ignore[arg-type]
            xy=(batch.index, float(value)),  # type: ignore[arg-type]
            xytext=(0, -13 if batch.predicted_speedup and batch.predicted_speedup > float(value) else 8),  # type: ignore[arg-type]
            textcoords="offset points",
            ha="center",
            fontsize=mode_style.ANNOTATION_SIZE - 2,
            color="black",
            zorder=6,
        )


def _note_suspects(strip: Any, model: ProgressModel) -> None:
    suspects = model.ceiling_suspects
    if not suspects:
        return
    removed = ", ".join(str(s) for s in suspects.get("removed", [])) or "none"
    speedup = suspects.get("measured_speedup")
    outcome = "removal kept" if suspects.get("kept_removal") else "removal discarded"
    strip.set_title(
        f"suspect run without {removed}: {outcome}" + (f" ({float(speedup):.2f}×)" if speedup is not None else ""),
        loc="right",
        fontsize=mode_style.ANNOTATION_SIZE - 1,
        color=mode_style.REFERENCE_COLOR,
        pad=14,
    )


def _render_check_strip(strip: Any, model: ProgressModel) -> None:
    """Compile and small-input correctness checks as pass / fail ticks, in the order they ran.

    Not on the speedup axis: the strip has its own x axis (the check number, so the long compile filter
    does not squeeze the timed runs). The triangles on top mark where each timed run happened.
    """
    from matplotlib.ticker import MaxNLocator

    rows = {"compile": 1.0, "correctness": 0.0}
    dense = len(model.checks) > _DENSE_CHECKS
    pass_colour = mode_style.STATUS_COLORS["valid"]
    fail_colour = mode_style.STATUS_COLORS["failed"]
    for kind, y in rows.items():
        passed = [(i + 1) for i, c in enumerate(model.checks) if c.kind == kind and c.ok]
        failed = [(i + 1) for i, c in enumerate(model.checks) if c.kind == kind and not c.ok]
        if passed:
            strip.scatter(
                passed,
                [y] * len(passed),
                marker="|",
                s=70 if dense else 110,
                color=pass_colour,
                linewidths=1.0 if dense else 1.8,
                zorder=3,
            )
        if failed:
            strip.scatter(
                failed,
                [y] * len(failed),
                marker="x",
                s=45,
                color=fail_colour,
                linewidths=1.8,
                zorder=4,
            )
    for batch in model.batches:
        x = batch.checks_before + 0.5
        colour = _decision_style(batch.decision)[1]
        if len(model.batches) <= _MAX_LABELLED_BATCHES:
            strip.axvline(x, color=colour, linestyle=":", linewidth=1.0, zorder=1)
        strip.scatter(
            [x],
            [1.75],
            marker="v",
            s=40,
            color=colour,
            edgecolors="white",
            linewidths=0.5,
            zorder=5,
            clip_on=False,
        )
        if len(model.batches) <= _MAX_LABELLED_BATCHES:
            strip.annotate(
                f"{batch.index}*" if batch.cached else str(batch.index),
                xy=(x, 1.75),
                xytext=(0, 14 if batch.cached else 6),
                textcoords="offset points",
                ha="center",
                fontsize=mode_style.ANNOTATION_SIZE - 3,
            )
    strip.set_ylim(-0.7, 1.9)
    strip.set_yticks(list(rows.values()))
    if strip.figure.get_figheight() < 5.0:
        strip.set_yticklabels(["compile", "correct."])
    else:
        strip.set_yticklabels(["compile\ncheck", "correctness\n(small input)"])
    strip.set_xlim(0.0, max(float(len(model.checks)), 10.0) + 1.0)
    strip.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=12))
    if strip.figure.get_figheight() < 5.0:
        # a small canvas: one short line
        strip.set_xlabel("Checks in order (green: passed, red x: failed; ▼ n: run n)")
    else:
        strip.set_xlabel(
            "Checks in the order they ran (green bar: passed, red x: failed)\n"
            "▼ n: the timed run of measurement n above, coloured by its decision (n*: result reused)"
        )
    for side in ("top", "right"):
        strip.spines[side].set_visible(False)
    mode_style.style_axes(strip)


def _amdahl_overlay(ax: Any, model: ProgressModel) -> Optional[float]:
    """Overlay the Amdahl ceilings of the evaluated configurations; return a y limit or None.

    Two lines in the speedup's own units: the ceiling for the search's thread count and the
    one for unlimited threads. Steps without a known ceiling leave a gap. The unlimited
    ceiling can dwarf everything else, so it is clipped to the plot and the axis is sized
    to the measurements and the N-thread ceiling.
    """
    known = [m for m in model.measurements if m.amdahl_ceiling is not None and not m.application_failed]
    if not known:
        return None
    n_label = f"Amdahl ceiling ({model.thread_count} threads)"
    ax.plot(
        [float(m.index) for m in known],
        [m.amdahl_ceiling for m in known],
        color=mode_style.CONFIG_PALETTE[3],
        linewidth=1.6,
        linestyle="--",
        marker=".",
        zorder=1,
        label=n_label,
    )
    unlimited = [m for m in known if m.amdahl_limit is not None]
    if unlimited:
        ax.plot(
            [float(m.index) for m in unlimited],
            [m.amdahl_limit for m in unlimited],
            color=mode_style.CONFIG_PALETTE[3],
            linewidth=1.2,
            linestyle=":",
            zorder=1,
            label="Amdahl ceiling (unlimited threads)",
        )
    heights = [float(m.amdahl_ceiling) for m in known if m.amdahl_ceiling is not None]
    heights += [float(m.speedup) for m in model.measurements if m.status == "valid" and m.speedup is not None]
    return max(heights + [1.0]) * 1.15


def _render_generations(ax: Any, model: ProgressModel) -> None:
    gens = model.generations
    gx = [g.generation for g in gens]
    ax.plot(gx, [g.max_fitness for g in gens], color=mode_style.CONFIG_PALETTE[0], linewidth=2.2, label="best (max)")
    ax.plot(
        gx, [g.avg_fitness for g in gens], color=mode_style.CONFIG_PALETTE[2], linewidth=2.0, label="population avg"
    )
    # Average over the individuals measured per generation -- the line the scattered
    # points are actually distributed around. Older runs have no such data.
    measured_avg = [(g.generation, g.generation_avg_fitness) for g in gens if g.generation_avg_fitness is not None]
    if measured_avg:
        ax.plot(
            [p[0] for p in measured_avg],
            [p[1] for p in measured_avg],
            color=mode_style.CONFIG_PALETTE[6],
            linewidth=1.8,
            linestyle=":",
            label="measured avg",
        )
    ax.plot(
        gx,
        [g.threshold for g in gens],
        color=mode_style.CONFIG_PALETTE[3],
        linewidth=1.8,
        linestyle="--",
        label="conv. threshold",
    )

    xy_by_status: Dict[str, List[Tuple[float, float]]] = {}
    for m in model.measurements:
        if m.generation is None:
            continue
        y = m.speedup if (m.status == "valid" and m.speedup is not None) else 0.0
        xy_by_status.setdefault(m.status, []).append((float(m.generation), float(y)))
    _scatter_by_status(ax, xy_by_status)
    _annotate_not_applied(ax, model)

    x_right = float(max(gx)) if gx else 1.0
    _baseline_line(ax, x_right)
    ax.set_xlabel("Generation")
    ax.set_ylabel("Fitness (speedup ×)")
    ax.set_ylim(bottom=0)
    mode_style.style_legend(ax.legend(loc="upper left", fontsize=mode_style.LEGEND_SIZE, ncol=2))
    mode_style.style_axes(ax)
