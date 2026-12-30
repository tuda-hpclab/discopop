# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""How far the measurement of the predicted selection is, from the events of the autotuner. No GUI toolkit is
imported."""

import time
from typing import Any, Callable, Dict, List, Sequence

_ACTIVITIES = {"preparing": "preparing", "building": "compiling", "running": "running", "validating": "checking"}
# the sequential program, the selection, and the selection once more at the end
_FIXED_RUNS = 3


class EvaluationProgress:
    """One run of the autotuner per configuration, which measures the same programs in each of them."""

    def __init__(
        self,
        configurations: Sequence[str],
        threads: int,
        further_threads: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``further_threads``: how many numbers of threads are measured besides ``threads``."""
        self._configurations = list(configurations)
        self._threads = threads
        self._runs = _FIXED_RUNS + further_threads  # per configuration
        self._clock = clock
        self._started = clock()
        self._index = 0
        self._finished = 0  # of the current configuration
        self._jobs: List[Dict[str, Any]] = []
        self._activity = "starting"

    @property
    def total(self) -> int:
        return self._runs * len(self._configurations)

    @property
    def finished(self) -> int:
        return self._index * self._runs + min(self._finished, self._runs)

    def enter(self, configuration: str) -> None:
        """The previous configuration has ended, maybe earlier than expected as it can not be measured."""
        self._index = self._configurations.index(configuration)
        self._finished = 0
        self._activity = "starting"

    def ingest(self, event: Dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "stage_started":
            self._jobs = event["jobs"]
        elif kind == "job_state" and event["job"] < len(self._jobs):
            state = str(event["state"])
            if state in _ACTIVITIES:
                self._activity = f"{_ACTIVITIES[state]} {self._describe(self._jobs[event['job']])}"
            elif "runtime" in event or state == "lost":  # it has ended
                self._finished += 1
            else:
                self._activity = "waiting"

    def _describe(self, job: Dict[str, Any]) -> str:
        if not job["suggestions"]:
            return "the sequential program"
        threads = int(job.get("threads", self._threads))
        return f"the selection with {threads} thread{'' if threads == 1 else 's'}"

    def describe(self) -> str:
        text = self._configurations[self._index]
        if len(self._configurations) > 1:
            text += f" ({self._index + 1} of {len(self._configurations)} configurations)"
        seconds = int(self._clock() - self._started)
        return f"{text}: {self._activity}… {self.finished} of {self.total} measurements done, {_format(seconds)}"


def _format(seconds: int) -> str:
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60}:{seconds % 60:02d} min"
