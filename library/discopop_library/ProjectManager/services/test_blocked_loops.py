# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from discopop_library.EmpiricalAutotuning.agent_approved import add_published_approvals
from discopop_library.ProjectManager.services import blocked_loops, suggestions
from discopop_library.ProjectManager.services.blocked_loops import (
    BlockedLoop,
    BlockerRow,
    blocked_detail_fields,
    load_blocked_loops,
    max_blockers_note,
)
from discopop_library.ProjectManager.services.patches import discover_patches, discover_suggestion_ids
from discopop_library.ProjectManager.services.suggestions import (
    ORIGIN_ALL,
    ORIGIN_BLOCKED,
    SuggestionInfo,
    load_suggestions,
    matches_origin,
    origin_choices,
)


def blocker(kind: str, source: str, sink: str, variable: str, origin: str = "static") -> Dict[str, Any]:
    return {
        "type": kind,
        "source_line": source,
        "sink_line": sink,
        "origin": origin,
        "accesses": [{"variable": variable, "memory_region": "S1"}],
    }


def unsure_entry(pattern_id: int, line: int, blockers: Any) -> Dict[str, Any]:
    return {
        "pattern_id": pattern_id,
        "start_line": f"2:{line}",
        "end_line": f"2:{line}",
        "type": "do_all",
        "pragma": "#pragma omp parallel for",
        "region": {"file_id": 2, "start_line": line, "end_line": line + 3},
        "affected_functions": [f"2:{line - 1}:kernel"],
        "blockers": blockers,
    }


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def project(tmp_path: Path) -> str:
    """Suggestions 1 and 2 with patches; unsure suggestions 5 and 6 (blocked); 7 is an unsure one whose approval was
    published (so it has a patch and a marker)."""
    root = tmp_path
    for i in (1, 2):
        write(root / "patch_generator" / str(i) / "1.patch", "")
    entries = [
        {"pattern_id": i, "start_line": f"2:{i}", "end_line": f"2:{i}", "pragma": "#pragma omp parallel for"}
        for i in (1, 2)
    ]
    write(root / "explorer" / "patterns.json", json.dumps({"version": "x", "patterns": {"do_all": entries}}))
    write(root / "FileMapping.txt", "2\t/src/kernel.cpp\n")
    write(
        root / "explorer" / "unsure_suggestions.json",
        json.dumps(
            {
                "format_version": 1,
                "max_blockers": 4,
                "suggestions": [
                    unsure_entry(
                        6,
                        50,
                        [blocker("RAW", "2:52", "2:51", "sum"), blocker("WAW", "2:52", "2:52", "sum", "dynamic")],
                    ),
                    unsure_entry(5, 40, [blocker("RAW", "2:41", "2:41", "offset")]),
                    unsure_entry(7, 60, [blocker("RAW", "2:61", "2:61", "x")]),
                ],
            }
        ),
    )
    write(root / "patch_generator" / "7" / "2.patch", "")
    write(root / "patch_generator" / "7" / suggestions.AGENT_APPROVED_MARKER, json.dumps({"assumption": "a"}))
    suggestions.clear_cache()
    blocked_loops.clear_cache()
    return str(root)


def test_blocked_loops_with_their_blockers(project: str) -> None:
    loops = load_blocked_loops(project)
    assert [loop.id for loop in loops] == ["5", "6"]  # by id; 7 is published, so a suggestion
    loop = loops[1]
    assert (loop.pattern_type, loop.location, loop.end_line, loop.function) == ("doall", "kernel.cpp:50", 53, "kernel")
    assert loop.max_blockers == 4
    assert loop.blockers == (
        BlockerRow("RAW", "kernel.cpp:52", "kernel.cpp:51", ("sum",), "static"),
        BlockerRow("WAW", "kernel.cpp:52", "kernel.cpp:52", ("sum",), "dynamic"),
    )
    assert loop.blockers[0].edge == "kernel.cpp:52 -> kernel.cpp:51"


def test_hotness_is_classified_like_the_suggestions(project: str) -> None:
    write(
        Path(project) / "hotspot_detection" / "Hotspots.json",
        json.dumps(
            {
                "code_regions": [
                    {"csid": 1, "typ": "LOOP", "fid": 2, "lineNum": 51, "name": "", "hotness": "YES", "avr": 1.0}
                ]
            }
        ),
    )
    hotness = {loop.id: loop.hotness for loop in load_blocked_loops(project)}
    assert hotness == {"5": "", "6": "YES"}


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"suggestions": 3}'])
def test_no_or_unreadable_file_gives_no_blocked_loops(tmp_path: Path, content: Any) -> None:
    if content is not None:
        write(tmp_path / "explorer" / "unsure_suggestions.json", content)
    assert load_blocked_loops(str(tmp_path)) == []


