# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The search clock: seconds the search has been active.

A replayed search has to take exactly the decisions of the recorded one, so decisions do not read a running clock:
:func:`now` only moves at :func:`tick`, which the executor calls at recorded points, and :func:`set`, with which a
replay moves to a recorded time.
"""

import time
from typing import Optional

# time.monotonic() at which the clock was at 0
_origin = time.monotonic()
_now = 0.0


def start() -> None:
    """Reset the clock to 0."""
    set(0.0)


def set(value: float) -> None:
    """Move the clock to ``value``, from where :func:`elapsed` goes on."""
    global _origin, _now
    _origin = time.monotonic() - value
    _now = value


def tick() -> float:
    """Move :func:`now` to the time that has really passed and return it."""
    global _now
    _now = elapsed()
    return _now


def now() -> float:
    """The time of the last tick, for all decisions and the durations they use."""
    return _now


def elapsed() -> float:
    """The time right now, for what is only reported; not for decisions."""
    return time.monotonic() - _origin


def wall_time(value: Optional[float]) -> Optional[float]:
    """The time.time() at which the clock reaches ``value``, as Stage.deadline expects it; None for None."""
    return None if value is None else time.time() + value - elapsed()
