# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from discopop_library.EmpiricalAutotuning.output import progress
from discopop_library.EmpiricalAutotuning.output.progress import (
    PROGRESS_PREFIX,
    DebugStatEntry,
    ProgressList,
    ProgressReporter,
    count_outcomes,
    get_active_reporter,
    set_active_reporter,
)


def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, "r") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_reporter_emits_stdout_and_jsonl(tmp_path: Path, capsys: "pytest.CaptureFixture[str]") -> None:
    jsonl = os.path.join(tmp_path, "progress.jsonl")
    reporter = ProgressReporter("tiny", jsonl)
    reporter.baseline(10.0, True, 8)
    reporter.measurement([3, 7], 4.0, 0, True, True)
    reporter.close()

    # stdout: one tagged line per event, parseable as JSON after the prefix
    out_lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(PROGRESS_PREFIX)]
    assert len(out_lines) == 2
    parsed = [json.loads(ln[len(PROGRESS_PREFIX) :]) for ln in out_lines]
    assert parsed[0]["event"] == "baseline"
    assert parsed[0]["config"] == "tiny"

    # jsonl mirrors stdout
    events = _read_jsonl(jsonl)
    assert [e["event"] for e in events] == ["baseline", "measurement"]


def test_measurement_speedup_relative_to_baseline(tmp_path: Path) -> None:
    reporter = ProgressReporter("tiny", os.path.join(tmp_path, "p.jsonl"))
    reporter.baseline(10.0, True, 8)
    reporter.measurement([3], 4.0, 0, True, True)
    reporter.close()
    events = _read_jsonl(os.path.join(tmp_path, "p.jsonl"))
    measurement = events[1]
    assert measurement["speedup"] == 2.5  # 10.0 / 4.0
    assert measurement["index"] == 1
    assert measurement["suggestions"] == [3]


def test_measurement_speedup_none_before_baseline(tmp_path: Path) -> None:
    reporter = ProgressReporter("tiny", os.path.join(tmp_path, "p.jsonl"))
    reporter.measurement([3], 4.0, 0, True, True)
    reporter.close()
    events = _read_jsonl(os.path.join(tmp_path, "p.jsonl"))
    assert events[0]["speedup"] is None


def test_progress_list_emits_on_append(tmp_path: Path, capsys: "pytest.CaptureFixture[str]") -> None:
    reporter = ProgressReporter("tiny", os.path.join(tmp_path, "p.jsonl"))
    reporter.baseline(10.0, True, 8)
    set_active_reporter(reporter)
    try:
        stats = ProgressList()
        stats.append(([3, 7], 5.0, 0, True, True, "/tmp/x", []))
        assert len(stats) == 1  # behaves like a list
    finally:
        set_active_reporter(None)
        reporter.close()

    events = _read_jsonl(os.path.join(tmp_path, "p.jsonl"))
    assert events[-1]["event"] == "measurement"
    assert events[-1]["suggestions"] == [3, 7]
    assert events[-1]["speedup"] == 2.0  # 10.0 / 5.0


def test_progress_list_is_noop_without_active_reporter() -> None:
    set_active_reporter(None)
    assert get_active_reporter() is None
    stats = ProgressList()
    stats.append(([1], 1.0, 0, True, True, "/tmp/x", []))  # must not raise
    assert len(stats) == 1


def test_count_outcomes() -> None:
    debug_stats: List[DebugStatEntry] = [
        ([], 10.0, 0, True, True, "p0", []),  # valid
        ([1], 5.0, 0, True, True, "p1", []),  # valid
        ([2], 6.0, 0, False, True, "p2", []),  # invalid (result check failed)
        ([3], 7.0, 0, True, False, "p3", []),  # invalid (tsan failed)
        ([4], 1.0, 1, False, False, "p4", []),  # failed (non-zero return code)
        ([5], 0.0, 0, False, False, "p5", [5]),  # not applied (patch did not apply)
    ]
    assert count_outcomes(debug_stats) == (2, 2, 1, 1)


def test_generation_event_carries_the_measured_average(tmp_path: Path) -> None:
    jsonl = os.path.join(tmp_path, "progress.jsonl")
    reporter = ProgressReporter("tiny", jsonl)
    reporter.generation(2, 3.0, 2.0, 2.7, 17, generation_avg_fitness=1.25)
    reporter.close()

    event = _read_jsonl(jsonl)[0]
    assert event["event"] == "generation"
    assert event["avg_fitness"] == 2.0
    assert event["generation_avg_fitness"] == 1.25


def test_generation_event_omits_the_measured_average_when_unknown(tmp_path: Path) -> None:
    jsonl = os.path.join(tmp_path, "progress.jsonl")
    reporter = ProgressReporter("tiny", jsonl)
    reporter.generation(0, 1.0, 1.0, 1.0, 3)
    reporter.close()

    assert "generation_avg_fitness" not in _read_jsonl(jsonl)[0]