def test_malformed_entries_do_not_raise(tmp_path: Path) -> None:
    write(
        tmp_path / "explorer" / "unsure_suggestions.json",
        json.dumps({"suggestions": ["x", {"no_id": 1}, {"pattern_id": 3, "start_line": "bad", "blockers": ["x", 4]}]}),
    )
    loops = load_blocked_loops(str(tmp_path))
    assert [loop.id for loop in loops] == ["3"] and loops[0].blockers == () and loops[0].location == ""


def test_the_note_and_detail_fields() -> None:
    assert "at most 4 blockers" in max_blockers_note(4) and "--unsure-max-blockers" in max_blockers_note(4)
    assert "at most 1 blocker " in max_blockers_note(1)
    assert "few blockers" in max_blockers_note(0)
    loop = BlockedLoop("5", "doall", "a.c", "/p/a.c", 4, 9, "f", "YES", (BlockerRow("RAW"),))
    assert dict(blocked_detail_fields(loop))["Lines"] == "4-9" and "Blockers" in dict(blocked_detail_fields(loop))


def test_only_the_blocked_origin_shows_them() -> None:
    info = SuggestionInfo("1")
    assert origin_choices([info]) == [ORIGIN_ALL]
    assert origin_choices([info], blocked=True) == [ORIGIN_ALL, ORIGIN_BLOCKED]
    assert not matches_origin(info, ORIGIN_BLOCKED)


# ── never an applicable suggestion ───────────────────────────────────────────


def test_blocked_loops_are_no_suggestions_and_have_no_patches(project: str) -> None:
    blocked = {loop.id for loop in load_blocked_loops(project)}
    assert blocked == {"5", "6"}
    assert blocked.isdisjoint(discover_suggestion_ids(project))
    assert blocked.isdisjoint(discover_patches(project))
    assert blocked.isdisjoint(info.id for info in load_suggestions(project))
    assert {info.id for info in load_suggestions(project)} == {"1", "2", "7"}
    assert not any(isinstance(info, BlockedLoop) for info in load_suggestions(project))


def test_loading_the_blocked_loops_writes_nothing(project: str) -> None:
    def snapshot() -> Dict[str, bytes]:
        return {str(p): p.read_bytes() for p in Path(project).rglob("*") if p.is_file()}

    before = snapshot()
    load_blocked_loops(project)
    assert snapshot() == before  # patterns.json and patch_generator stay as they are


def test_the_autotuner_adds_no_blocked_loop(project: str) -> None:
    class Patterns:
        do_all: List[Any] = []

        def get_pattern_ids(self) -> List[int]:
            return [1, 2]

    class Result:
        patterns = Patterns()

    added = add_published_approvals(Result(), project, logging.getLogger("test"))
    assert added == [7]  # only the published approval, which has a patch
    assert not {5, 6} & set(added)


# ── stale files, odd entries, the cache ──────────────────────────────────────


def _age(path: Path, seconds: int) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + seconds * 1_000_000_000))


def test_a_file_older_than_the_patterns_is_a_leftover_of_an_earlier_run(project: str) -> None:
    assert [loop.id for loop in load_blocked_loops(project)] == ["5", "6"]
    _age(Path(project) / "explorer" / "patterns.json", 5)  # a later run without --unsure-suggestions
    assert load_blocked_loops(project) == []
    _age(Path(project) / "explorer" / "unsure_suggestions.json", 10)  # a run that wrote both
    assert [loop.id for loop in load_blocked_loops(project)] == ["5", "6"]


def test_entries_without_an_id_are_skipped_and_a_region_names_a_blocker_without_variable(tmp_path: Path) -> None:
    nameless = {"type": "RAW", "source_line": "2:3", "sink_line": "2:3", "accesses": [{"memory_region": "S7"}]}
    write(
        tmp_path / "explorer" / "unsure_suggestions.json",
        json.dumps({"suggestions": [unsure_entry(0, 5, []) | {"pattern_id": None}, unsure_entry(4, 9, [nameless])]}),
    )
    loops = load_blocked_loops(str(tmp_path))
    assert [loop.id for loop in loops] == ["4"] and loops[0].blockers[0].variables == ("S7",)


def test_the_cache_follows_the_unsure_file_and_the_published_approvals(project: str) -> None:
    assert [loop.id for loop in load_blocked_loops(project)] == ["5", "6"]
    path = Path(project) / "explorer" / "unsure_suggestions.json"
    data = json.loads(path.read_text())
    data["suggestions"] = [e for e in data["suggestions"] if e["pattern_id"] != 5]
    path.write_text(json.dumps(data))
    os.utime(path, ns=(0, path.stat().st_mtime_ns + 1_000_000_000))
    assert [loop.id for loop in load_blocked_loops(project)] == ["6"]
    write(Path(project) / "patch_generator" / "6" / "1.patch", "")  # its approval is published
    assert load_blocked_loops(project) == []
