# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Works on several suggestions at the same time (patch repair, blocker resolution).

The work waits for its agent almost all the time, so threads are enough. Every progress event and every result is
handed to the calling thread, which alone writes the results and prints."""

from __future__ import annotations

import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Generator, List, Protocol, Sequence, Tuple, TypeVar

# how many suggestions are worked on at the same time by default (--agent-jobs); agent calls wait for the model almost
# all the time, and more at once mostly run into its rate limits
DEFAULT_AGENT_JOBS = 4

Item = TypeVar("Item")
Result = TypeVar("Result")


class Emit(Protocol):
    """reports a progress event: its name and its fields"""

    def __call__(self, event: str, **fields: Any) -> None: ...


def run_jobs(
    items: Sequence[Item],
    work: Callable[[Item, Emit], Result],
    jobs: int,
    emit: Emit,
    cancel: threading.Event,
) -> Generator[Tuple[Item, Result], None, None]:
    """(item, work(item)) for every item, in the order they finish, at most ``jobs`` at the same time (0: all). One
    job runs them in the calling thread, one after another.

    ``emit`` is always called in the calling thread. If work raises, or the caller stops early (close the generator,
    e.g. with contextlib.closing), ``cancel`` is set, what has not started is dropped, and the generator returns only
    when no worker is left: work has to end soon once ``cancel`` is set."""
    jobs = min(jobs or len(items), len(items))
    if jobs <= 1:
        for item in items:
            yield item, work(item, emit)
        return

    # what the workers tell the calling thread, as functions it runs; those of a result or an error return or raise it
    messages: "queue.Queue[Callable[[], List[Tuple[Item, Result]]]]" = queue.Queue()

    def tell(event: str, **fields: Any) -> None:
        def message() -> List[Tuple[Item, Result]]:
            emit(event, **fields)
            return []

        messages.put(message)

    def worker(item: Item) -> None:
        if cancel.is_set():
            return
        try:
            result = work(item, tell)
        except BaseException as error:  # noqa: BLE001 - raised again in the calling thread
            failure = error

            def failed() -> List[Tuple[Item, Result]]:
                raise failure

            messages.put(failed)
        else:
            messages.put(lambda: [(item, result)])

    executor = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="agent_job")
    try:
        for item in items:
            executor.submit(worker, item)
        finished = 0
        while finished < len(items):
            for pair in messages.get()():
                finished += 1
                yield pair
    finally:
        cancel.set()
        executor.shutdown(wait=True, cancel_futures=True)
