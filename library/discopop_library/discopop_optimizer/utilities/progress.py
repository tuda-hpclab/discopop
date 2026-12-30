# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Tells a program that reads the output (the GUI), what the optimizer is doing (option ``--progress-events``)."""

import json
from typing import Any

PROGRESS_PREFIX = "@@OPT_PROGRESS "

# in the order of the execution
LOADING, GRAPH, SELECTION, SAVING = "loading", "graph", "selection", "saving"
PHASES = {
    LOADING: "Load the data",
    GRAPH: "Build the optimization graph",
    SELECTION: "Select the loops",
    SAVING: "Save the results",
}

_is_enabled = False


def enable(is_enabled: bool) -> None:
    global _is_enabled
    _is_enabled = is_enabled


def report_phase(phase: str) -> None:
    _emit(event="phase", phase=phase)


def report_step(change: str, share: float) -> None:
    """share: predicted time of the best solution, relative to the sequential program"""
    _emit(event="step", change=change, share=share)


def _emit(**event: Any) -> None:
    if _is_enabled:
        print(PROGRESS_PREFIX + json.dumps(event), flush=True)