def test_events_carry_amdahl_bounds(capsys: pytest.CaptureFixture[str]) -> None:
    from discopop_library.Amdahl.model import SuggestionRegion

    reporter = ProgressReporter("cfg")
    reporter.baseline(10.0, True, 4)
    reporter.set_regions({1: SuggestionRegion(1, 1, 10, 20, 0.5)})
    reporter.measurement([1], 5.0, 0, True, True)
    reporter.measurement([7], 5.0, 0, True, True)  # unknown suggestion
    events = [json.loads(line.split(PROGRESS_PREFIX)[1]) for line in capsys.readouterr().out.splitlines()]
    known, unknown = events[1], events[2]
    assert known["parallel_fraction"] == 0.5
    assert known["amdahl_ceiling"] == round(1 / (0.5 + 0.5 / 4), 4)
    assert known["amdahl_limit"] == 2.0
    assert unknown["amdahl_ceiling"] is None and unknown["amdahl_limit"] is None


def test_amdahl_bounds_use_nesting_and_the_iteration_cap(capsys: pytest.CaptureFixture[str]) -> None:
    from discopop_library.Amdahl.model import SuggestionRegion

    reporter = ProgressReporter("cfg")
    reporter.baseline(10.0, True, 8)
    outer = SuggestionRegion(1, 1, 10, 50, 0.5, "1:1", frozenset({"1:100"}), 11)
    reporter.set_regions({1: outer, 2: SuggestionRegion(2, 1, 120, 130, 0.25, "1:100")})
    bounds = reporter.amdahl_bounds([1, 2])
    assert bounds["parallel_fraction"] == 0.5
    assert bounds["amdahl_ceiling"] == round(1 / (0.5 + 0.5 * 2 / 11), 4)
    assert bounds["amdahl_limit"] == round(1 / (0.5 + 0.5 / 11), 4)
    assert reporter.amdahl_regions([1, 2]) == [{"share": 0.5, "iterations": 11}]
    assert reporter.amdahl_regions([9]) is None
    assert ProgressReporter("cfg").amdahl_regions([1]) is None


def test_ceiling_events_carry_config_and_contract_fields(tmp_path: Path) -> None:
    jsonl = os.path.join(tmp_path, "p.jsonl")
    reporter = ProgressReporter("large", jsonl)
    reporter.baseline(10.0, True, 16)
    assert reporter.measurement_count == 0
    reporter.measurement([1], 5.0, 0, True, True)
    assert reporter.measurement_count == 1
    reporter.ceiling_plan("large", "tiny", 16, [{"id": 1, "share": 0.4, "gain": 1.5}], [7], None, None)
    reporter.compile_check([1], True, 1.23456, [])
    reporter.correctness_check([1], "tiny", False, 1, True, 0.4, [1])
    reporter.ceiling_batch(1, [1], [], 1.5, None, None, None, None, "excluded", None, [])
    reporter.ceiling_suspects([2], True, 1.2, 2.0)
    reporter.ceiling_stop("headroom", 12.345, 3600.0, 4, 2, 1, {"compile": [3]})
    reporter.ceiling_stop("budget", 99.0, 100.0, 4, 2, 1, {}, False)
    reporter.close()
    events = _read_jsonl(jsonl)
    by_kind = {e["event"]: e for e in events}
    stops = [e for e in events if e["event"] == "ceiling_stop"]
    # ``complete`` is optional (streams of older versions have none) and False when a limit ended the search
    assert "complete" not in stops[0] and stops[1]["complete"] is False
    for kind in [
        "ceiling_plan",
        "compile_check",
        "correctness_check",
        "ceiling_batch",
        "ceiling_suspects",
        "ceiling_stop",
    ]:
        assert by_kind[kind]["config"] == "large"
    assert by_kind["ceiling_plan"]["budget_s"] is None and by_kind["ceiling_plan"]["fallback"] is None
    assert by_kind["ceiling_plan"]["target_config"] == "large" and by_kind["ceiling_plan"]["without_share"] == [7]
    assert by_kind["compile_check"]["seconds"] == 1.235
    assert by_kind["correctness_check"]["excluded"] == [1] and by_kind["correctness_check"]["tsan"] is True
    batch = by_kind["ceiling_batch"]
    assert batch["measured_gain"] is None and batch["expected_gain"] == 1.5 and batch["suspects"] == []
    assert stops[0]["excluded"] == {"compile": [3]} and stops[0]["spent_s"] == 12.35


@pytest.mark.parametrize("interactive", [True, False])
def test_the_events_are_not_printed_on_an_interactive_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], interactive: bool
) -> None:
    monkeypatch.setattr(progress, "supports_redrawing", lambda _stream: interactive)
    reporter = ProgressReporter("tiny", str(tmp_path / "progress.jsonl"))
    reporter.baseline(1.0, True, 2)
    reporter.close()
    assert (PROGRESS_PREFIX in capsys.readouterr().out) != interactive
    assert "baseline" in (tmp_path / "progress.jsonl").read_text()
