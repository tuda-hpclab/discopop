# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from typing import Any, Dict, List

from discopop_library.ProjectManager.plots.autotuning_chart import ProgressModel, render


def _greedy_events() -> List[Dict[str, Any]]:
    return [
        {"event": "baseline", "runtime": 10.0, "valid": True, "thread_count": 8},
        {
            "event": "measurement",
            "index": 1,
            "suggestions": [],
            "runtime": 10.0,
            "return_code": 0,
            "valid": True,
            "tsan": True,
            "speedup": 1.0,
        },
        {
            "event": "measurement",
            "index": 2,
            "suggestions": [3],
            "runtime": 4.0,
            "return_code": 0,
            "valid": True,
            "tsan": True,
            "speedup": 2.5,
        },
        {
            "event": "measurement",
            "index": 3,
            "suggestions": [7],
            "runtime": 1.0,
            "return_code": 1,
            "valid": False,
            "tsan": False,
            "speedup": 10.0,
        },
        {
            "event": "measurement",
            "index": 4,
            "suggestions": [9],
            "runtime": 6.0,
            "return_code": 0,
            "valid": False,
            "tsan": True,
            "speedup": 1.6,
        },
        {"event": "result", "suggestions": [3], "speedup": 2.5, "efficiency": 0.31, "runtime": 4.0},
    ]


def test_ingest_greedy_counts_and_best() -> None:
    model = ProgressModel.from_events(_greedy_events())
    assert not model.is_evolutionary()
    assert len(model.measurements) == 4
    assert model.thread_count == 8
    assert model.best_speedup() == 2.5
    assert model.counts() == (2, 1, 1, 0)  # valid, invalid, failed, not applied
    assert model.result is not None and model.result["suggestions"] == [3]


def test_summary_tiles_reflect_best_valid() -> None:
    model = ProgressModel.from_events(_greedy_events())
    tiles = dict(model.summary_tiles())
    assert tiles["Best speedup"] == "2.50×"
    assert tiles["Best runtime"] == "4.00 s"
    assert tiles["Efficiency"] == f"{2.5 / 8:.2f}"
    assert tiles["Evaluated"] == "4"
    assert tiles["Valid"] == "2"
    assert tiles["Invalid / failed"] == "1 / 1"


def test_summary_tiles_empty_model() -> None:
    tiles = dict(ProgressModel().summary_tiles())
    assert tiles["Best speedup"] == "—"
    assert tiles["Evaluated"] == "0"


def test_ingest_evolutionary_generations() -> None:
    events: List[Dict[str, Any]] = [
        {"event": "baseline", "runtime": 10.0, "valid": True, "thread_count": 4},
        {"event": "generation", "generation": 0, "max_fitness": 1.0, "avg_fitness": 0.8, "threshold": 0.85},
        {
            "event": "measurement",
            "index": 1,
            "suggestions": [3],
            "runtime": 5.0,
            "return_code": 0,
            "valid": True,
            "tsan": True,
            "speedup": 2.0,
            "generation": 0,
        },
        {"event": "generation", "generation": 1, "max_fitness": 2.0, "avg_fitness": 1.5, "threshold": 1.7},
    ]
    model = ProgressModel.from_events(events)
    assert model.is_evolutionary()
    assert len(model.generations) == 2
    assert model.generations[1].max_fitness == 2.0
    assert model.measurements[0].generation == 0


def test_generation_ingests_measured_average() -> None:
    events: List[Dict[str, Any]] = [
        {
            "event": "generation",
            "generation": 1,
            "max_fitness": 2.0,
            "avg_fitness": 1.5,
            "threshold": 1.7,
            "generation_avg_fitness": 0.8,
        }
    ]
    model = ProgressModel.from_events(events)
    assert model.generations[0].generation_avg_fitness == 0.8


def test_generation_without_measured_average_stays_none() -> None:
    """Runs recorded before the measured average existed must still load."""
    events: List[Dict[str, Any]] = [
        {"event": "generation", "generation": 0, "max_fitness": 1.0, "avg_fitness": 0.8, "threshold": 0.85}
    ]
    model = ProgressModel.from_events(events)
    assert model.generations[0].generation_avg_fitness is None


