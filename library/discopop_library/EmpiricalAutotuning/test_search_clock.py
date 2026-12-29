# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import time
from typing import Any, Dict, Iterator, List

import pytest

from discopop_library.EmpiricalAutotuning import Autotuner, search_clock
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments


@pytest.fixture(autouse=True)
def real_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[Dict[str, float]]:
    """The time that passes, set by the test."""
    passed = {"s": 100.0}
    monkeypatch.setattr("time.monotonic", lambda: passed["s"])
    search_clock.start()
    yield passed
    monkeypatch.undo()
    search_clock.start()


def test_now_moves_only_at_a_tick(real_time: Dict[str, float]) -> None:
    real_time["s"] += 5.0
    assert search_clock.now() == 0.0 and search_clock.elapsed() == 5.0
    assert search_clock.tick() == 5.0
    real_time["s"] += 2.0
    assert search_clock.now() == 5.0 and search_clock.elapsed() == 7.0


def test_set_moves_both_and_elapsed_goes_on(real_time: Dict[str, float]) -> None:
    search_clock.set(3600.0)
    assert search_clock.now() == search_clock.elapsed() == 3600.0
    real_time["s"] += 4.0
    assert search_clock.now() == 3600.0 and search_clock.elapsed() == 3604.0


def test_wall_time_is_the_time_at_which_the_clock_reaches_the_value() -> None:
    search_clock.set(1000.0)
    wall = search_clock.wall_time(1060.0)
    assert wall is not None and wall - time.time() == pytest.approx(60.0, abs=5.0)
    assert search_clock.wall_time(None) is None


def _arguments(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> AutotunerArguments:
    monkeypatch.setattr(AutotunerArguments, "_AutotunerArguments__validate", lambda self: None)
    return AutotunerArguments("WARNING", False, "/p/.discopop", False, False, "c", None, False, 1, **kwargs)


@pytest.mark.parametrize("executor, limit", [("local", 3600), ("slurm", 0), ("cluster", 0)])
def test_the_default_time_limit_depends_on_the_executor(
    monkeypatch: pytest.MonkeyPatch, executor: str, limit: int
) -> None:
    assert _arguments(monkeypatch, executor=executor).search_time_limit == limit
    assert _arguments(monkeypatch, executor=executor, search_time_limit=7).search_time_limit == 7


def test_the_seed_is_in_the_arguments_before_the_search_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[Any] = []
    monkeypatch.setattr(Autotuner, "_run", lambda arguments, _executor: seen.append(arguments.seed))
    Autotuner.run(_arguments(monkeypatch, compile_only=True))
    Autotuner.run(_arguments(monkeypatch, seed=0, compile_only=True))
    assert isinstance(seen[0], int) and seen[1] == 0
