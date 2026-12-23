# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""What the autotuner stored in ``<dot_dp>/auto_tuner/results.json``."""

import json
import os
from typing import Any, Dict, List


def autotuner_results_path(dot_dp_path: str) -> str:
    return os.path.join(dot_dp_path, "auto_tuner", "results.json")


def autotuner_results_exist(dot_dp_path: str) -> bool:
    return os.path.exists(autotuner_results_path(dot_dp_path))


def read_autotuner_applied_suggestions(dot_dp_path: str, configuration: str) -> List[str]:
    """The suggestion ids the autotuner selected for ``configuration``, in the stored order.

    Empty when there are no results, they cannot be read, or they hold nothing for the configuration.
    """
    return [str(s) for s in _read_result(dot_dp_path, configuration).get("applied_suggestions", [])]


def read_autotuner_machine(dot_dp_path: str, configuration: str) -> str:
    """The cluster the selection of ``configuration`` was measured on; empty: this computer (or no result)."""
    return str(_read_result(dot_dp_path, configuration).get("machine", ""))


def _read_result(dot_dp_path: str, configuration: str) -> Dict[str, Any]:
    try:
        with open(autotuner_results_path(dot_dp_path), "r") as f:
            result: Dict[str, Any] = json.load(f).get(configuration, {})
        return result
    except (json.JSONDecodeError, OSError):
        return {}
