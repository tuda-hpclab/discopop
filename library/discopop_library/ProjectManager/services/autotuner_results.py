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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from discopop_library.ProjectManager.services.apply_transaction import write_json_atomically
from discopop_library.ProjectManager.services.patches import discover_suggestion_ids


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


@dataclass(frozen=True)
class SearchResult:
    """What the autotuner found for a configuration."""

    exists: bool = False
    suggestions: Tuple[str, ...] = ()
    speedup: Optional[float] = None
    machine: str = ""  # the cluster it was measured on; empty: this computer
    # the ids can belong to other loops now, or are gone
    is_outdated: bool = False


def read_search_result(dot_dp_path: str, configuration: str) -> SearchResult:
    entry = _read_result(dot_dp_path, configuration)
    if not entry:
        return SearchResult()
    suggestions = tuple(read_autotuner_applied_suggestions(dot_dp_path, configuration))
    speedup = entry.get("speedup")
    return SearchResult(
        True,
        suggestions,
        float(speedup) if isinstance(speedup, (int, float)) else None,
        read_autotuner_machine(dot_dp_path, configuration),
        _are_patterns_newer(dot_dp_path) or not set(suggestions) <= set(discover_suggestion_ids(dot_dp_path)),
    )


def _are_patterns_newer(dot_dp_path: str) -> bool:
    try:
        patterns_time = os.path.getmtime(os.path.join(dot_dp_path, "explorer", "patterns.json"))
        return patterns_time > os.path.getmtime(autotuner_results_path(dot_dp_path))
    except OSError:
        return False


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
    """The results before the speedup of a given combination is measured: the autotuner stores such a combination as the
    best one of the configuration, although its output is not checked and an earlier search may have found a better one.
    The progress of that search is kept as well, for its charts.
    """

    def __init__(self, dot_dp_path: str) -> None:
        self._dot_dp_path = dot_dp_path
        self._path = autotuner_results_path(dot_dp_path)
        self._results = _read_results(dot_dp_path)
        self._times = _modification_times(self._path)
        self._progress_path = Path(dot_dp_path, "auto_tuner", "progress.jsonl")
        self._progress = self._progress_path.read_bytes() if self._progress_path.is_file() else None

    def restore(self, configuration: str) -> None:
        """Bring the previous result of ``configuration`` back, or remove the new one if there was none."""
        if self._progress is not None:
            self._progress_path.write_bytes(self._progress)
        else:
            self._progress_path.unlink(missing_ok=True)
        results = _read_results(self._dot_dp_path)
        previous = self._results.get(configuration)
        if results.get(configuration) == previous:
            return
        if previous is None:
            del results[configuration]
        else:
            results[configuration] = previous
        if not results:
            os.remove(self._path)
            return
        write_json_atomically(self._path, results)
        if self._times is not None:
            os.utime(self._path, ns=self._times)  # results older than the suggestions stay outdated


def _modification_times(path: str) -> Optional[Tuple[int, int]]:
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_atime_ns, status.st_mtime_ns
