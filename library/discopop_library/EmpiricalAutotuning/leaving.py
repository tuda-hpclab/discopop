# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Leaving a search without ending it: it stays unfinished and can be resumed (design/autotuner_resume.md).

SIGTERM (the GUI) and SIGHUP (a closed terminal) end the running scripts like a Ctrl-C, so that everything cleans up
behind itself, but the search does not go on to its result as after a Ctrl-C.
"""

import os
import signal
from typing import Any

_leaving = False


class SearchLeft(BaseException):
    """The search was left. No KeyboardInterrupt: the searches catch that one and report their best result."""


def is_leaving() -> bool:
    return _leaving


def leave_on_signals() -> None:
    for number in (signal.SIGTERM, signal.SIGHUP):
        # nohup ignores SIGHUP on purpose
        if signal.getsignal(number) != signal.SIG_IGN:
            signal.signal(number, _leave)


def _leave(_number: int, _frame: Any) -> None:
    global _leaving
    if _leaving:
        return
    _leaving = True
    # a signal to this process does not reach the scripts, which a Ctrl-C in a terminal does
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if os.getpgrp() == os.getpid():
        os.killpg(0, signal.SIGINT)
    raise KeyboardInterrupt
