# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Maps suggestions to the share of the program's runtime they parallelize.

Two inputs: the *extents* of the suggestions (file, first and last line, a loop's suggestion extended to the end
of the loop) and the region runtimes of ``hotspot_detection/Hotspots.json``.

The extents come from the explorer's detection result. Decoding ``detection_result_dump.json`` takes minutes and
many times its size in memory (gigabytes for a large program), so the explorer also writes the extents into the
small ``suggestion_extents.json`` next to the dump. It records the size and modification time of the dump it was
made from, which tell whether it is current. Readers that must stay responsive (the GUI) only use that file
(:func:`load_regions` without ``allow_decode``); a detection result of an older explorer is extracted once, in a
process of its own: ``python -m discopop_library.Amdahl.regions --extract-extents <.discopop>``.

Besides the lines, an extent records what the Amdahl model needs to see nesting through calls and loop iteration
caps (see ``model.py``): the function containing the suggestion, the functions that are called only from inside
its region, and the average iteration count of its loop.

The runtimes are read on every call, so new hotspot measurements never require the dump.
"""

import argparse
import json
import os
import sys
from bisect import bisect_left, bisect_right
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from discopop_library.Amdahl.model import SuggestionExtent, SuggestionRegion, without_iteration_cap
from discopop_library.HostpotLoader.detailed_hotspot_loader import (
    HotspotRegionInfo,
    hotspots_json_path,
    load_detailed_hotspots,
)
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType

EXTENTS_NAME = "suggestion_extents.json"
# 1: file and lines only (still read); 2: also function, exclusive callees and iterations
EXTENTS_FORMAT = 2
READABLE_FORMATS = (1, 2)
# pattern types whose suggestion parallelizes the iterations of a loop
LOOP_PATTERN_TYPES = ("do_all", "reduction")
DUMP_NAME = "detection_result_dump.json"

EXTRACT_COMMAND_HINT = "python -m discopop_library.Amdahl.regions --extract-extents <.discopop directory>"


def dump_path_of(dot_dp: str) -> str:
    """The detection result dump the explorer writes by default."""
    return os.path.join(dot_dp, "explorer", DUMP_NAME)


def extents_path_of(dump_path: str) -> str:
    """The extents file belonging to the dump ``dump_path`` (next to it)."""
    return os.path.join(os.path.dirname(os.path.abspath(dump_path)), EXTENTS_NAME)


# ── the regions ──────────────────────────────────────────────────────────────


def program_runtime(hotspots: Sequence[HotspotRegionInfo]) -> Optional[float]:
    """Runtime of the whole program: ``main``'s longest run, else the longest region."""
    mains = [h.max_val for h in hotspots if h.node_type == HotspotNodeType.FUNCTION and h.name == "main"]
    candidates = mains if mains else [h.max_val for h in hotspots]
    best = max(candidates, default=0.0)
    return best if best > 0 else None


def _hotspot_at(hotspots: Sequence[HotspotRegionInfo], file_id: int, line: int) -> Optional[HotspotRegionInfo]:
    matches = [h for h in hotspots if h.file_id == file_id and h.start_line == line]
    if not matches:
        return None
    # prefer loops (suggestions mostly sit on loops), then the longest-running entry
    matches.sort(key=lambda h: (h.node_type != HotspotNodeType.LOOP, -h.max_val))
    return matches[0]


def _position(node: Any) -> Optional[Tuple[int, int]]:
    """``(file_id, line)`` of the node's first line, None if it has none. The file is the one of the source line
    (``source_file_id``) where known: a function defined in a header carries the id of the file it was compiled in."""
    try:
        file_id, line = str(node.start_position()).split(":")[:2]
        source_file_id = getattr(node, "source_file_id", None)
        return (source_file_id if isinstance(source_file_id, int) else int(file_id)), int(line)
    except (IndexError, ValueError):
        return None


