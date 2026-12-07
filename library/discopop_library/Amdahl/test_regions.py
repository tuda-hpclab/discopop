# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import builtins
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import jsonpickle  # type: ignore
import pytest

from discopop_library.Amdahl import regions
from discopop_library.Amdahl.model import SuggestionExtent, SuggestionRegion, without_iteration_cap
from discopop_library.HostpotLoader.detailed_hotspot_loader import load_detailed_hotspots


class _Node:
    """Stands in for a PET node: positions, an id and (loops) loop data are used."""

    def __init__(self, start: str, end: str, name: str = "", iterations: Optional[int] = None) -> None:
        self.id = start + "/" + name
        self.name = name
        self._start, self._end = start, end
        self.loop_data = None if iterations is None else SimpleNamespace(average_iteration_count=iterations)

    def start_position(self) -> str:
        return self._start

    def end_position(self) -> str:
        return self._end


def _pattern(pattern_id: int, start: str, end: str) -> SimpleNamespace:
    return SimpleNamespace(pattern_id=pattern_id, start_line=start, end_line=end)


def _detection_result() -> SimpleNamespace:
    # suggestion 1 sits on a loop reaching beyond its own end line, suggestion 2 does not, 3 has no position
    patterns = SimpleNamespace(
        do_all=[_pattern(1, "1:10", "1:12"), _pattern(2, "2:5", "2:9")],
        reduction=[_pattern(3, "?", "?")],
    )
    return SimpleNamespace(patterns=patterns, pet="the pet")


def _fake_pet(
    monkeypatch: pytest.MonkeyPatch,
    loops: List[_Node],
    functions: Optional[List[_Node]] = None,
    calls: Optional[List[Tuple[_Node, _Node]]] = None,
) -> None:
    """Install the nodes and CALLSNODE edges (call site node -> function) as the PET ``"the pet"``."""
    from discopop_explorer.functions.PEGraph.queries import edges, nodes

    functions = functions or []
    calls = calls or []
    sites = {site for site, _ in calls}

    def all_nodes(pet: Any, node_type: Any) -> List[_Node]:
        if pet != "the pet":
            return []
        return {"LoopNode": loops, "FunctionNode": functions, "Node": list(sites)}.get(node_type.__name__, [])

    def out_edges(pet: Any, node_id: Any, _edge_type: Any) -> List[Tuple[Any, Any, None]]:
        return [(site.id, function.id, None) for site, function in calls if site.id == node_id]

    monkeypatch.setattr(nodes, "all_nodes", all_nodes)
    monkeypatch.setattr(edges, "out_edges", out_edges)


