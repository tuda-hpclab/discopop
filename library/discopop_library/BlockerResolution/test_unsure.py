# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Reading explorer/unsure_suggestions.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from discopop_library.BlockerResolution.unsure import Call, Location, group_duplicates, load_unsure_suggestions


def _load_end(tmp_path: Path, region: Optional[Dict[str, Any]]) -> Location:
    entry: Dict[str, Any] = {"pattern_id": 2, "start_line": "1:17", "end_line": "1:17", "blockers": []}
    if region is not None:
        entry["region"] = region
    (tmp_path / "explorer").mkdir()
    (tmp_path / "explorer" / "unsure_suggestions.json").write_text(
        json.dumps({"format_version": 1, "suggestions": [entry]})
    )
    [suggestion] = load_unsure_suggestions(str(tmp_path))
    assert suggestion.start == Location(1, 17)
    return suggestion.end


def test_the_loop_ends_where_its_region_ends(tmp_path: Path) -> None:
    region = {"file_id": 1, "start_line": 17, "end_line": 19, "kind": "loop"}
    assert _load_end(tmp_path, region) == Location(1, 19)


@pytest.mark.parametrize(
    "region",
    [
        None,  # written before regions were recorded
        {"file_id": 2, "start_line": 17, "end_line": 19, "kind": "loop"},  # another file
        {"file_id": 1, "start_line": 3, "end_line": 9, "kind": "loop"},  # ends before the loop starts
        {"file_id": 1, "end_line": "x"},
    ],
)
def test_without_a_usable_region_the_end_line_counts(tmp_path: Path, region: Optional[Dict[str, Any]]) -> None:
    assert _load_end(tmp_path, region) == Location(1, 17)


def _instance(pattern_id: int, **changes: Any) -> Dict[str, Any]:
    """an entry as the explorer writes one per instance of a loop: ids and memory regions differ"""
    entry: Dict[str, Any] = {
        "pattern_id": pattern_id,
        "node_id": "268:" + str(1000 + pattern_id),
        "instruction_ids": [pattern_id * 10, pattern_id * 10 + 1],
        "type": "do_all",
        "start_line": "1:75",
        "end_line": "1:75",
        "region": {"file_id": 1, "start_line": 75, "end_line": 77, "kind": "loop"},
        "pragma": "#pragma omp parallel for",
        "first_private": ["random_number"],
        "last_private": ["sum_probabilities"],
        "shared": ["probabilities"],
        "blockers": [
            {
                "type": "RAW",
                "source_line": "1:76",
                "sink_line": "1:75",
                "origin": "static",
                "accesses": [{"variable": "sum_probabilities", "memory_region": "S" + str(pattern_id)}],
            }
        ],
    }
    entry.update(changes)
    return entry


def _groups(tmp_path: Path, *entries: Dict[str, Any]) -> List[List[int]]:
    (tmp_path / "explorer").mkdir()
    (tmp_path / "explorer" / "unsure_suggestions.json").write_text(
        json.dumps({"format_version": 1, "suggestions": list(entries)})
    )
    return [[s.pattern_id for s in group] for group in group_duplicates(load_unsure_suggestions(str(tmp_path)))]


def test_instances_of_a_loop_are_one_group(tmp_path: Path) -> None:
    """instances differ in ids and memory regions, which the agent is not shown"""
    assert _groups(tmp_path, _instance(261), _instance(262), _instance(263)) == [[261, 262, 263]]


@pytest.mark.parametrize(
    "changes",
    [
        {"start_line": "1:80"},
        {"region": {"file_id": 1, "start_line": 75, "end_line": 78, "kind": "loop"}},
        {"type": "reduction"},
        {"shared": []},
        {"sharing_notes": ["a note"]},
        {
            "blockers": [
                {
                    "type": "RAW",
                    "source_line": "1:76",
                    "sink_line": "1:75",
                    "origin": "dynamic",
                    "accesses": [{"variable": "sum_probabilities", "memory_region": "S1"}],
                }
            ]
        },
        {
            "blockers": [
                {
                    "type": "RAW",
                    "source_line": "1:76",
                    "sink_line": "1:75",
                    "origin": "static",
                    "accesses": [{"variable": "other", "memory_region": "S1"}],
                }
            ]
        },
        {
            "blockers": [
                {
                    "type": "RAW",
                    "source_line": "1:76",
                    "sink_line": "1:75",
                    "origin": "static",
                    "accesses": [{"variable": "sum_probabilities", "memory_region": "S1"}],
                    "source_calls": [],
                }
            ]
        },
    ],
    ids=["location", "end", "pattern", "clauses", "notes", "blocker_origin", "blocker_variable", "blocker_calls"],
)
def test_suggestions_whose_prompts_differ_are_checked_apart(tmp_path: Path, changes: Dict[str, Any]) -> None:
    assert _groups(tmp_path, _instance(261), _instance(262, **changes), _instance(263)) == [[261, 263], [262]]


def test_the_chains_of_calls_are_read(tmp_path: Path) -> None:
    blocker = {
        "type": "RAW",
        "source_line": "2:7",
        "sink_line": "1:76",
        "origin": "dynamic",
        "accesses": [],
        "source_calls": [
            {"line": "1:76", "function": "draw(unsigned int)", "definition": "2:11"},
            {"line": "2:11", "function": "next_random()", "definition": "2:7"},
        ],
    }
    unknown = dict(blocker, source_calls=None)
    (tmp_path / "explorer").mkdir()
    (tmp_path / "explorer" / "unsure_suggestions.json").write_text(
        json.dumps({"format_version": 1, "suggestions": [_instance(1, blockers=[blocker, unknown])]})
    )
    [suggestion] = load_unsure_suggestions(str(tmp_path))
    known, without = suggestion.blockers
    assert known.source_calls == (
        Call(Location(1, 76), "draw(unsigned int)", Location(2, 11)),
        Call(Location(2, 11), "next_random()", Location(2, 7)),
    )
    # the sink inside the loop has no entry
    assert known.sink_calls is None
    # an end outside the loop without a known chain
    assert without.source_calls == ()