def _not_applied_event(index: int, suggestion: int) -> Dict[str, Any]:
    """A measurement event for a configuration whose patches did not apply."""
    return {
        "event": "measurement",
        "index": index,
        "suggestions": [suggestion],
        "runtime": 0.0,
        "return_code": 0,
        "valid": False,
        "tsan": False,
        "speedup": None,
        "application_failed": True,
        "failed_suggestions": [suggestion],
    }


def test_unpatched_configuration_is_its_own_status_and_never_wins() -> None:
    events = _greedy_events() + [_not_applied_event(5, 27)]
    model = ProgressModel.from_events(events)
    skipped = model.measurements[-1]
    assert skipped.status == "not_applied" and skipped.application_failed
    assert skipped.failed_suggestions == [27]
    # counted separately from invalid (which is what return_code 0 + invalid would be)
    assert model.counts() == (2, 1, 1, 1)
    # and it can never be reported as the best configuration
    assert model.best_speedup() == 2.5


def test_not_applied_warning_names_the_affected_suggestions() -> None:
    model = ProgressModel.from_events(_greedy_events() + [_not_applied_event(5, 27)])
    warning = model.not_applied_warning()
    assert warning is not None and "27" in warning and "1 configuration" in warning
    assert len(model.not_applied_measurements()) == 1


def test_no_warning_when_every_configuration_was_patched() -> None:
    assert ProgressModel.from_events(_greedy_events()).not_applied_warning() is None


def test_not_applied_tile_is_shown() -> None:
    tiles = dict(ProgressModel.from_events(_greedy_events() + [_not_applied_event(5, 27)]).summary_tiles())
    assert tiles["Not applied"] == "1"
    # a skipped configuration is not folded into the invalid/failed counts
    assert tiles["Invalid / failed"] == "1 / 1"


def test_failed_suggestions_alone_marks_a_measurement_as_not_applied() -> None:
    """A run whose payload predates the explicit flag but lists failed suggestions."""
    event = _not_applied_event(5, 27)
    del event["application_failed"]
    model = ProgressModel.from_events([event])
    assert model.measurements[0].status == "not_applied"


def Any_ax(figure: Any) -> Any:
    return figure.axes[0]


def _ceiling_event(index: int, speedup: float, ceiling: Any, limit: Any) -> Dict[str, Any]:
    return {
        "event": "measurement",
        "index": index,
        "suggestions": [index],
        "runtime": 1.0,
        "return_code": 0,
        "valid": True,
        "tsan": True,
        "speedup": speedup,
        "amdahl_ceiling": ceiling,
        "amdahl_limit": limit,
    }


def test_amdahl_overlay_draws_both_ceilings_and_skips_unknown() -> None:
    from matplotlib.figure import Figure

    events = [{"event": "baseline", "runtime": 4.0, "valid": True, "thread_count": 4}]
    events += [_ceiling_event(1, 1.5, 2.0, 100.0), _ceiling_event(2, 2.0, None, None), _ceiling_event(3, 2.5, 3.0, 8.0)]
    model = ProgressModel.from_events(events)
    figure = Figure()
    render(figure, model)
    ax: Any = figure.axes[0]
    labels = [line.get_label() for line in ax.get_lines()]
    assert "Amdahl ceiling (4 threads)" in labels and "Amdahl ceiling (unlimited threads)" in labels
    ceiling_line = next(line for line in ax.get_lines() if line.get_label() == "Amdahl ceiling (4 threads)")
    assert list(ceiling_line.get_xdata()) == [1.0, 3.0]
    # the 100x limit must not set the axis range
    assert ax.get_ylim()[1] < 10
    assert dict(model.summary_tiles())["Amdahl ceiling (N / ∞)"] == "3.00× / 8.00×"


