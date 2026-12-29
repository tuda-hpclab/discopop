# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The search of the autotuner that was left, crashed or killed, and can be resumed
(EmpiricalAutotuning/run_file.py)."""

import os
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import dataclass
from typing import List, Optional


@dataclass(frozen=True)
class UnfinishedSearch:
    configuration: str
    # "local", "slurm" or "cluster", and the name of the cluster
    executor: str
    cluster: str
    results: int
    # when something was recorded last (time.time())
    left_at: float

    def describe(self) -> str:
        place = {"local": "on this computer", "slurm": "with Slurm"}.get(self.executor, "on " + self.cluster)
        count = str(self.results) + (" result" if self.results == 1 else " results")
        count = count if self.results else "no result"
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.left_at))
        return f"Configuration {self.configuration}, {place}: {count} recorded, last active on {when}."


def unfinished_search(dot_dp_path: str) -> Optional[UnfinishedSearch]:
    """None also if the search is still running, or its record cannot be read (starting a new one says so)."""
    from discopop_library.EmpiricalAutotuning.run_file import ResumeError, RunFile

    path = os.path.join(dot_dp_path, "auto_tuner", "run.jsonl")
    if not os.path.exists(path):
        return None
    try:
        with closing(RunFile(dot_dp_path)) as run_file:
            if not run_file.worth_resuming:
                return None
            arguments = run_file.arguments
            return UnfinishedSearch(
                arguments["configuration"],
                arguments["executor"],
                arguments["cluster"],
                run_file.result_count,
                os.path.getmtime(path),
            )
    except (ResumeError, OSError):
        return None


def resume_command(dot_dp_path: str, log_level: str = "WARNING") -> List[str]:
    return _command(dot_dp_path) + ["--resume", "--log", log_level]


def discard(dot_dp_path: str) -> Optional[str]:
    """Give the search up; what went wrong, or None."""
    process = subprocess.run(
        _command(dot_dp_path) + ["--discard-unfinished"],
        cwd=dot_dp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return None if process.returncode == 0 else process.stdout.strip()


def _command(dot_dp_path: str) -> List[str]:
    return [sys.executable, "-m", "discopop_library.EmpiricalAutotuning", "--dot-dp-path", dot_dp_path]