class _CallGraph:
    """Functions and the calls between them, built once per detection result.

    Call sites are kept per caller function with their position, so that the calls made from inside a region can
    be left out when asking what the rest of the program still reaches.
    """

    def __init__(self, pet: Any) -> None:
        # imported here: the library must not import the explorer when it is loaded
        from discopop_explorer.classes.PEGraph.FunctionNode import FunctionNode
        from discopop_explorer.classes.PEGraph.Node import Node
        from discopop_explorer.enums.EdgeType import EdgeType
        from discopop_explorer.functions.PEGraph.queries import edges, nodes

        # per file: (first line, last line, key), sorted
        by_file: Dict[int, List[Tuple[int, int, str]]] = {}
        self.names: Dict[str, str] = {}
        function_key: Dict[Any, str] = {}
        for function in nodes.all_nodes(pet, FunctionNode):
            position = _position(function)
            if position is None:
                continue
            key = str(position[0]) + ":" + str(position[1])
            function_key[function.id] = key
            self.names[key] = str(getattr(function, "name", ""))
            try:
                end_line = int(str(function.end_position()).split(":")[1])
            except (IndexError, ValueError):
                end_line = position[1]
            by_file.setdefault(position[0], []).append((position[1], end_line, key))
        for functions in by_file.values():
            functions.sort()
        self._by_file = by_file
        self._starts = {f: [start for start, _, _ in functions] for f, functions in by_file.items()}

        self.keys: Set[str] = set(function_key.values())
        # caller function -> [(file_id, line, callee)]
        self.sites: Dict[str, List[Tuple[int, int, str]]] = {}
        self.called: Set[str] = set()
        # the call sites of every file, sorted by line: [(line, callee)]
        file_sites: Dict[int, List[Tuple[int, str]]] = {}
        for node in nodes.all_nodes(pet, Node):
            for _, target, _ in edges.out_edges(pet, node.id, EdgeType.CALLSNODE):
                callee = function_key.get(target)
                position = _position(node)
                if callee is None or position is None:
                    continue
                caller = self.function_at(position[0], position[1])
                if caller is None:
                    continue
                self.sites.setdefault(caller, []).append((position[0], position[1], callee))
                self.called.add(callee)
                file_sites.setdefault(position[0], []).append((position[1], callee))
        for sites in file_sites.values():
            sites.sort()
        self._file_sites = file_sites
        self._site_lines = {f: [line for line, _ in sites] for f, sites in file_sites.items()}
        mains = sorted(k for k in self.keys if self.names.get(k) == "main")
        self.roots: List[str] = mains if mains else sorted(k for k in self.keys if k not in self.called)

    def function_at(self, file_id: int, line: int) -> Optional[str]:
        """Key of the innermost function whose lines contain ``file_id:line``."""
        functions = self._by_file.get(file_id)
        if not functions:
            return None
        best: Optional[Tuple[int, str]] = None
        # functions starting at or before the line; the innermost is the one with the smallest span
        for index in range(bisect_right(self._starts[file_id], line) - 1, -1, -1):
            start, end, key = functions[index]
            if end >= line and (best is None or end - start < best[0]):
                best = (end - start, key)
        return None if best is None else best[1]

    def exclusive_callees(self, file_id: int, start: int, end: int) -> FrozenSet[str]:
        """Functions reached through calls inside the lines ``start..end`` of ``file_id`` and only through them."""
        lines = self._site_lines.get(file_id, [])
        inside = self._file_sites.get(file_id, [])[bisect_left(lines, start) : bisect_right(lines, end)]
        if not inside:
            return frozenset()
        reached = self._reach([callee for _, callee in inside], None)
        outside = self._reach(self.roots, (file_id, start, end))
        return frozenset(reached - outside)

    def _reach(self, start: Sequence[str], skip: Optional[Tuple[int, int, int]]) -> Set[str]:
        """Functions reachable from ``start`` (themselves included), ignoring call sites inside ``skip``."""
        seen: Set[str] = set()
        stack = list(start)
        while stack:
            function = stack.pop()
            if function in seen:
                continue
            seen.add(function)
            for file_id, line, callee in self.sites.get(function, ()):
                if skip is not None and file_id == skip[0] and skip[1] <= line <= skip[2]:
                    continue
                if callee not in seen:
                    stack.append(callee)
        return seen