def test_no_amdahl_data_leaves_plot_as_before() -> None:
    from matplotlib.figure import Figure

    model = ProgressModel.from_events([{"event": "baseline", "thread_count": 4}, _ceiling_event(1, 1.5, None, None)])
    figure = Figure()
    render(figure, model)
    assert all("Amdahl" not in line.get_label() for line in Any_ax(figure).get_lines())


def _ceiling_stream(batches: int = 8, phase0: int = 30, warn_at: int = 3) -> List[Dict[str, Any]]:
    """An algorithm-7 event stream in the order the search emits it (see the progress event contract)."""
    events: List[Dict[str, Any]] = [
        {"event": "baseline", "runtime": 20.0, "valid": True, "thread_count": 16},
        {
            "event": "ceiling_plan",
            "target_config": "large",
            "correctness_config": "tiny",
            "threads": 16,
            "candidates": [{"id": 100 + i, "share": 0.3 / (i + 1), "gain": 1.5 / (i + 1) + 1} for i in range(phase0)],
            "without_share": [12, 13],
            "budget_s": 3600.0,
            "fallback": None,
        },
    ]
    index = 1
    events.append(
        {
            "event": "measurement",
            "index": index,
            "suggestions": [],
            "runtime": 20.0,
            "return_code": 0,
            "valid": True,
            "tsan": True,
            "speedup": 1.0,
        }
    )
    for i in range(phase0):
        ok = i % 11 != 5
        events.append(
            {
                "event": "compile_check",
                "suggestions": [100 + i],
                "ok": ok,
                "seconds": 1.5,
                "excluded": [] if ok else [100 + i],
            }
        )
    speedup = 1.0
    decisions = [
        "accepted",
        "accepted",
        "rejected",
        "accepted_with_warning",
        "split",
        "accepted",
        "excluded",
        "accepted",
    ]
    for k in range(batches):
        decision = decisions[k % len(decisions)]
        events.append(
            {"event": "compile_check", "suggestions": [100 + k, 101 + k], "ok": True, "seconds": 1.0, "excluded": []}
        )
        events.append(
            {
                "event": "correctness_check",
                "suggestions": [100 + k],
                "correctness_config": "tiny",
                "valid": decision != "excluded",
                "return_code": 0,
                "tsan": True,
                "seconds": 0.4,
                "excluded": [],
            }
        )
        index += 1
        predicted = speedup * 1.4
        measured = (
            None if decision == "excluded" else (speedup * 1.25 if decision.startswith("accepted") else speedup * 0.98)
        )
        if decision.startswith("accepted") and measured is not None:
            speedup = measured
        events.append(
            {
                "event": "measurement",
                "index": index,
                "suggestions": [100 + k],
                "runtime": 20.0 / (measured or 1.0),
                "return_code": 0 if measured is not None else 1,
                "valid": measured is not None,
                "tsan": True,
                "speedup": measured,
                "amdahl_ceiling": 6.0 + 0.1 * k,
                "amdahl_limit": 40.0,
            }
        )
        events.append(
            {
                "event": "ceiling_batch",
                "index": index,
                "batch": [100 + k, 101 + k],
                "base": [],
                "expected_gain": 1.4,
                "measured_gain": 1.25 if measured else None,
                "gain_share": 0.6 if measured else None,
                "predicted_speedup": predicted,
                "measured_speedup": measured,
                "decision": decision,
                "warning": (
                    "batch 100,101: gain share 0.30, suspects 101" if decision == "accepted_with_warning" else None
                ),
                "suspects": [101] if decision == "accepted_with_warning" else [],
            }
        )
    events.append(
        {"event": "ceiling_suspects", "removed": [101], "kept_removal": True, "runtime": 4.0, "measured_speedup": 5.0}
    )
    events.append(
        {
            "event": "ceiling_stop",
            "reason": "headroom",
            "spent_s": 720.0,
            "budget_s": 3600.0,
            "compile_checks": phase0 + batches,
            "correctness_runs": batches,
            "timed_runs": batches + 1,
            "excluded": {"compile": [105, 116], "ineffective": [7], "incorrect": []},
        }
    )
    return events


