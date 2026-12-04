# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The facts about an unsure suggestion, as the agent is shown them: its description, the loop and every blocker in
words. Facts only: nothing here proposes how a blocker could be resolved (design/blocker_resolution.md, §1)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

from discopop_library.BlockerResolution.unsure import Blocker, CallChain, Location, UnsureSuggestion

# lines shown around a blocker's statement outside the loop
CONTEXT_LINES = 6
# a loop longer than this is shown in part, around its blockers
MAX_LOOP_LINES = 200
# how far above the explorer's start line the `for` of a header spanning several lines is looked for
MAX_HEADER_LINES = 10

_FOR = re.compile(r"\bfor\s*\(")

_DEPENDENCY_WORDS = {
    "RAW": "reads data which {source} wrote in an earlier iteration",
    "WAW": "writes data which {source} also wrote in an earlier iteration",
    "WAR": "writes data which {source} read in an earlier iteration",
}
_ORIGIN_WORDS = {
    "dynamic": "observed during profiling",
    "static": "reported by the static analysis of the code",
}


def project_relative(path: Union[str, Path], project_root: str) -> Optional[str]:
    """the path of a file relative to the project root, None outside it. Both sides are resolved (realpath): a project
    root reached through a symbolic link, or a file mapping recorded under another path to the same files, still
    match. The one rule for the paths the agent is shown and the files of its copy."""
    try:
        relative = os.path.relpath(os.path.realpath(str(path)), os.path.realpath(project_root))
    except ValueError:  # another drive (Windows)
        return None
    return None if relative == ".." or relative.startswith(".." + os.sep) else relative


@dataclass
class SourceFiles:
    """the source files of the project, with the paths the agent is shown"""

    file_mapping: Dict[int, Path]
    project_root: str

    def display_path(self, file_id: int) -> str:
        """the path relative to the project root, as in the agent's copy; absolute for a file outside the root"""
        path = self.file_mapping.get(file_id)
        if path is None:
            return "<file " + str(file_id) + ">"
        relative = project_relative(path, self.project_root)
        return str(path) if relative is None else relative

    def in_project(self, file_id: int) -> Optional[str]:
        """the path of a mapped file relative to the project root, None for an unmapped file or one outside it"""
        path = self.file_mapping.get(file_id)
        return None if path is None else project_relative(path, self.project_root)

    def lines(self, file_id: int) -> List[str]:
        path = self.file_mapping.get(file_id)
        if path is None or not os.path.exists(path):
            return []
        with open(path, "r", errors="replace") as f:
            return f.read().splitlines()

    def line_text(self, location: Optional[Location]) -> str:
        if location is None:
            return ""
        lines = self.lines(location.file_id)
        if 1 <= location.line <= len(lines):
            return lines[location.line - 1].strip()
        return ""

    def where(self, location: Optional[Location]) -> str:
        if location is None:
            return "an unknown line"
        return self.display_path(location.file_id) + ":" + str(location.line)

    def loop_header(self, start: Location) -> Tuple[Location, List[str]]:
        """(the first line of the loop's header, the header's lines, stripped) for a loop starting at start. The
        explorer's start line of a loop whose `for (...)` spans several lines can be a later line of it (that of the
        condition): the directive has to precede the line holding `for`."""
        lines = self.lines(start.file_id)
        if not 1 <= start.line <= len(lines):
            # no such line (anymore): an empty header, which no code matches
            return start, [""]
        first = header_start(lines, start.line)
        return Location(start.file_id, first), [lines[n - 1].strip() for n in range(first, start.line + 1)]


def header_start(lines: List[str], start: int) -> int:
    """the line (1-based) of the `for` whose parenthesized header the line start belongs to; start itself if it holds
    a `for` or if no such header is found within MAX_HEADER_LINES lines above it"""
    if not 1 <= start <= len(lines) or _FOR.search(lines[start - 1]):
        return start
    for candidate in range(start - 1, max(start - MAX_HEADER_LINES, 0), -1):
        matches = list(_FOR.finditer(lines[candidate - 1]))
        if not matches:
            continue
        # inside the parentheses of the last `for (` of the candidate line when the start line begins?
        text = lines[candidate - 1][matches[-1].end() - 1 :] + "".join(lines[candidate : start - 1])
        depth = 0
        for character in text:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0:
                    break
        return candidate if depth > 0 else start
    return start


def numbered(lines: List[str], first: int, last: int) -> str:
    """lines first..last (1-based, inclusive) with their line numbers"""
    first = max(first, 1)
    last = min(last, len(lines))
    width = len(str(last))
    return "\n".join(str(n).rjust(width) + " | " + lines[n - 1] for n in range(first, last + 1))


# a longer function name is shown with its parameter lists left out
MAX_FUNCTION_NAME = 100


def function_name(name: str) -> str:
    """the name of a function as the prompt shows it: a demangled name longer than MAX_FUNCTION_NAME with its
    parameter lists as "(...)", e.g. ``A<B<int> >::f(...) const`` (template signatures run to hundreds of
    characters). get_side_effects also finds a function by its name without the parameters."""
    if len(name) <= MAX_FUNCTION_NAME or name.startswith("_Z"):
        return name
    shortened: List[str] = []
    depth = 0
    empty = True
    for character in name:
        if character == "(":
            if depth == 0:
                empty = True
            else:
                empty = False
            depth += 1
        elif character == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                # an empty list stays, e.g. that of operator()
                shortened.append("()" if empty else "(...)")
        elif depth == 0:
            shortened.append(character)
        else:
            empty = False
    return "".join(shortened)


