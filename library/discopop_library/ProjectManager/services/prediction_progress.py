# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""How far the running prediction is. The optimizer only reports when it reaches a step; how long a step takes is known
from the last prediction of the project."""

import json
import os
import time
from typing import Dict, Optional

from discopop_library.discopop_optimizer.utilities.progress import PHASE_TIMES_FILE, PHASES

# s; only their relations matter, they are adapted to the speed of the finished steps
_TYPICAL_TIMES = dict(zip(PHASES, (6.0, 2.0, 2.5, 2.0, 1.5, 12.0)))


class PredictionProgress:
    def __init__(self, dot_dp: str) -> None:
        previous = _read_times(dot_dp)
        self._times = previous or _TYPICAL_TIMES
        self._is_known = previous is not None
        self.phase = next(iter(PHASES))
        self._start = self._phase_start = time.monotonic()

    def enter(self, phase: str) -> None:
        self.phase = phase
        self._phase_start = time.monotonic()

    def get_share(self) -> float:
        """Never reaches a step which has not begun: one that takes longer than expected slows down."""
        expected = self._times[self.phase]
        ratio = (time.monotonic() - self._phase_start) / (expected * self._get_factor())
        done = 0.9 * ratio if ratio < 1 else 1 - 0.1 / ratio
        return (self._sum_before() + done * expected) / sum(self._times.values())

    def get_remaining_time(self) -> Optional[float]:
        """In s. None if it is not known, i.e. for the first prediction."""
        if not self._is_known:
            return None
        elapsed = (time.monotonic() - self._phase_start) / self._get_factor()
        later = sum(self._times.values()) - self._sum_before() - self._times[self.phase]
        return (max(self._times[self.phase] - elapsed, 0) + later) * self._get_factor()

    def _sum_before(self) -> float:
        phases = list(PHASES)
        return sum(self._times[phase] for phase in phases[: phases.index(self.phase)])

    def _get_factor(self) -> float:
        """How much longer the finished steps took than expected."""
        expected = self._sum_before()
        return max((self._phase_start - self._start) / expected, 0.1) if expected > 0 else 1.0


def _read_times(dot_dp: str) -> Optional[Dict[str, float]]:
    try:
        with open(os.path.join(dot_dp, "optimizer", PHASE_TIMES_FILE)) as f:
            data = json.load(f)
        # a step may take no time at all
        return {phase: max(float(data[phase]), 0.01) for phase in PHASES}
    except (OSError, ValueError, KeyError, TypeError):
        return None