def test_ceiling_events_are_ingested() -> None:
    model = ProgressModel.from_events(_ceiling_stream())
    assert model.is_ceiling()
    assert len(model.batches) == 8 and len(model.checks) == 30 + 16
    assert model.failed_checks("compile") == 3 and model.failed_checks("correctness") == 1
    assert [b.checks_before for b in model.batches][:2] == [32, 34]
    assert len(model.ceiling_warnings()) == 1


def test_ceiling_summary_tiles() -> None:
    tiles = dict(ProgressModel.from_events(_ceiling_stream()).summary_tiles())
    assert tiles["Budget used"] == "12m of 60m"
    assert tiles["Timed runs"] == "9"
    assert tiles["Correctness runs (failed)"] == "8 (1)"
    assert tiles["Compile checks (failed)"] == "38 (3)"
    assert tiles["Excluded"] == "3 (2 compile, 1 ineffective)"
    assert tiles["Warnings"] == "1"
    assert tiles["Stop reason"] == "headroom"


def test_ceiling_tiles_while_running_and_without_budget() -> None:
    events = [e for e in _ceiling_stream() if e["event"] != "ceiling_stop"]
    tiles = dict(ProgressModel.from_events(events).summary_tiles())
    assert tiles["Stop reason"] == "running"
    assert tiles["Budget used"].startswith(">= ") and "of 60m" in tiles["Budget used"]
    stop = {"event": "ceiling_stop", "reason": "budget", "spent_s": 600.0, "budget_s": None, "excluded": {}}
    tiles = dict(ProgressModel.from_events(events + [stop]).summary_tiles())
    assert tiles["Budget used"] == "10m, no budget"
    assert tiles["Excluded"] == "0"


def test_a_search_stopped_by_a_limit_is_marked_as_best_so_far() -> None:
    events = [e for e in _ceiling_stream() if e["event"] != "ceiling_stop"]
    stop = {"event": "ceiling_stop", "reason": "budget", "spent_s": 3000.0, "budget_s": 3600.0, "excluded": {}}
    incomplete = dict(ProgressModel.from_events(events + [dict(stop, complete=False)]).summary_tiles())
    assert incomplete["Stop reason"] == "budget — best so far"
    assert incomplete["Budget used"] == "50m of 60m"
    # a complete search and a stream without the field read as before
    assert (
        dict(ProgressModel.from_events(events + [dict(stop, complete=True)]).summary_tiles())["Stop reason"] == "budget"
    )
    assert dict(ProgressModel.from_events(events + [stop]).summary_tiles())["Stop reason"] == "budget"


def test_ceiling_tiles_have_as_many_entries_as_the_standard_ones() -> None:
    """The panels build their tile row once, from an empty model."""
    assert len(ProgressModel.from_events(_ceiling_stream()).summary_tiles()) == len(ProgressModel().summary_tiles())


def test_ceiling_plan_with_fallback_renders_the_standard_chart() -> None:
    from matplotlib.figure import Figure

    plan = {
        "event": "ceiling_plan",
        "target_config": "t",
        "threads": 4,
        "candidates": [],
        "fallback": "no hotspot data",
    }
    model = ProgressModel.from_events([plan] + _greedy_events())
    assert not model.is_ceiling() and model.ceiling_fallback() == "no hotspot data"
    assert (
        dict(model.summary_tiles()).keys() == dict(ProgressModel.from_events(_greedy_events()).summary_tiles()).keys()
    )
    figure = Figure()
    render(figure, model)
    assert len(figure.axes) == 1 and "no hotspot data" in Any_ax(figure).get_title("left")


def test_ceiling_render_has_step_plot_and_check_strip() -> None:
    from matplotlib.figure import Figure

    model = ProgressModel.from_events(_ceiling_stream())
    figure = Figure(layout="constrained")
    render(figure, model)
    step: Any
    strip: Any
    step, strip = figure.axes
    # the checks never touch the speedup axis: one tick per check on the strip, none on the step plot
    strip_points = sum(len(c.get_offsets()) for c in strip.collections)
    assert strip_points >= len(model.checks)
    labels = [c.get_label() for c in step.collections]
    assert "predicted (Amdahl ceiling)" in labels
    assert "measured: accepted with warning" in labels and "measured: accepted" in labels
    hollow = next(c for c in step.collections if c.get_label() == "predicted (Amdahl ceiling)")
    assert len(hollow.get_offsets()) == 8
    assert step.get_ylim()[1] < 15  # the 40x unlimited ceiling does not set the range


