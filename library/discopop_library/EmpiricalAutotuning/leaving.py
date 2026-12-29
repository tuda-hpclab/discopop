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

If the output is closed, i.e. the GUI is gone, the next print fails and leaves the search. After a Ctrl-C it does not:
the search ends with what it measured, without measuring anything more (:func:`stop_unwatched`).
"""

import os
import select
import signal
import sys
from contextlib import contextmanager
from typing import Any, Iterator, TextIO, cast

_leaving = False
_recorded = False
_running = False
# a Ctrl-C that is held back
_stop = False
_stopped = False
_output_dropped = False


class SearchLeft(BaseException):
    """The search was left. No KeyboardInterrupt: the searches catch that one and report their best result."""


def is_leaving() -> bool:
    return _leaving


def handle_signals() -> None:
    # whoever ignores them (nohup, a shell script for its background jobs) does so on purpose
    for number, handler in ((signal.SIGTERM, _leave), (signal.SIGHUP, _leave), (signal.SIGINT, _interrupt)):
        if signal.getsignal(number) != signal.SIG_IGN:
            signal.signal(number, handler)
    sys.stdout = cast(TextIO, _Output(sys.stdout))
    sys.stderr = cast(TextIO, _Output(sys.stderr))


class _Output:
    """A stream that, once the search was stopped, does without a reader."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    def write(self, text: str) -> int:
        try:
            return self._stream.write(text)
        except BrokenPipeError:
            self._go_on()
            return len(text)

    def flush(self) -> None:
        try:
            self._stream.flush()
        except BrokenPipeError:
            self._go_on()

    def _go_on(self) -> None:
        if not _stopped:
            raise
        drop_output()


def drop_output() -> None:
    """Nobody reads the output any more: further prints are no errors."""
    global _output_dropped
    _output_dropped = True
    with open(os.devnull, "w") as nowhere:
        os.dup2(nowhere.fileno(), 1)
        os.dup2(nowhere.fileno(), 2)


def _output_closed() -> bool:
    if _output_dropped:
        return True
    poll = select.poll()
    poll.register(1, 0)
    # of a pipe: its reader is gone
    return any(event & select.POLLERR for _, event in poll.poll(0))


def stop_unwatched() -> None:
    """End what a stopped search still measures (its best combination, once more) if nobody is there to see it, like a
    second Ctrl-C."""
    if _stopped and _output_closed():
        raise KeyboardInterrupt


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
    global _stop, _stopped
    _stopped = True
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
    finally:
        _recorded = _stop = False


@contextmanager
def running(active: bool = True) -> Iterator[None]:
    """The jobs of a stage run. With ``active`` False, a result is dealt with meanwhile, which a Ctrl-C must not
    interrupt; call :func:`raise_held` afterwards."""
    global _running
    before, _running = _running, active
    try:
        if active:
            raise_held()
        yield
    finally:
        _running = before


def raise_held() -> None:
    global _stop
    if _stop:
        _stop = False
        raise KeyboardInterrupt
