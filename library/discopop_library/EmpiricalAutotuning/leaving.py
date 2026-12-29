# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""How a search reacts to signals (design/autotuner_resume.md).

SIGINT (Ctrl-C, the GUI's Stop) ends the search with its best result. While it is recorded (:func:`recorded_stop`),
this happens only where the record says so, i.e. while a stage runs (:func:`running`): a KeyboardInterrupt anywhere else
could not be repeated by a replay. Until then it is held back.

SIGTERM (the GUI's Resume Later) and SIGHUP (a closed terminal) leave the search, to be resumed later. The programs that
are running are ended like by a Ctrl-C.
"""

import os
import signal
from contextlib import contextmanager
from typing import Any, Iterator

_leaving = False
_recorded = False
_running = False
_stop = False


class SearchLeft(BaseException):
    """The search was left. No KeyboardInterrupt: the searches catch that one and report their best result."""


def is_leaving() -> bool:
    return _leaving


def handle_signals() -> None:
    # whoever ignores them (nohup, a shell script for its background jobs) does so on purpose
    for number, handler in ((signal.SIGTERM, _leave), (signal.SIGHUP, _leave), (signal.SIGINT, _interrupt)):
        if signal.getsignal(number) != signal.SIG_IGN:
            signal.signal(number, handler)


def _leave(_number: int, _frame: Any) -> None:
    global _leaving
    if _leaving:
        return
    _leaving = True
    # a signal to this process does not reach the scripts, which a Ctrl-C in a terminal does
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if os.getpgrp() == os.getpid():
        os.killpg(0, signal.SIGINT)
    if _running:
        # everything that is running cleans up as after a Ctrl-C; Executor.run turns it into SearchLeft
        raise KeyboardInterrupt
    raise SearchLeft


def _interrupt(_number: int, _frame: Any) -> None:
    global _stop
    if _recorded and not _running and not _stop:
        _stop = True
        return
    _stop = False
    raise KeyboardInterrupt


@contextmanager
def recorded_stop() -> Iterator[None]:
    """Hold back a Ctrl-C while no stage runs; a second one is not held back."""
    global _recorded, _stop
    _recorded, _stop = True, False
    try:
        yield
    except BrokenPipeError:
        # the GUI was closed after the Ctrl-C: there is no next stage where it could take effect
        _raise_held()
        raise
    finally:
        _recorded = _stop = False


@contextmanager
def running(active: bool = True) -> Iterator[None]:
    """The jobs of a stage run. With ``active`` False, a result is dealt with meanwhile, which a Ctrl-C must not
    interrupt."""
    global _running
    before, _running = _running, active
    try:
        if active:
            _raise_held()
        yield
    finally:
        _running = before
        # also instead of an error: if the GUI was closed after the Ctrl-C, the next print fails
        if before:
            _raise_held()


def _raise_held() -> None:
    global _stop
    if _stop:
        _stop = False
        raise KeyboardInterrupt