def test_ceiling_render_scales_to_many_batches_and_checks() -> None:
    from matplotlib.figure import Figure

    model = ProgressModel.from_events(_ceiling_stream(batches=40, phase0=160))
    figure = Figure(figsize=(10, 6), layout="constrained")
    render(figure, model)
    assert len(figure.axes) == 2


def test_checks_alone_render_before_the_first_measurement() -> None:
    from matplotlib.figure import Figure

    events = [e for e in _ceiling_stream() if e["event"] in ("ceiling_plan", "compile_check")]
    model = ProgressModel.from_events(events)
    assert model.is_ceiling() and not model.measurements
    figure = Figure(layout="constrained")
    render(figure, model)
    assert len(figure.axes) == 2


def test_old_streams_are_not_ceiling_streams() -> None:
    from matplotlib.figure import Figure

    model = ProgressModel.from_events(_greedy_events())
    assert not model.is_ceiling()
    assert "Budget used" not in dict(model.summary_tiles())
    figure = Figure()
    render(figure, model)
    assert len(figure.axes) == 1


def test_cached_events_are_not_counted_as_runs() -> None:
    events = _ceiling_stream()
    first = next(e for e in events if e["event"] == "ceiling_batch")
    reused = dict(first, cached=True, decision="rejected")
    cached_check = {"event": "compile_check", "suggestions": [1], "ok": True, "seconds": 0.0, "cached": True}
    stop = next(i for i, e in enumerate(events) if e["event"] == "ceiling_suspects")
    events[stop:stop] = [cached_check, reused]
    events = [e for e in events if e["event"] != "ceiling_stop"]
    model = ProgressModel.from_events(events)
    assert model.cached_checks == 1 and len(model.checks) == 30 + 16
    tiles = dict(model.summary_tiles())
    assert tiles["Timed runs"] == "9 (+1 reused)"  # 8 real batches + the suspect run


def test_reused_and_invalid_batches_render_without_duplicating_points() -> None:
    from matplotlib.figure import Figure

    events = _ceiling_stream()
    first = next(e for e in events if e["event"] == "ceiling_batch")
    events.append(dict(first, cached=True, decision="rejected"))
    model = ProgressModel.from_events(events)
    figure = Figure(figsize=(6, 3.6), layout="constrained")
    render(figure, model)
    step: Any = figure.axes[0]
    hollow = next(c for c in step.collections if c.get_label() == "predicted (Amdahl ceiling)")
    assert len(hollow.get_offsets()) == 8  # the reused batch adds no predicted point
    texts = [t.get_text() for t in step.texts]
    assert "invalid" in texts and any(t.startswith("reused") for t in texts)
    # the invalid batch sits on the bottom edge, not at a speedup of 0
    excluded = next(c for c in step.collections if c.get_label() == "measured: excluded")
    assert list(excluded.get_offsets())[0][1] < 0


def test_ceiling_speedup_tile_follows_the_accepted_set_and_the_result() -> None:
    events = [e for e in _ceiling_stream() if e["event"] not in ("ceiling_stop", "ceiling_suspects")]
    model = ProgressModel.from_events(events)
    labels = dict(model.summary_tiles())
    # running: the latest accepted batch, not the fastest run (batch 8 is accepted at 1.25 ** 6)
    assert "Best speedup" not in labels and labels["Accepted speedup"] == f"{model.accepted_series()[-1][1]:.2f}×"
    rejected_fast = dict(
        next(e for e in events if e["event"] == "ceiling_batch" and e["decision"] == "rejected"), measured_speedup=99.0
    )
    model.ingest(dict(rejected_fast, index=99))
    assert dict(model.summary_tiles())["Accepted speedup"] == labels["Accepted speedup"]
    model.ingest({"event": "result", "suggestions": [100], "speedup": 1.47, "runtime": 1.0})
    assert dict(model.summary_tiles())["Result speedup"] == "1.47×"