@pytest.fixture
def loops(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_pet(monkeypatch, [_Node("1:10", "1:20"), _Node("1:10", "1:15"), _Node("3:1", "3:2")])


def _hotspots_entry(fid: int, line: int, typ: str, name: str, max_val: float) -> Dict[str, Any]:
    return {
        "csid": 0,
        "typ": typ,
        "fid": fid,
        "lineNum": line,
        "name": name,
        "hotness": "YES",
        "avr": max_val,
        "runtimes": [max_val],
        "maxVal": max_val,
    }


def _write_hotspots(dot_dp: Path, entries: List[Dict[str, Any]]) -> None:
    (dot_dp / "hotspot_detection").mkdir(parents=True, exist_ok=True)
    (dot_dp / "hotspot_detection" / "Hotspots.json").write_text(json.dumps({"code_regions": entries}))


@pytest.fixture
def dot_dp(tmp_path: Path) -> Path:
    (tmp_path / "explorer").mkdir()
    (tmp_path / "explorer" / regions.DUMP_NAME).write_text("the dump")
    _write_hotspots(
        tmp_path,
        [_hotspots_entry(1, 1, "FUNCTION", "main", 10.0), _hotspots_entry(1, 10, "LOOP", "loop", 4.0)],
    )
    return tmp_path


@pytest.fixture
def no_decode(monkeypatch: pytest.MonkeyPatch, dot_dp: Path) -> None:
    """Fail on any attempt to read or decode the dump."""
    dump = os.path.abspath(dot_dp / "explorer" / regions.DUMP_NAME)
    real_open = builtins.open

    def guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, (str, os.PathLike)) and os.path.abspath(file) == dump:
            raise AssertionError("the dump was opened")
        return real_open(file, *args, **kwargs)

    def decode(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the dump was decoded")

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(jsonpickle, "decode", decode)


def test_extents_extend_suggestions_on_loops_to_the_longest_loop(loops: None) -> None:
    extents = regions.suggestion_extents(_detection_result())
    assert extents == {1: SuggestionExtent(1, 1, 10, 20), 2: SuggestionExtent(2, 2, 5, 9)}


def test_build_regions_is_extents_plus_shares(loops: None) -> None:
    result = regions.build_regions(_detection_result(), [])
    assert result == {1: SuggestionRegion(1, 1, 10, 20, None), 2: SuggestionRegion(2, 2, 5, 9, None)}


def test_shares_come_from_the_hotspot_results(dot_dp: Path) -> None:
    extents = {1: SuggestionExtent(1, 1, 10, 20), 2: SuggestionExtent(2, 2, 5, 9)}
    result = regions.regions_from_extents(extents, load_detailed_hotspots(str(dot_dp)))
    assert result == {1: SuggestionRegion(1, 1, 10, 20, 0.4), 2: SuggestionRegion(2, 2, 5, 9, None)}


def test_extents_file_round_trip(dot_dp: Path) -> None:
    dump = str(dot_dp / "explorer" / regions.DUMP_NAME)
    extents = {7: SuggestionExtent(7, 3, 1, 4)}
    path = regions.write_suggestion_extents(dump, extents)
    assert path == str(dot_dp / "explorer" / regions.EXTENTS_NAME)
    assert regions.read_suggestion_extents(dump) == extents
    assert not regions.needs_extraction(str(dot_dp))


def test_extents_of_another_dump_are_not_current(dot_dp: Path) -> None:
    dump = dot_dp / "explorer" / regions.DUMP_NAME
    regions.write_suggestion_extents(str(dump), {7: SuggestionExtent(7, 3, 1, 4)})
    dump.write_text("a new, longer dump")
    assert regions.read_suggestion_extents(str(dump)) is None
    assert regions.needs_extraction(str(dot_dp))


def test_same_size_but_newer_dump_is_not_current(dot_dp: Path) -> None:
    dump = dot_dp / "explorer" / regions.DUMP_NAME
    regions.write_suggestion_extents(str(dump), {7: SuggestionExtent(7, 3, 1, 4)})
    stat = os.stat(dump)
    os.utime(dump, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert regions.read_suggestion_extents(str(dump)) is None


@pytest.mark.parametrize("content", ["not json", "{}", '{"format": 99}', '{"format": 2, "dump": {}}'])
def test_unusable_extents_files_are_ignored(dot_dp: Path, content: str) -> None:
    (dot_dp / "explorer" / regions.EXTENTS_NAME).write_text(content)
    assert regions.read_suggestion_extents(str(dot_dp / "explorer" / regions.DUMP_NAME)) is None


def test_without_a_dump_there_are_no_regions(tmp_path: Path) -> None:
    assert regions.load_regions(str(tmp_path)) == {}
    assert not regions.needs_extraction(str(tmp_path))


def test_without_extents_nothing_is_decoded_by_default(dot_dp: Path, no_decode: None) -> None:
    assert regions.needs_extraction(str(dot_dp))
    assert regions.load_regions(str(dot_dp)) == {}


def test_new_hotspot_results_need_no_decode(dot_dp: Path, no_decode: None) -> None:
    dump = str(dot_dp / "explorer" / regions.DUMP_NAME)
    regions.write_suggestion_extents(dump, {1: SuggestionExtent(1, 1, 10, 20)})
    assert regions.load_regions(str(dot_dp)) == {1: SuggestionRegion(1, 1, 10, 20, 0.4)}
    # a hotspot measurement rewrites Hotspots.json
    _write_hotspots(
        dot_dp,
        [_hotspots_entry(1, 1, "FUNCTION", "main", 10.0), _hotspots_entry(1, 10, "LOOP", "loop", 5.0)],
    )
    os.utime(dot_dp / "hotspot_detection" / "Hotspots.json", ns=(1, 2_000_000_000_000_000_000))
    assert regions.load_regions(str(dot_dp)) == {1: SuggestionRegion(1, 1, 10, 20, 0.5)}


def test_allow_decode_extracts_once(dot_dp: Path, loops: None, monkeypatch: pytest.MonkeyPatch) -> None:
    decoded: List[str] = []

    def decode(text: str, **_kwargs: Any) -> Any:
        decoded.append(text)
        return _detection_result()

    monkeypatch.setattr(jsonpickle, "decode", decode)
    expected = {1: SuggestionRegion(1, 1, 10, 20, 0.4), 2: SuggestionRegion(2, 2, 5, 9, None)}
    assert regions.load_regions(str(dot_dp), allow_decode=True) == expected
    assert regions.load_regions(str(dot_dp), allow_decode=True) == expected
    assert regions.load_regions(str(dot_dp)) == expected
    assert decoded == ["the dump"]


def test_command_line_extraction(dot_dp: Path, loops: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jsonpickle, "decode", lambda _text, **_kwargs: _detection_result())
    assert regions.main(["--extract-extents", str(dot_dp)]) == 0
    assert not regions.needs_extraction(str(dot_dp))
    assert regions.main(["--extract-extents", str(dot_dp / "nothing")]) == 1


def test_regions_stamp_follows_the_inputs(dot_dp: Path) -> None:
    before = regions.regions_stamp(str(dot_dp))
    regions.write_suggestion_extents(str(dot_dp / "explorer" / regions.DUMP_NAME), {})
    with_extents = regions.regions_stamp(str(dot_dp))
    assert with_extents != before
    _write_hotspots(dot_dp, [_hotspots_entry(1, 1, "FUNCTION", "main", 12345.0)])
    assert regions.regions_stamp(str(dot_dp)) != with_extents


# -- nesting through calls and iteration counts -------------------------------------------


def _call_world(monkeypatch: pytest.MonkeyPatch, main_name: str = "main") -> SimpleNamespace:
    """main (1:1-50) calls shared (1:200) at line 5 and, inside the loop of line 20-30, g (1:100) at 25. g calls h
    (1:300) at 110 and itself at 120; h calls shared at 310."""
    main = _Node("1:1", "1:50", main_name)
    g = _Node("1:100", "1:150", "g")
    shared = _Node("1:200", "1:250", "shared")
    h = _Node("1:300", "1:350", "h")
    sites = {name: _Node("1:" + name, "1:" + name, "site" + name) for name in ("5", "25", "110", "120", "310")}
    calls = [
        (sites["5"], shared),
        (sites["25"], g),
        (sites["110"], h),
        (sites["120"], g),
        (sites["310"], shared),
    ]
    _fake_pet(monkeypatch, [_Node("1:20", "1:30", "loop", iterations=11)], [main, g, shared, h], calls)
    patterns = SimpleNamespace(
        do_all=[
            _pattern(1, "1:20", "1:22"),  # the loop in main with the call to g
            _pattern(2, "1:105", "1:108"),  # inside g, no call
            _pattern(4, "1:210", "1:215"),  # inside shared
            _pattern(5, "1:115", "1:125"),  # inside g, contains the recursive call
        ],
        pipeline=[_pattern(3, "1:20", "1:22")],
    )
    return SimpleNamespace(patterns=patterns, pet="the pet")


@pytest.mark.parametrize("main_name", ["main", "start"])
def test_function_exclusive_callees_and_iterations(monkeypatch: pytest.MonkeyPatch, main_name: str) -> None:
    extents = regions.suggestion_extents(_call_world(monkeypatch, main_name))
    # g and h are reached only through the loop; shared is also called at line 5, outside it
    assert extents[1] == SuggestionExtent(1, 1, 20, 30, "1:1", frozenset({"1:100", "1:300"}), 11)
    assert extents[2] == SuggestionExtent(2, 1, 105, 108, "1:100")
    assert extents[4] == SuggestionExtent(4, 1, 210, 215, "1:200")
    # the recursive call inside the region leads to g itself, which is the region's own function
    assert extents[5].function == "1:100" and extents[5].exclusive_callees == frozenset()
    # a pipeline on the same loop parallelizes no iterations
    assert extents[3].iterations is None and extents[3].function == "1:1"
    assert extents[3].exclusive_callees == frozenset({"1:100", "1:300"})


def test_function_called_from_two_regions_is_exclusive_to_neither(monkeypatch: pytest.MonkeyPatch) -> None:
    main = _Node("1:1", "1:50", "main")
    f = _Node("1:100", "1:120", "f")
    sites = [_Node("1:" + str(line), "1:" + str(line), "s") for line in (10, 30)]
    _fake_pet(monkeypatch, [], [main, f], [(sites[0], f), (sites[1], f)])
    patterns = SimpleNamespace(do_all=[_pattern(1, "1:8", "1:12"), _pattern(2, "1:28", "1:32")])
    extents = regions.suggestion_extents(SimpleNamespace(patterns=patterns, pet="the pet"))
    # either region alone leaves a call from the other one: f is not exclusive to any
    assert extents[1].exclusive_callees == frozenset()
    assert extents[2].exclusive_callees == frozenset()


def test_extents_scale_to_many_functions(monkeypatch: pytest.MonkeyPatch) -> None:
    main = _Node("1:1", "1:5", "main")
    functions = [main] + [_Node("1:" + str(100 * i), "1:" + str(100 * i + 50), "f" + str(i)) for i in range(1, 400)]
    calls = [(_Node("1:" + str(100 * i + 1), "1:1", "s"), functions[i + 1]) for i in range(1, 399)]
    _fake_pet(monkeypatch, [], functions, calls)
    patterns = SimpleNamespace(
        do_all=[_pattern(i, "1:" + str(100 * i + 1), "1:" + str(100 * i + 2)) for i in range(1, 300)]
    )
    extents = regions.suggestion_extents(SimpleNamespace(patterns=patterns, pet="the pet"))
    # nothing is called from main: every chain of calls is dead code, owned by the region that starts it
    assert len(extents[1].exclusive_callees) == 398


def test_extents_file_round_trip_with_nesting_data(dot_dp: Path) -> None:
    dump = str(dot_dp / "explorer" / regions.DUMP_NAME)
    extents = {
        7: SuggestionExtent(7, 3, 1, 4, "3:1", frozenset({"3:50", "3:90"}), 11),
        8: SuggestionExtent(8, 3, 6, 9),
    }
    regions.write_suggestion_extents(dump, extents)
    assert json.loads((dot_dp / "explorer" / regions.EXTENTS_NAME).read_text())["format"] == 2
    assert regions.read_suggestion_extents(dump) == extents


def test_format_1_files_are_still_read(dot_dp: Path) -> None:
    dump = dot_dp / "explorer" / regions.DUMP_NAME
    identity = os.stat(dump)
    (dot_dp / "explorer" / regions.EXTENTS_NAME).write_text(
        json.dumps(
            {
                "format": 1,
                "dump": {"size": identity.st_size, "mtime_ns": identity.st_mtime_ns},
                "extents": {"1": [1, 10, 20]},
            }
        )
    )
    assert regions.read_suggestion_extents(str(dump)) == {1: SuggestionExtent(1, 1, 10, 20)}
    # an old file is current: no slow decode is asked for
    assert not regions.needs_extraction(str(dot_dp))
    assert regions.load_regions(str(dot_dp)) == {1: SuggestionRegion(1, 1, 10, 20, 0.4)}


def test_regions_carry_the_nesting_data_and_can_drop_iterations(dot_dp: Path) -> None:
    extents = {1: SuggestionExtent(1, 1, 10, 20, "1:1", frozenset({"1:50"}), 11)}
    hotspots = load_detailed_hotspots(str(dot_dp))
    result = regions.regions_from_extents(extents, hotspots)
    assert result[1] == SuggestionRegion(1, 1, 10, 20, 0.4, "1:1", frozenset({"1:50"}), 11)
    world = SimpleNamespace(patterns=SimpleNamespace(do_all=[]), pet=None)
    assert regions.build_regions(world, hotspots, iteration_cap=False) == {}
    uncapped = without_iteration_cap(result)
    assert uncapped[1].iterations is None and uncapped[1].exclusive_callees == frozenset({"1:50"})
