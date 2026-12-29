# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The time a search has been active. It moves only when the executor calls :func:`tick`, and these times are recorded
(run_file.py): a resumed search takes the same decisions as before."""

import time

_started = time.monotonic()
_now = 0.0


def start() -> None:
    set(0.0)


def set(value: float) -> None:
    """Go on from ``value``."""
    global _started, _now
    _started = time.monotonic() - value
    _now = value


def tick() -> float:
    global _now
    _now = elapsed()
    return _now


def now() -> float:
    """The time of the last tick, for all decisions of the searches."""
    return _now


def elapsed() -> float:
    """The time right now, for what is only displayed."""
    return time.monotonic() - _started
