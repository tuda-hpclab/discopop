# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Tests for the optional deadline of the coordinate descent (used by the fallback of -A 7)."""

import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest

from discopop_library.EmpiricalAutotuning import search_clock
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.optimization import coordinate_descent_combination as cdc
from discopop_library.HostpotLoader.HotspotType import HotspotType


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def time(self) -> float:
        return self.now


@pytest.fixture
def descent(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    clock = _Clock()
    evaluated: List[Set[int]] = []

    def evaluate(config: Set[int], *_args: Any) -> Tuple[float, bool]:
        evaluated.append(set(config))
        clock.now += 10.0  # every measurement takes ten seconds
        return 100.0 - 10.0 * len(config), True

    monkeypatch.setattr(cdc, "_evaluate", evaluate)
    monkeypatch.setattr(search_clock, "now", clock.time)
    monkeypatch.setattr(
        cdc,
        "get_patterns_by_hotspot_type",
        lambda _dr, _hi: {HotspotType.YES: [1], HotspotType.MAYBE: [2, 3, 4], HotspotType.NO: []},
    )
    monkeypatch.setattr(cdc, "show_info_stats", lambda _stats, _logger: None)
    return {"clock": clock, "evaluated": evaluated}


def _run(deadline: Optional[float] = None) -> None:
    cdc.execute_coordinate_descent_combination(
        object(),  # type: ignore[arg-type]
        {},
        logging.getLogger("test_descent"),
        3600,
        SimpleNamespace(execution_result=ExecutionResult(100.0, 0, True, True)),  # type: ignore[arg-type]
        SimpleNamespace(hotspot_types="yes,maybe"),  # type: ignore[arg-type]
        30.0,
        [],
        None,  # type: ignore[arg-type]
        deadline=deadline,
    )


def test_without_a_deadline_the_descent_runs_to_convergence(descent: Dict[str, Any]) -> None:
    _run()
    # the initial configuration, a pass that adds 2, 3 and 4 (and toggles 1 off: worse), and a pass without gain
    assert len(descent["evaluated"]) > 3
    assert descent["clock"].now > 1030.0


def test_no_measurement_starts_that_cannot_end_before_the_deadline(descent: Dict[str, Any]) -> None:
    deadline = descent["clock"].now + 35.0
    _run(deadline)
    # three measurements of ten seconds fit (the last ends at 30); a fourth would end at 40
    assert len(descent["evaluated"]) == 3
    assert descent["clock"].now <= deadline


def test_a_deadline_that_has_passed_measures_nothing(descent: Dict[str, Any]) -> None:
    _run(descent["clock"].now - 1.0)
    assert descent["evaluated"] == []
