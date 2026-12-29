# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The processes in which the local executor builds candidates in parallel (``--local-workers``).

They only build: a run is timed, and nothing else may run on the machine meanwhile. Processes, not threads, as applying
patches changes the working directory; started with ``spawn``, as the threads of the progress bars may hold locks.
"""

from __future__ import annotations

import multiprocessing
import os
import signal
import sys
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from multiprocessing.queues import SimpleQueue
from multiprocessing.synchronize import Event
from typing import Collection, Optional, Set, Tuple

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.executor import Job, JobResult, StateCallback, run_job
from discopop_library.GlobalLogger.setup import setup_logger

_POLL_SECONDS = 0.1


class BuildWorkers:
    def __init__(self, arguments: AutotunerArguments, count: int) -> None:
        context = multiprocessing.get_context("spawn")
        self._states: SimpleQueue[Tuple[int, str]] = context.SimpleQueue()
        self._cancelled = context.Event()
        self._pool = ProcessPoolExecutor(
            count, context, initializer=_start_worker, initargs=(arguments, self._states, self._cancelled)
        )

    def submit(self, index: int, job: Job, copy_id: int, slot: int, deadline: Optional[float]) -> Future[JobResult]:
        """Run ``job``, the one at ``index`` of its stage. Raises BrokenProcessPool if a worker has died."""
        # this may start a process: it must not end with a traceback if Ctrl-C comes before it is a group of its own
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            return self._pool.submit(_run, index, job, copy_id, slot, deadline)
        finally:
            signal.signal(signal.SIGINT, previous)

    def wait(self, futures: Collection[Future[JobResult]], on_state: StateCallback) -> Set[Future[JobResult]]:
        """Wait until at least one job has ended; all states it entered have been reported then."""
        while True:
            done = wait(futures, timeout=_POLL_SECONDS, return_when=FIRST_COMPLETED).done
            while not self._states.empty():
                on_state(*self._states.get())
            if done:
                return done

    def cancel(self) -> None:
        """Interrupt the running jobs, which clean up behind themselves; close() waits for that."""
        self._cancelled.set()

    def close(self) -> None:
        self._pool.shutdown()


# what a worker process got when it was started
_worker: Tuple[AutotunerArguments, SimpleQueue[Tuple[int, str]], Event]


def _start_worker(arguments: AutotunerArguments, states: SimpleQueue[Tuple[int, str]], cancelled: Event) -> None:
    global _worker
    _worker = (arguments, states, cancelled)
    # a process group of its own: an interrupt reaches the worker and the scripts it runs exactly once, through
    # BuildWorkers.cancel, whether it came from a terminal (whole group), the GUI or a signal to the tuner alone
    os.setpgrp()
    # sent to the other workers if one has died: their scripts must not go on writing to the build trees
    signal.signal(signal.SIGTERM, lambda _number, _frame: os.killpg(0, signal.SIGKILL))
    setup_logger(arguments)
    threading.Thread(target=_watch, args=(cancelled,), daemon=True).start()


def _watch(cancelled: Event) -> None:
    """Interrupt this worker and its scripts when the stage is cancelled; end them if the tuner is gone."""
    tuner = multiprocessing.parent_process()
    assert tuner is not None
    while not cancelled.wait(_POLL_SECONDS):
        if not tuner.is_alive():
            os.killpg(0, signal.SIGKILL)
    os.killpg(0, signal.SIGINT)


def _run(index: int, job: Job, copy_id: int, slot: int, deadline: Optional[float]) -> JobResult:
    arguments, states, cancelled = _worker
    # SIGINT is ignored between the jobs
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        if cancelled.is_set():
            raise KeyboardInterrupt
        return run_job(arguments, job, lambda: copy_id, lambda state: states.put((index, state)), deadline, slot)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        sys.stdout.flush()