def describe_calls(ends: List[str], chain: CallChain, files: SourceFiles) -> List[str]:
    """how the loop reaches the statements at ends outside it, as list items; none for ends inside the loop"""
    if chain is None:
        return []
    named = " and ".join("`" + end + "`" for end in ends)
    if not chain:
        return ["- DiscoPoP knows no chain of calls from the loop to " + named + "."]
    lines = ["- The loop reaches " + named + " through these calls:"]
    for call in chain:
        lines.append(
            "  - `"
            + files.where(call.line)
            + "` calls `"
            + function_name(call.function)
            + "`"
            + (" (defined at `" + files.where(call.definition) + "`)" if call.definition is not None else "")
        )
    return lines


def describe_blocker(index: int, blocker: Blocker, files: SourceFiles) -> str:
    source = files.where(blocker.source)
    sink = files.where(blocker.sink)
    words = _DEPENDENCY_WORDS.get(blocker.type, "depends on {source} in an earlier iteration")
    lines = [
        "### Blocker " + str(index),
        "",
        "- "
        + blocker.type
        + " dependency: in one iteration, the statement at `"
        + sink
        + "` "
        + words.format(source="the statement at `" + source + "`")
        + ".",
        "- `" + source + "`: `" + files.line_text(blocker.source) + "`",
    ]
    if blocker.sink != blocker.source:
        lines.append("- `" + sink + "`: `" + files.line_text(blocker.sink) + "`")
    if blocker.sink_calls == blocker.source_calls:
        lines += describe_calls([source] if source == sink else [source, sink], blocker.source_calls, files)
    else:
        lines += describe_calls([source], blocker.source_calls, files)
        lines += describe_calls([sink], blocker.sink_calls, files)
    lines.append(
        "- " + _ORIGIN_WORDS.get(blocker.origin, blocker.origin).capitalize() + ". If such a line calls a function, "
        "the access may happen inside the called function."
    )
    accesses = []
    for access in blocker.accesses:
        name = "`" + str(access.variable) + "`"
        if access.element_access:
            name += " (an element of it)"
        accesses.append(name)
    if accesses:
        lines.append(
            "- Data involved, as named in the compiled program (names can be compiler generated or mangled): "
            + ", ".join(accesses)
            + "."
        )
    return "\n".join(lines)


def describe_blockers(suggestion: UnsureSuggestion, files: SourceFiles) -> str:
    return "\n\n".join(describe_blocker(i + 1, b, files) for i, b in enumerate(suggestion.blockers))


def code_excerpts(suggestion: UnsureSuggestion, files: SourceFiles) -> str:
    """the loop with line numbers, and the code around each blocker statement outside it"""
    sections: List[str] = []
    loop_file = suggestion.start.file_id
    lines = files.lines(loop_file)
    first, last = files.loop_header(suggestion.start)[0].line, suggestion.end.line
    if last - first + 1 > MAX_LOOP_LINES:
        last = first + MAX_LOOP_LINES - 1
    sections.append(
        "### The loop, `"
        + files.display_path(loop_file)
        + "` lines "
        + str(first)
        + "-"
        + str(suggestion.end.line)
        + "\n\n```\n"
        + numbered(lines, first, last)
        + "\n```"
    )
    shown: Set[Tuple[int, int]] = set()
    for blocker in suggestion.blockers:
        for location in (blocker.source, blocker.sink):
            if location is None or (location.file_id, location.line) in shown:
                continue
            shown.add((location.file_id, location.line))
            if location.file_id == loop_file and first <= location.line <= last:
                continue
            excerpt = files.lines(location.file_id)
            if not excerpt:
                continue
            sections.append(
                "### `"
                + files.where(location)
                + "`\n\n```\n"
                + numbered(excerpt, location.line - CONTEXT_LINES, location.line + CONTEXT_LINES)
                + "\n```"
            )
    return "\n\n".join(sections)


_CLAUSES = (
    ("private", "private"),
    ("first_private", "firstprivate"),
    ("last_private", "lastprivate"),
    ("shared", "shared"),
)


def directive_without_blockers(suggestion: UnsureSuggestion) -> str:
    """the directive DiscoPoP would suggest for the loop if it had no blockers"""
    data = suggestion.data
    parts = [suggestion.pragma or "#pragma omp parallel for"]
    for key, clause in _CLAUSES:
        names = [str(v) for v in data.get(key) or []]
        if names:
            parts.append(clause + "(" + ", ".join(names) + ")")
    reductions: Dict[str, List[str]] = dict()
    for entry in data.get("reduction") or []:
        operation, _, name = str(entry).rpartition(":")
        reductions.setdefault(operation or "+", []).append(name)
    for operation, names in sorted(reductions.items()):
        parts.append("reduction(" + operation + ":" + ", ".join(names) + ")")
    return " ".join(parts)


def describe_suggestion(suggestion: UnsureSuggestion, files: SourceFiles) -> str:
    """the suggestion as the MCP server describes suggestions to agents: where, which pattern, which directive"""
    pattern = "reduction" if suggestion.type == "reduction" else "doall"
    lines = [
        "Suggestion "
        + str(suggestion.pattern_id)
        + ": loop "
        + files.display_path(suggestion.start.file_id)
        + ":"
        + str(files.loop_header(suggestion.start)[0].line)
        + "-"
        + str(suggestion.end.line)
        + ": "
        + pattern
        + ", "
        + str(len(suggestion.blockers))
        + " blocker"
        + ("" if len(suggestion.blockers) == 1 else "s")
        + ".",
        "",
        "Without the blockers, DiscoPoP would suggest this directive for the loop:",
        "",
        "    " + directive_without_blockers(suggestion),
        "",
        "Its data sharing clauses were derived as if the blockers did not exist.",
    ]
    for note in suggestion.data.get("sharing_notes") or []:
        lines.append("Note: " + str(note))
    return "\n".join(lines)