def suggestion_extents(detection_result: Any) -> Dict[int, SuggestionExtent]:
    """The source range of every suggestion of ``detection_result``: a suggestion on a loop reaches to the end of
    the longest loop starting at its first line. Also its function, the functions only it calls and, for a loop,
    the loop's average iteration count (see the module docstring)."""
    # imported here: the library must not import the explorer when it is loaded
    from discopop_explorer.classes.PEGraph.LoopNode import LoopNode
    from discopop_explorer.functions.PEGraph.queries.nodes import all_nodes

    loops: Dict[str, Any] = {}
    graph: Optional[_CallGraph] = None
    pet = getattr(detection_result, "pet", None)
    if pet is not None:
        for node in all_nodes(pet, LoopNode):
            key = str(node.start_position())
            previous = loops.get(key)
            if previous is None or _span(node) > _span(previous):
                loops[key] = node
        graph = _CallGraph(pet)

    result: Dict[int, SuggestionExtent] = {}
    for pattern_type in sorted(detection_result.patterns.__dict__):
        for pattern in detection_result.patterns.__dict__[pattern_type]:
            try:
                file_id = int(str(pattern.start_line).split(":")[0])
                start = int(str(pattern.start_line).split(":")[1])
                end = int(str(pattern.end_line).split(":")[1])
            except (IndexError, ValueError):
                continue
            loop = loops.get(str(pattern.start_line))
            iterations: Optional[int] = None
            if loop is not None:
                end = max(end, int(str(loop.end_position()).split(":")[1]))
                if pattern_type in LOOP_PATTERN_TYPES:
                    iterations = _iterations(loop)
            function: Optional[str] = None
            callees: FrozenSet[str] = frozenset()
            if graph is not None:
                function = graph.function_at(file_id, start)
                callees = graph.exclusive_callees(file_id, start, end) - {function or ""}
            result[int(pattern.pattern_id)] = SuggestionExtent(
                int(pattern.pattern_id), file_id, start, end, function, callees, iterations
            )
    return result


def _iterations(loop: Any) -> Optional[int]:
    data = getattr(loop, "loop_data", None)
    count = getattr(data, "average_iteration_count", None)
    return int(count) if isinstance(count, (int, float)) and count >= 1 else None


def regions_from_extents(
    extents: Dict[int, SuggestionExtent], hotspots: Sequence[HotspotRegionInfo]
) -> Dict[int, SuggestionRegion]:
    """Region and runtime share of every suggestion of ``extents``; the share is None if no hotspot region starts
    where the suggestion does (or there are no hotspot results)."""
    total = program_runtime(hotspots)
    result: Dict[int, SuggestionRegion] = {}
    for suggestion_id, extent in extents.items():
        hotspot = _hotspot_at(hotspots, extent.file_id, extent.start_line)
        share = None
        if hotspot is not None and total is not None:
            share = min(1.0, hotspot.max_val / total)
        result[suggestion_id] = SuggestionRegion(
            suggestion_id,
            extent.file_id,
            extent.start_line,
            extent.end_line,
            share,
            extent.function,
            extent.exclusive_callees,
            extent.iterations,
        )
    return result


def build_regions(
    detection_result: Any, hotspots: Sequence[HotspotRegionInfo], iteration_cap: bool = True
) -> Dict[int, SuggestionRegion]:
    """Region and runtime share of every suggestion of ``detection_result``; without ``iteration_cap`` the loops'
    iteration counts are ignored."""
    result = regions_from_extents(suggestion_extents(detection_result), hotspots)
    return result if iteration_cap else without_iteration_cap(result)


def _span(node: Any) -> int:
    return int(str(node.end_position()).split(":")[1]) - int(str(node.start_position()).split(":")[1])


# ── the extents file ─────────────────────────────────────────────────────────