def test_ceiling_step_line_follows_the_accepted_runs() -> None:
    from matplotlib.figure import Figure

    model = ProgressModel.from_events(_ceiling_stream())
    figure = Figure(figsize=(10, 7))  # no layout engine given: render sets one
    render(figure, model)
    step: Any = figure.axes[0]
    line = next(line for line in step.get_lines() if line.get_label() == "accepted set")
    assert list(line.get_xdata())[:-1] == [m for m, _s in model.accepted_series()]
    assert figure.get_layout_engine() is not None


def _stopped_slow_stream() -> List[Dict[str, Any]]:
    """The stream above plus a batch the search stopped for being slower than the accepted set, and a suspect-like
    stopped measurement no batch explains."""
    events = _ceiling_stream()
    stop_at = next(i for i, e in enumerate(events) if e["event"] == "ceiling_suspects")
    index = max(e["index"] for e in events if e["event"] == "measurement") + 1
    stopped = [
        {
            "event": "measurement",
            "index": index,
            "suggestions": [200, 201],
            "runtime": 25.0,
            "return_code": 0,
            "valid": True,
            "tsan": True,
            "speedup": 0.8,
            "stopped_slow": True,
        },
        {
            "event": "ceiling_batch",
            "index": index,
            "batch": [200, 201],
            "base": [],
            "expected_gain": 1.4,
            "measured_gain": None,
            "gain_share": None,
            "predicted_speedup": 7.0,
            "measured_speedup": None,
            "decision": "split",
            "warning": None,
            "suspects": [],
            "stopped_slow": True,
        },
        dict(
            {"event": "measurement", "index": index + 1, "suggestions": [300], "runtime": 24.0, "return_code": 0},
            valid=True,
            tsan=True,
            speedup=0.83,
            stopped_slow=True,
        ),
    ]
    return events[:stop_at] + stopped + events[stop_at:]


def test_a_stopped_slow_measurement_is_neither_valid_nor_invalid_nor_failed() -> None:
    model = ProgressModel.from_events(_stopped_slow_stream())
    stopped = [m for m in model.measurements if m.stopped_slow]
    assert [m.status for m in stopped] == ["stopped_slow", "stopped_slow"]
    assert not any(m.application_failed for m in stopped)
    assert sum(1 for m in model.measurements if m.status == "valid") == model.counts()[0]
    assert sum(model.counts()) == len(model.measurements) - len(stopped)
    # it never wins and is not a candidate for the best speedup
    assert model.best_speedup() is None or all(m.speedup != 0.8 for m in model._valid())
    assert any(b.stopped_slow for b in model.batches)
    timed = dict(model.summary_tiles())["Timed runs"]
    assert "2 stopped: too slow" in timed


def test_a_stopped_slow_run_renders_as_at_most_and_not_as_invalid() -> None:
    from matplotlib.figure import Figure

    model = ProgressModel.from_events(_stopped_slow_stream())
    figure = Figure(figsize=(8, 6), layout="constrained")
    render(figure, model)
    step: Any = figure.axes[0]
    stopped = next(c for c in step.collections if c.get_label() == "stopped: slower than accepted (at most)")
    assert len(stopped.get_offsets()) == 2
    # at the speedup the stop time allows at most, not at the bottom edge where invalid batches sit
    assert sorted(float(y) for _x, y in stopped.get_offsets()) == [0.8, 0.83]
    texts = [t.get_text() for t in step.texts]
    assert any("stopped: slower than accepted (> 25 s)" in t for t in texts)
    # the stopped batch is not drawn as an invalid one
    assert sum(1 for t in texts if t == "invalid") == 1
    # compact figure: the short label
    compact = Figure(figsize=(6, 3.6), layout="constrained")
    render(compact, model)
    compact_step: Any = compact.axes[0]
    assert any(t.get_text() == "> 25s" for t in compact_step.texts)
