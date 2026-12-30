# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
import json
from pathlib import Path
from typing import List

import pytest

from discopop_library.discopop_optimizer.utilities.progress import PHASE_TIMES_FILE, PHASES
from discopop_library.ProjectManager.services.prediction_progress import PredictionProgress


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> List[float]:
    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])
    return now


def _store(dot_dp: Path, content: str) -> None:
    (dot_dp / "optimizer").mkdir()
    (dot_dp / "optimizer" / PHASE_TIMES_FILE).write_text(content)


def test_the_times_of_the_last_prediction_are_expected(tmp_path: Path, clock: List[float]) -> None:
    _store(tmp_path, json.dumps(dict.fromkeys(PHASES, 10.0)))
    progress = PredictionProgress(str(tmp_path))
    assert progress.get_share() == 0 and progress.get_remaining_time() == 60
    clock[0] += 5
    assert progress.get_share() == pytest.approx(0.45 / 6) and progress.get_remaining_time() == 55
    clock[0] += 995  # the next step has not begun
    assert 0.99 / 6 < progress.get_share() < 1 / 6 and progress.get_remaining_time() == 50


def test_the_expectation_follows_the_speed_of_the_finished_steps(tmp_path: Path, clock: List[float]) -> None:
    _store(tmp_path, json.dumps(dict.fromkeys(PHASES, 10.0)))
    progress = PredictionProgress(str(tmp_path))
    clock[0] += 20
    progress.enter(list(PHASES)[1])
    assert progress.get_share() == pytest.approx(1 / 6) and progress.get_remaining_time() == 100
    clock[0] += 10
    assert progress.get_share() == pytest.approx(1.45 / 6) and progress.get_remaining_time() == 90


@pytest.mark.parametrize("content", [None, "{", "[]", '{"loading": 1}', json.dumps(dict.fromkeys(PHASES, None))])
def test_the_remaining_time_of_a_first_prediction_is_unknown(tmp_path: Path, clock: List[float], content: str) -> None:
    if content is not None:
        _store(tmp_path, content)
    progress = PredictionProgress(str(tmp_path))
    shares = []
    for phase in PHASES:
        progress.enter(phase)
        clock[0] += 3
        shares.append(progress.get_share())
    assert shares == sorted(shares) and 0 < shares[0] and shares[-1] < 1 and progress.get_remaining_time() is None


def test_steps_without_duration(tmp_path: Path, clock: List[float]) -> None:
    _store(tmp_path, json.dumps(dict.fromkeys(PHASES, 0)))
    progress = PredictionProgress(str(tmp_path))
    progress.enter(list(PHASES)[-1])
    assert 0 < progress.get_share() < 1
