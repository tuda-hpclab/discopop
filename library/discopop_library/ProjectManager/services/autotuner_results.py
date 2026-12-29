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
from typing import Any, Dict, List, Optional, Tuple

from discopop_library.ProjectManager.services.apply_transaction import write_json_atomically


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
    result: Dict[str, Any] = _read_results(dot_dp_path).get(configuration, {})
    return result


def _read_results(dot_dp_path: str) -> Dict[str, Any]:
    try:
        with open(autotuner_results_path(dot_dp_path), "r") as f:
            results: Dict[str, Any] = json.load(f)
        return results
    except (json.JSONDecodeError, OSError):
        return {}


class PreviousResults:
    """The results before a given combination is only checked: the autotuner stores such a combination as the best one
    of the configuration, even if it is slower than the sequential program or than the result of an earlier search."""

    def __init__(self, dot_dp_path: str) -> None:
        self._dot_dp_path = dot_dp_path
        self._path = autotuner_results_path(dot_dp_path)
        self._results = _read_results(dot_dp_path)
        self._times = _modification_times(self._path)
        patterns = _modification_times(os.path.join(dot_dp_path, "explorer", "patterns.json"))
        # the ids of an older result belong to other suggestions
        self._outdated = self._times is not None and patterns is not None and self._times[1] < patterns[1]

    def restore_unless_better(self, configuration: str, is_good: bool) -> None:
        """Bring the previous result of ``configuration`` back (or remove the new one if there was none), unless the
        checked combination ``is_good`` and faster."""
        results = _read_results(self._dot_dp_path)
        previous = self._results.get(configuration)
        new = results.get(configuration)
        if new is None or new == previous:
            return
        if is_good and (previous is None or self._outdated or _is_faster(new, previous)):
            return
        if previous is None:
            del results[configuration]
        else:
            results[configuration] = previous
        if results:
            write_json_atomically(self._path, results)
        else:
            os.remove(self._path)
        if results and self._outdated and self._times is not None:
            os.utime(self._path, ns=self._times)  # still outdated


def _is_faster(new: Dict[str, Any], previous: Dict[str, Any]) -> bool:
    # speedups of different machines say nothing about each other
    same_machine = new.get("machine") == previous.get("machine")
    return same_machine and float(new.get("speedup") or 0) >= float(previous.get("speedup") or 0)


def _modification_times(path: str) -> Optional[Tuple[int, int]]:
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_atime_ns, status.st_mtime_ns