def _file_identity(path: str) -> Optional[Tuple[int, int]]:
    """``(size, mtime_ns)`` of ``path``; None if it does not exist."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def write_suggestion_extents(dump_path: str, extents: Dict[int, SuggestionExtent]) -> str:
    """Write ``extents`` (made from the dump ``dump_path``, which must exist) next to the dump; returns the path.

    The file records the size and modification time of the dump: it is current only as long as they match.
    """
    identity = _file_identity(dump_path)
    if identity is None:
        raise FileNotFoundError(dump_path)
    path = extents_path_of(dump_path)
    content = {
        "format": EXTENTS_FORMAT,
        "dump": {"size": identity[0], "mtime_ns": identity[1]},
        "extents": {
            str(k): [e.file_id, e.start_line, e.end_line, e.function, sorted(e.exclusive_callees), e.iterations]
            for k, e in sorted(extents.items())
        },
    }
    temporary = path + ".tmp"
    with open(temporary, "w") as f:
        json.dump(content, f)
    os.replace(temporary, path)
    return path


def _extent_from_json(suggestion_id: int, v: List[Any]) -> SuggestionExtent:
    """An extent of a format 1 (three numbers) or format 2 file."""
    if len(v) < 6:
        return SuggestionExtent(suggestion_id, int(v[0]), int(v[1]), int(v[2]))
    return SuggestionExtent(
        suggestion_id,
        int(v[0]),
        int(v[1]),
        int(v[2]),
        None if v[3] is None else str(v[3]),
        frozenset(str(c) for c in v[4]),
        None if v[5] is None else int(v[5]),
    )


def read_suggestion_extents(dump_path: str) -> Optional[Dict[int, SuggestionExtent]]:
    """The extents belonging to the dump ``dump_path``; None if there is no extents file, it is unreadable, or it
    was made from another dump (or another version of it)."""
    identity = _file_identity(dump_path)
    if identity is None:
        return None
    try:
        with open(extents_path_of(dump_path), "r") as f:
            content = json.load(f)
        if content.get("format") not in READABLE_FORMATS:
            return None
        dump = content["dump"]
        if (int(dump["size"]), int(dump["mtime_ns"])) != identity:
            return None
        return {int(k): _extent_from_json(int(k), v) for k, v in content["extents"].items()}
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None


def needs_extraction(dot_dp: str) -> bool:
    """Whether there is a detection result dump without current extents (it was written by an older explorer). A
    format 1 file counts as current: it lacks the nesting and iteration data (the ceilings then ignore both), but
    decoding the dump again is too slow to force it."""
    dump_path = dump_path_of(dot_dp)
    return os.path.exists(dump_path) and read_suggestion_extents(dump_path) is None


def extract_suggestion_extents(dot_dp: str) -> Dict[int, SuggestionExtent]:
    """Decode the detection result dump of ``dot_dp`` and write its extents file. Slow and memory hungry (the
    detection result is decoded, without the callpath tree of the PET, which the extents do not need, see
    ``result_classes/loading.py``; the tree of the PET fails on any use): run it in a process of its own, never in the
    GUI."""
    from discopop_library.result_classes.loading import load_detection_result

    dump_path = dump_path_of(dot_dp)
    detection_result = load_detection_result(dump_path)
    extents = suggestion_extents(detection_result)
    write_suggestion_extents(dump_path, extents)
    return extents


# ── loading ──────────────────────────────────────────────────────────────────

# the parsed Hotspots.json of the last call, by (path, size, mtime_ns)
_hotspots_cache: Dict[Tuple[str, int, int], List[HotspotRegionInfo]] = {}


def _hotspots_of(dot_dp: str) -> List[HotspotRegionInfo]:
    path = os.path.abspath(hotspots_json_path(dot_dp))
    identity = _file_identity(path)
    if identity is None:
        return []
    key = (path, identity[0], identity[1])
    cached = _hotspots_cache.get(key)
    if cached is None:
        cached = load_detailed_hotspots(dot_dp)
        _hotspots_cache.clear()
        _hotspots_cache[key] = cached
    return cached


def regions_stamp(dot_dp: str) -> Tuple[Optional[Tuple[int, int]], ...]:
    """Changes whenever :func:`load_regions` may return something else (the dump, its extents file, the hotspot
    results): a key for callers that cache what they derive from the regions."""
    dump_path = dump_path_of(dot_dp)
    return (
        _file_identity(dump_path),
        _file_identity(extents_path_of(dump_path)),
        _file_identity(hotspots_json_path(dot_dp)),
    )


def load_regions(dot_dp: str, allow_decode: bool = False) -> Dict[int, SuggestionRegion]:
    """Suggestion regions of a ``.discopop`` folder.

    Returns an empty dict when there is no explorer result, and regions without a ``time_share`` when there is no
    hotspot result: callers then get no ceiling. Without current extents (a detection result of an older
    explorer), the result is empty too, unless ``allow_decode``: then the dump is decoded once and its extents are
    written (slow, memory hungry: not in the GUI process, see :func:`needs_extraction`).
    """
    dump_path = dump_path_of(dot_dp)
    if not os.path.exists(dump_path):
        return {}
    extents = read_suggestion_extents(dump_path)
    if extents is None:
        if not allow_decode:
            return {}
        extents = extract_suggestion_extents(dot_dp)
    return regions_from_extents(extents, _hotspots_of(dot_dp))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m discopop_library.Amdahl.regions",
        description="Write the suggestion extents (needed for the Amdahl ceilings) of an existing detection result.",
    )
    parser.add_argument(
        "--extract-extents",
        metavar="DOT_DISCOPOP",
        required=True,
        help="the .discopop directory whose explorer/" + DUMP_NAME + " is decoded",
    )
    arguments = parser.parse_args(argv)
    dot_dp = arguments.extract_extents
    if not os.path.exists(dump_path_of(dot_dp)):
        print("No detection result: " + dump_path_of(dot_dp) + " does not exist.", file=sys.stderr)
        return 1
    print("Decoding " + dump_path_of(dot_dp) + " ...", flush=True)
    extents = extract_suggestion_extents(dot_dp)
    print("Wrote the extents of " + str(len(extents)) + " suggestions to " + extents_path_of(dump_path_of(dot_dp)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
