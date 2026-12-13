# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The blocked loops (unsure suggestions) for the suggestion table, without a toolkit.

A blocked loop is a loop which only a few dependencies between its iterations keep from being suggested
(``explorer/unsure_suggestions.json``, see ``design/blocker_resolution.md``). It has no patch and is *not* a
:class:`~discopop_library.ProjectManager.services.suggestions.SuggestionInfo`: the suggestions are what the apply paths
(Execute, the auto-tuner, the patch browser, ...) work on, and keeping the blocked loops in a type of their own, which
none of them accepts, is what keeps them away from there. Nothing here writes a file or reads ``patch_generator`` beyond
its listing; a blocked loop whose approval was published (so it is a suggestion with a patch now) is left out.
"""

import os
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from discopop_library.ProjectManager.plots import demangle
from discopop_library.ProjectManager.services import suggestions
from discopop_library.ProjectManager.services.patches import discover_suggestion_ids

UNSURE_FILE = ("explorer", "unsure_suggestions.json")
MISSING = "—"


@dataclass(frozen=True)
class BlockerRow:
    """One blocker: a dependency between iterations, with the statements it connects and the data involved."""

    type: str = ""  # RAW / WAR / WAW / ...
    source: str = ""  # "file.cpp:12"
    sink: str = ""
    variables: Tuple[str, ...] = ()
    origin: str = ""  # "static" / "dynamic" / ...

    @property
    def edge(self) -> str:
        return (self.source or MISSING) + " -> " + (self.sink or MISSING)


@dataclass(frozen=True)
class BlockedLoop:
    id: str
    pattern_type: str = ""
    file_name: str = ""
    file_path: str = ""
    start_line: int = 0
    end_line: int = 0
    function: str = ""
    hotness: str = ""  # "YES" / "MAYBE" / "NO", "" if unknown
    blockers: Tuple[BlockerRow, ...] = ()
    # the explorer recorded only loops with at most this many blockers (--unsure-max-blockers), 0 if unknown
    max_blockers: int = 0

    @property
    def location(self) -> str:
        if not self.file_name or self.start_line <= 0:
            return ""
        return f"{self.file_name}:{self.start_line}"


def max_blockers_note(max_blockers: int) -> str:
    """The note on what is recorded at all."""
    limit = f"at most {max_blockers} blocker{'' if max_blockers == 1 else 's'}" if max_blockers > 0 else "few blockers"
    return (
        f"Only loops with {limit} are recorded (explorer option --unsure-max-blockers); a loop with more is not "
        "listed. Blocked loops have no patch and are never applied."
    )


def _location(value: Any, file_mapping: Dict[int, str]) -> str:
    file_id, line = suggestions._split_location(value)
    if file_id < 0:
        return ""
    path = file_mapping.get(file_id)
    return (path.rsplit("/", 1)[-1] if path else str(file_id)) + ":" + str(line)


def _rows(entry: Dict[str, Any], file_mapping: Dict[int, str]) -> Tuple[BlockerRow, ...]:
    rows = []
    for blocker in entry.get("blockers") or []:
        if not isinstance(blocker, dict):
            continue
        # the name of the variable, the memory region of an access that has none
        variables = sorted(
            {
                str(a.get("variable") or a.get("memory_region"))
                for a in (blocker.get("accesses") or [])
                if isinstance(a, dict) and (a.get("variable") or a.get("memory_region"))
            }
        )
        rows.append(
            BlockerRow(
                str(blocker.get("type") or ""),
                _location(blocker.get("source_line"), file_mapping),
                _location(blocker.get("sink_line"), file_mapping),
                tuple(variables),
                str(blocker.get("origin") or ""),
            )
        )
    return tuple(rows)


_CACHE_LIMIT = 8
_cache: Dict[str, Tuple[Tuple[Any, ...], Tuple[BlockedLoop, ...]]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def load_blocked_loops(dot_dp: str) -> List[BlockedLoop]:
    """The blocked loops, ordered by id; empty without a readable ``unsure_suggestions.json``. Cached like
    :func:`~discopop_library.ProjectManager.services.suggestions.load_suggestions` (hotness is not cheap)."""
    key = suggestions.suggestions_fingerprint(dot_dp)
    with _cache_lock:
        cached = _cache.get(dot_dp)
    if cached is not None and cached[0] == key:
        return list(cached[1])
    loops = _load(dot_dp)
    with _cache_lock:
        if len(_cache) >= _CACHE_LIMIT and dot_dp not in _cache:
            _cache.pop(next(iter(_cache)))
        _cache[dot_dp] = (key, tuple(loops))
    return loops


def _is_stale(dot_dp: str, path: str) -> bool:
    """The explorer writes the file only on request and never removes it, and writes it after ``patterns.json``: a
    file older than that belongs to an earlier run, its ids may name other loops now."""
    try:
        patterns = os.stat(os.path.join(dot_dp, "explorer", "patterns.json")).st_mtime_ns
        return os.stat(path).st_mtime_ns < patterns
    except OSError:
        return False


def _load(dot_dp: str) -> List[BlockedLoop]:
    path = os.path.join(dot_dp, *UNSURE_FILE)
    if _is_stale(dot_dp, path):
        return []
    data = suggestions._read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("suggestions"), list):
        return []
    # published approvals are suggestions with a patch: the table shows them as such
    published = set(discover_suggestion_ids(dot_dp))
    entries = {
        str(e["pattern_id"]): e
        for e in data["suggestions"]
        if isinstance(e, dict) and e.get("pattern_id") is not None and str(e["pattern_id"]) not in published
    }
    if not entries:
        return []
    max_blockers = data.get("max_blockers")
    file_mapping = suggestions._read_file_mapping(dot_dp)
    hotness = suggestions._hotness_by_suggestion(dot_dp, {sid: _with_region_end(e) for sid, e in entries.items()})
    functions = {sid: suggestions._function_name(entry) for sid, entry in entries.items()}
    demangle.prefetch(name for name in functions.values() if name)
    loops = []
    for suggestion_id in sorted(entries, key=_order):
        entry = entries[suggestion_id]
        file_id, start_line = suggestions._split_location(entry.get("start_line"))
        end_line = suggestions._split_location(entry.get("end_line"))[1]
        region = entry.get("region")
        if isinstance(region, dict) and isinstance(region.get("end_line"), int):
            end_line = region["end_line"]
        file_path = file_mapping.get(file_id, "")
        pattern_type = str(entry.get("type") or "do_all")
        function = functions[suggestion_id]
        loops.append(
            BlockedLoop(
                id=suggestion_id,
                pattern_type=suggestions.PATTERN_TYPE_NAMES.get(pattern_type, pattern_type),
                file_name=os.path.basename(file_path),
                file_path=file_path,
                start_line=start_line,
                end_line=end_line,
                function=demangle.demangle(function) if function else "",
                hotness=hotness.get(suggestion_id, ""),
                blockers=_rows(entry, file_mapping),
                max_blockers=max_blockers if isinstance(max_blockers, int) and max_blockers > 0 else 0,
            )
        )
    return loops


def _with_region_end(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The entry with the end of the loop's region as ``end_line``: the unsure suggestion ends in the CU of the loop
    header, so its own end line would not cover the loop body a hotspot region lies in."""
    region = entry.get("region")
    file_id = suggestions._split_location(entry.get("start_line"))[0]
    if isinstance(region, dict) and isinstance(region.get("end_line"), int) and file_id >= 0:
        return {**entry, "end_line": f"{file_id}:{region['end_line']}"}
    return entry


def _order(suggestion_id: str) -> Tuple[int, str]:
    return (int(suggestion_id), "") if suggestion_id.isdigit() else (1 << 62, suggestion_id)


def blocked_detail_fields(loop: BlockedLoop) -> List[Tuple[str, str]]:
    """The (label, value) rows of the detail pane of a blocked loop; unknown values are left out. The blockers are
    shown as a table of their own."""
    count = len(loop.blockers)
    optional: List[Tuple[str, Optional[str]]] = [
        ("Pattern", loop.pattern_type),
        ("File", loop.file_path),
        ("Lines", f"{loop.start_line}-{loop.end_line}" if loop.start_line > 0 else ""),
        ("Function", loop.function),
        ("Hotness", loop.hotness),
        ("Blockers", f"{count} (no patch: blocked by dependencies between iterations)"),
    ]
    return [("Blocked loop", loop.id)] + [(label, value) for label, value in optional if value]
