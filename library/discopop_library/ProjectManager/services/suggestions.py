# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""What the suggestion table of the GUI shows: one row per suggestion, without a toolkit.

The suggestion ids are the directory names below ``<dot_dp>/patch_generator`` (see :mod:`patches`); they equal the
``pattern_id`` of the entry in ``<dot_dp>/explorer/patterns.json`` the patch generator wrote the patches for. The
other columns are read from that entry, ``FileMapping.txt`` and the hotspot results. Whatever is missing or
unreadable leaves the corresponding fields empty; nothing here raises.
"""

import ast
import json
import logging
import os
import threading
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

from discopop_library.BlockerResolution.modes import (
    CHANGES_OUTSIDE_BLOCKERS,
    MODE_DESCRIPTIONS,
    MODES,
    UNPROVEN_ASSUMPTIONS,
    mode_of_record,
)
from discopop_library.BlockerResolution.modes import normalize as normalize_differences
from discopop_library.HostpotLoader.HotspotLoaderArguments import HotspotLoaderArguments
from discopop_library.HostpotLoader.HotspotType import HotspotType
from discopop_library.HostpotLoader.hostpot_loader import run as load_hotspots
from discopop_library.HostpotLoader.utilities import get_patterns_by_hotspot_type
from discopop_library.PatchApplicator.outside_project import find_outside_project_targets
from discopop_library.ProjectManager.plots import demangle
from discopop_library.ProjectManager.services.patches import PATCH_GENERATOR_DIRECTORY, discover_suggestion_ids

logger = logging.getLogger("Suggestions")

# the keys below "patterns" of patterns.json and the short names shown for them
PATTERN_TYPE_NAMES = {
    "do_all": "doall",
    "reduction": "reduction",
    "task": "task",
    "merged_pattern": "merged",
    "optimizer_output": "optimizer",
}

# the marker of a suggestion an LLM agent approved and the user put into use (BlockerResolution/publish.py, MARKER_FILE;
# not imported, as that pulls in the whole check); such a suggestion is not in patterns.json but in
# explorer/unsure_suggestions.json
AGENT_APPROVED_MARKER = "agent_approved.json"
AGENT_APPROVED_SUFFIX = " (agent-approved)"
AGENT_APPROVED_NOTE = "approved by an LLM agent, not by DiscoPoP's analysis"

# the origin filter of the suggestion tables: DiscoPoP's own suggestions, or the approvals of the blocker resolution,
# all of them or those of one mode (BlockerResolution/modes.py)
ORIGIN_ALL = "All origins"
ORIGIN_DISCOPOP = "DiscoPoP"
ORIGIN_AGENT = "Agent-approved"
ORIGIN_AGENT_MODE = "Agent-approved: "
# the blocked loops (services/blocked_loops.py) are no suggestions: only this choice shows them, "All origins" does not
ORIGIN_BLOCKED = "Blocked"

_HOTNESS_NAMES = {HotspotType.YES: "YES", HotspotType.MAYBE: "MAYBE", HotspotType.NO: "NO"}


@dataclass(frozen=True)
class SuggestionInfo:
    id: str  # the name of the patch_generator directory
    pattern_type: str = ""
    file_name: str = ""
    file_path: str = ""
    start_line: int = 0
    end_line: int = 0
    pragma: str = ""
    function: str = ""
    hotness: str = ""  # "YES" / "MAYBE" / "NO", "" if unknown
    variables: Tuple[Tuple[str, str], ...] = ()  # (label, value) of the data sharing clauses that are not empty
    # the files the patches modify that lie outside the project; they are only applied on explicit request
    outside_files: Tuple[str, ...] = ()
    # published by the blocker resolution: it rests on this assumption of an LLM agent, not on DiscoPoP's analysis
    agent_approved: bool = False
    agent_assumption: str = ""
    # of an approval: how far its results may differ (modes.py), "" if its marker does not say
    agent_mode: str = ""
    agent_differences: str = ""
    # it changes code for problems that are no listed blockers (relaxed mode)
    agent_changes_outside: bool = False
    # the assumptions of an optimistic approval which the code does not show
    agent_unproven: Tuple[str, ...] = ()

    @property
    def location(self) -> str:
        """``file.cpp:20``, or ``""`` if the location is unknown."""
        if not self.file_name or self.start_line <= 0:
            return ""
        return f"{self.file_name}:{self.start_line}"


def _read_json(path: str) -> Optional[Any]:
    try:
        with open(path, "r") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _read_file_mapping(dot_dp: str) -> Dict[int, str]:
    mapping: Dict[int, str] = {}
    try:
        with open(os.path.join(dot_dp, "FileMapping.txt"), "r") as f:
            lines = f.read().splitlines()
    except (OSError, ValueError):
        return mapping
    for line in lines:
        file_id, _, path = line.partition("\t")
        if file_id.strip().isdigit() and path.strip():
            mapping[int(file_id)] = path.strip()
    return mapping


def _read_patterns(dot_dp: str) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    """Map every pattern id (as string) of patterns.json to (pattern type, entry); the first entry of an id wins."""
    data = _read_json(os.path.join(dot_dp, "explorer", "patterns.json"))
    result: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    if not isinstance(data, dict) or not isinstance(data.get("patterns"), dict):
        return result
    for key, entries in data["patterns"].items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, str):  # entries may be stored as JSON strings
                try:
                    entry = json.loads(entry)
                except ValueError:
                    continue
            if isinstance(entry, dict) and "pattern_id" in entry:
                result.setdefault(str(entry["pattern_id"]), (PATTERN_TYPE_NAMES.get(key, str(key)), entry))
    return result


def _split_location(value: Any) -> Tuple[int, int]:
    """``"<file id>:<line>"`` to (file id, line), (-1, 0) if malformed."""
    try:
        file_id, line = str(value).split(":")[:2]
        return int(file_id), int(line)
    except ValueError:
        return -1, 0


def _as_list(value: Any) -> List[Any]:
    """A list-valued field, which older results stored as the string representation of a list."""
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.startswith("["):
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _function_name(entry: Dict[str, Any]) -> str:
    """The first of the ``affected_functions`` (``"<file id>:<line>:<name>"``), without its location."""
    for function in _as_list(entry.get("affected_functions")):
        parts = str(function).split(":", 2)
        if len(parts) == 3 and parts[2]:
            return parts[2]
    return ""


def _attached_hotspot_type(entry: Dict[str, Any]) -> Optional[HotspotType]:
    value = entry.get("hotspot_type")
    try:
        if isinstance(value, str) and not value.isdigit():
            return HotspotType[value.upper()]
        return HotspotType(int(value)) if value is not None else None
    except (KeyError, ValueError, TypeError):
        return None


class _PatternView:
    """The part of a patterns.json entry :func:`get_patterns_by_hotspot_type` reads."""

    def __init__(self, entry: Dict[str, Any]) -> None:
        self.applicable_pattern = True  # it has a patch directory, so it is applicable on its own
        self.standalone_pattern = True
        self.start_line = str(entry.get("start_line", ""))
        self.end_line = str(entry.get("end_line", ""))
        self.hotspot_type = _attached_hotspot_type(entry)


class _PatternStorageView:
    def __init__(self, patterns: Dict[int, _PatternView]) -> None:
        self._patterns = patterns

    def get_pattern_ids(self) -> List[int]:
        return list(self._patterns)

    def get_pattern_from_id(self, pattern_id: int) -> _PatternView:
        return self._patterns[pattern_id]


def _hotness_by_suggestion(dot_dp: str, entries: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """The hotness bucket of each suggestion, classified like the patch repair and the auto-tuner do it.

    Empty without hotspot results. A suggestion no hotspot region matches has no bucket either.
    """
    patterns: Dict[int, _PatternView] = {}
    for suggestion_id, entry in entries.items():
        if suggestion_id.isdigit() and _split_location(entry.get("start_line"))[0] >= 0:
            if _split_location(entry.get("end_line"))[0] >= 0:
                patterns[int(suggestion_id)] = _PatternView(entry)
    if not patterns:
        return {}
    try:
        arguments = HotspotLoaderArguments("WARNING", False, False, dot_dp, True, False, True, True, True)
        hotspot_information = load_hotspots(arguments)
        if not hotspot_information:
            return {}
        by_type = get_patterns_by_hotspot_type(
            SimpleNamespace(patterns=_PatternStorageView(patterns)),  # type: ignore[arg-type]
            hotspot_information,
        )
    except Exception as e:  # corrupt hotspot files must not break the suggestion table
        logger.warning("could not classify the suggestions by hotspot: %s", e)
        return {}
    result: Dict[str, str] = {}
    for hotspot_type in (HotspotType.YES, HotspotType.MAYBE, HotspotType.NO):  # the patch repair's priority
        for pattern_id in by_type.get(hotspot_type, []):
            result.setdefault(str(pattern_id), _HOTNESS_NAMES[hotspot_type])
    return result


def _clause(entry: Dict[str, Any], key: str) -> str:
    return ", ".join(str(item) for item in _as_list(entry.get(key)))


def _stat_key(path: str) -> Tuple[int, int]:
    try:
        stat = os.stat(path)
    except OSError:
        return (-1, -1)
    return (stat.st_mtime_ns, stat.st_size)


def _patch_directory_key(dot_dp: str) -> Tuple[Any, ...]:
    """The listing of ``patch_generator`` with the modification time of every suggestion directory."""
    root = os.path.join(dot_dp, PATCH_GENERATOR_DIRECTORY)
    entries: List[Tuple[str, int]] = []
    try:
        with os.scandir(root) as scanner:
            for entry in scanner:
                try:
                    entries.append((entry.name, entry.stat().st_mtime_ns))
                except OSError:
                    continue
    except OSError:
        return ()
    return tuple(sorted(entries))


def _cache_key(dot_dp: str) -> Tuple[Any, ...]:
    return (
        _stat_key(os.path.join(dot_dp, "explorer", "patterns.json")),
        _stat_key(os.path.join(dot_dp, "hotspot_detection", "Hotspots.json")),
        _stat_key(os.path.join(dot_dp, "FileMapping.txt")),
        _stat_key(os.path.join(dot_dp, "explorer", "unsure_suggestions.json")),
        _patch_directory_key(dot_dp),
    )


def suggestions_fingerprint(dot_dp: str) -> Tuple[Any, ...]:
    """Changes whenever the suggestions :func:`load_suggestions` returns may change, also by a program other than the
    GUI (e.g. ``discopop_blocker_resolution`` publishing or withdrawing approvals from a terminal). Cheap: stat calls
    and one listing of ``patch_generator``."""
    return _cache_key(dot_dp)


_CACHE_LIMIT = 8
_cache: Dict[str, Tuple[Tuple[Any, ...], Tuple[SuggestionInfo, ...]]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def load_suggestions(dot_dp: str) -> List[SuggestionInfo]:
    """One :class:`SuggestionInfo` per suggestion with patches, ordered like ``discover_suggestion_ids``.

    The result is cached per ``dot_dp`` and reused as long as ``explorer/patterns.json``, the hotspot results,
    ``FileMapping.txt`` and the listing of ``patch_generator`` keep their modification times and sizes: several
    selectors ask on every ``PatternsChanged`` and classifying the hotspots is not cheap.
    """
    key = _cache_key(dot_dp)
    with _cache_lock:
        cached = _cache.get(dot_dp)
    if cached is not None and cached[0] == key:
        return list(cached[1])
    infos = _load_suggestions(dot_dp)
    with _cache_lock:
        if len(_cache) >= _CACHE_LIMIT and dot_dp not in _cache:
            _cache.pop(next(iter(_cache)))
        _cache[dot_dp] = (key, tuple(infos))
    return infos


def _load_suggestions(dot_dp: str) -> List[SuggestionInfo]:
    ids = discover_suggestion_ids(dot_dp)
    if not ids:
        return []
    patterns = _read_patterns(dot_dp)
    file_mapping = _read_file_mapping(dot_dp)
    entries = {suggestion_id: patterns[suggestion_id][1] for suggestion_id in ids if suggestion_id in patterns}
    # the suggestions the blocker resolution published: their marker, and the loop of their unsure suggestion
    markers: Dict[str, Dict[str, Any]] = {}
    for suggestion_id in ids:
        if suggestion_id not in patterns:
            marker = _read_json(os.path.join(dot_dp, PATCH_GENERATOR_DIRECTORY, suggestion_id, AGENT_APPROVED_MARKER))
            if isinstance(marker, dict):
                markers[suggestion_id] = marker
    unsure = _read_unsure(dot_dp) if markers else {}
    approved_entries = {sid: unsure[sid] for sid in markers if sid in unsure}
    # classified together and by the same entries the auto-tuner searches (EmpiricalAutotuning/agent_approved.py), so
    # that the Hotness column agrees with the order in which the tuner tries them
    hotness = _hotness_by_suggestion(dot_dp, {**entries, **approved_entries})
    outside = find_outside_project_targets(dot_dp, ids)

    raw_functions = {
        suggestion_id: _function_name(entry) for suggestion_id, entry in {**entries, **approved_entries}.items()
    }
    demangle.prefetch(name for name in raw_functions.values() if name)

    infos: List[SuggestionInfo] = []
    for suggestion_id in ids:
        if suggestion_id not in patterns:
            if suggestion_id in markers:
                function = raw_functions.get(suggestion_id, "")
                infos.append(
                    _agent_approved(
                        suggestion_id,
                        markers[suggestion_id],
                        unsure.get(suggestion_id),
                        file_mapping,
                        outside,
                        hotness=hotness.get(suggestion_id, ""),
                        function=demangle.demangle(function) if function else "",
                    )
                )
                continue
            infos.append(SuggestionInfo(id=suggestion_id, outside_files=tuple(outside.get(suggestion_id, ()))))
            continue
        pattern_type, entry = patterns[suggestion_id]
        file_id, start_line = _split_location(entry.get("start_line"))
        end_line = _split_location(entry.get("end_line"))[1]
        file_path = file_mapping.get(file_id, "")
        variables = tuple(
            (label, text)
            for label, key in (
                ("Private", "private"),
                ("First private", "first_private"),
                ("Last private", "last_private"),
                ("Shared", "shared"),
                ("Reduction", "reduction"),
            )
            if (text := _clause(entry, key))
        )
        function = raw_functions[suggestion_id]
        infos.append(
            SuggestionInfo(
                id=suggestion_id,
                pattern_type=pattern_type,
                file_name=os.path.basename(file_path),
                file_path=file_path,
                start_line=start_line,
                end_line=end_line,
                pragma=str(entry.get("pragma") or ""),
                function=demangle.demangle(function) if function else "",
                hotness=hotness.get(suggestion_id, ""),
                variables=variables,
                outside_files=tuple(outside.get(suggestion_id, ())),
            )
        )
    return infos


def _read_unsure(dot_dp: str) -> Dict[str, Dict[str, Any]]:
    """The entries of explorer/unsure_suggestions.json by pattern id (as a string)."""
    data = _read_json(os.path.join(dot_dp, "explorer", "unsure_suggestions.json"))
    if not isinstance(data, dict) or not isinstance(data.get("suggestions"), list):
        return {}
    return {str(e["pattern_id"]): e for e in data["suggestions"] if isinstance(e, dict) and "pattern_id" in e}


def _agent_approved(
    suggestion_id: str,
    marker: Dict[str, Any],
    entry: Optional[Dict[str, Any]],
    file_mapping: Dict[int, str],
    outside: Dict[str, List[str]],
    hotness: str = "",
    function: str = "",
) -> SuggestionInfo:
    """A suggestion the blocker resolution published: the loop of its unsure suggestion, marked as agent-approved."""
    entry = entry or {}
    file_id, start_line = _split_location(entry.get("start_line"))
    region = entry.get("region")
    end_line = _split_location(entry.get("end_line"))[1]
    if isinstance(region, dict) and isinstance(region.get("end_line"), int):
        end_line = region["end_line"]
    file_path = file_mapping.get(file_id, "")
    pattern_type = str(entry.get("type") or "do_all")
    kinds = normalize_differences(marker.get("result_differences"))
    mode = str(marker.get("mode") or "") or (mode_of_record(marker) or "")
    suffix = AGENT_APPROVED_SUFFIX if not mode else AGENT_APPROVED_SUFFIX[:-1] + ", " + mode + ")"
    return SuggestionInfo(
        id=suggestion_id,
        pattern_type=PATTERN_TYPE_NAMES.get(pattern_type, pattern_type) + suffix,
        file_name=os.path.basename(file_path),
        file_path=file_path,
        start_line=start_line,
        end_line=end_line,
        pragma=str(entry.get("pragma") or ""),
        function=function,
        hotness=hotness,
        outside_files=tuple(outside.get(suggestion_id, ())),
        agent_approved=True,
        agent_assumption=str(marker.get("assumption") or ""),
        agent_mode=mode,
        agent_differences=(", ".join(kinds) or "none") if kinds is not None else "",
        agent_changes_outside=bool(marker.get(CHANGES_OUTSIDE_BLOCKERS)),
        agent_unproven=tuple(
            str(u.get("assumption") or "") for u in (marker.get(UNPROVEN_ASSUMPTIONS) or []) if isinstance(u, dict)
        ),
    )


def agent_approved_note(info: SuggestionInfo) -> str:
    """The note of a suggestion an LLM agent approved (empty for all others)."""
    if not info.agent_approved:
        return ""
    note = AGENT_APPROVED_NOTE
    if info.agent_mode:
        note += "; mode " + info.agent_mode + " (" + MODE_DESCRIPTIONS.get(info.agent_mode, "") + ")"
    if info.agent_differences and info.agent_differences != "none":
        note += ", the results may differ by " + info.agent_differences
    if info.agent_changes_outside:
        note += ", it also changes code outside the loop for problems that are no listed blockers"
    if info.agent_unproven:
        note += ", it rests on assumptions the code does not show: " + "; ".join(info.agent_unproven)
    return note + "; it assumes: " + (info.agent_assumption or "(nothing stated)")


def origin_of(info: SuggestionInfo) -> str:
    """the origin filter choice a suggestion belongs to most narrowly"""
    if not info.agent_approved:
        return ORIGIN_DISCOPOP
    return ORIGIN_AGENT_MODE + info.agent_mode if info.agent_mode else ORIGIN_AGENT


def origin_choices(infos: Sequence[SuggestionInfo], blocked: bool = False) -> List[str]:
    """The choices of the origin filter for ``infos``: all, DiscoPoP's own, the approvals and each mode present, and
    with ``blocked`` loops the choice that shows them. Only all if every suggestion is DiscoPoP's and nothing is
    blocked: there is nothing to tell apart then."""
    choices = [ORIGIN_ALL]
    if any(info.agent_approved for info in infos):
        modes = {info.agent_mode for info in infos if info.agent_approved and info.agent_mode}
        choices += [ORIGIN_DISCOPOP, ORIGIN_AGENT] + [ORIGIN_AGENT_MODE + m for m in MODES if m in modes]
    if blocked:
        choices.append(ORIGIN_BLOCKED)
    return choices


def matches_origin(info: SuggestionInfo, choice: str) -> bool:
    if choice == ORIGIN_BLOCKED:  # a suggestion is never blocked
        return False
    if choice in ("", ORIGIN_ALL):
        return True
    if choice == ORIGIN_AGENT:
        return info.agent_approved
    return origin_of(info) == choice


def suggestion_detail_fields(info: SuggestionInfo) -> List[Tuple[str, str]]:
    """The (label, value) rows of the detail pane of a suggestion; unknown values are left out."""
    fields: List[Tuple[str, str]] = [("Suggestion", info.id)]
    optional = [
        ("Pattern", info.pattern_type),
        ("File", info.file_path),
        ("Lines", f"{info.start_line}-{info.end_line}" if info.start_line > 0 else ""),
        ("Function", info.function),
        ("Hotness", info.hotness),
        ("Pragma", info.pragma),
    ]
    fields.extend((label, value) for label, value in optional if value)
    fields.extend(info.variables)
    if info.outside_files:
        fields.append(("Outside the project", outside_files_note(info)))
    if info.agent_approved:
        fields.append(("Agent-approved", agent_approved_note(info)))
    return fields


def outside_files_note(info: SuggestionInfo) -> str:
    """The note of a suggestion that patches files outside the project (empty for all others)."""
    if not info.outside_files:
        return ""
    return "targets files outside the project: " + ", ".join(info.outside_files)
