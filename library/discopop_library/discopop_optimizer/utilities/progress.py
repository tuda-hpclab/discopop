# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Tells a program that reads the output (the GUI), what the optimizer is doing (option ``--progress-events``)."""

import json
import os
import time
from typing import Dict

PROGRESS_PREFIX = "@@OPT_PROGRESS "

# in the order of the execution
LOADING, GRAPH, SELECTION, COSTS = "loading", "graph", "selection", "costs"
TRANSFERS, SAVING = "transfers", "saving"
PHASES = {
    LOADING: "Load the data",
    GRAPH: "Build the optimization graph",
    SELECTION: "Select the loops",
    COSTS: "Store the cost functions",
    TRANSFERS: "Calculate the data transfers",
    SAVING: "Save the results",
}
# the seconds every phase took, for the progress of the next run
PHASE_TIMES_FILE = "phase_times.json"

_is_enabled = False
_starts: Dict[str, float] = {}


def enable(is_enabled: bool) -> None:
    global _is_enabled
    _is_enabled = is_enabled
    _starts.clear()


def report_phase(phase: str) -> None:
    _starts[phase] = time.monotonic()
    if _is_enabled:
        print(PROGRESS_PREFIX + json.dumps({"event": "phase", "phase": phase}), flush=True)


def save_times(optimizer_dir: str) -> None:
    """At the end of the last phase."""
    if _is_enabled:
        ends = [*_starts.values(), time.monotonic()][1:]
        times = {phase: round(end - start, 2) for (phase, start), end in zip(_starts.items(), ends)}
        with open(os.path.join(optimizer_dir, PHASE_TIMES_FILE), "w") as f:
            json.dump(times, f)
