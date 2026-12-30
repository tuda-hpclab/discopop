# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The loops are selected by their times and entries in the runs of the hotspot detection."""

import itertools
import json
import random
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import pytest

from discopop_library.discopop_optimizer.utilities.progress import PHASE_TIMES_FILE, PHASES, PROGRESS_PREFIX
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.system.System import System
from discopop_library.discopop_optimizer.classes.system.system_utils import DEFAULT_HOTSPOT_SLOWDOWN
from discopop_library.discopop_optimizer.optimization import measured_selection
from discopop_library.discopop_optimizer.optimization.measured_selection import Candidate
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at

Optimize = Callable[..., Experiment]
# line -> time and entries in every run, None if the run did not execute the loop
Runs = Dict[int, List[Optional[Tuple[float, Optional[int]]]]]


def _write_hotspots(directory: Path, main: List[float], loops: Runs) -> None:
    """The program of the fixture explored_program: the loop in line 6 contains the one in line 7."""
    regions: List[Dict[str, Any]] = [
        {"typ": "FUNCTION", "lineNum": line, "name": name, "runtimes": main, "entries": [1] * len(main)}
        for name, line in (("main", 18), ("_Z4fillv", 5), ("_Z3sumv", 11))
    ]
    for region in regions:
        region["runs"] = list(range(len(main)))
    for line, values in loops.items():
        measured = [(run, value) for run, value in enumerate(values) if value is not None]
        region = {"typ": "LOOP", "lineNum": line, "name": "", "runs": [run for run, _ in measured]}
        region["runtimes"] = [time for _, (time, _) in measured]
        region["entries"] = [entries for _, (_, entries) in measured]
        regions.append(region)
    for index, region in enumerate(regions):
        region.update({"csid": index, "fid": 1, "hotness": "YES", "avr": sum(region["runtimes"])})
    path = directory / "hotspot_detection" / "Hotspots.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"code_regions": regions}))


def _get_selection(experiment: Experiment) -> Set[Tuple[str, int]]:
    """The positions of the selected loops and the numbers of collapsed loops."""
    # the explorer results can contain earlier entries
    output: Any = experiment.detection_result.patterns.optimizer_output[-1]
    loops: List[Any] = [data_at(experiment.optimization_graph, node) for node in output.decisions]
    return {
        (loop.position, max(loop.collapse_level, getattr(loop.suggestion, "collapse_level", 1)))
        for loop in loops
        if not loop.represents_sequential_version()
    }


def test_the_runs_are_weighted_by_their_time(
    explored_program: Path, optimize: Optimize, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both loops lose time in the small runs. The one in line 19 gains more in the large run, the reduction less."""
    _write_hotspots(
        explored_program,
        [1.0, 1.0, 100.0],
        {19: [(0.1, 1000), (0.1, 1000), (50.0, 1000)], 13: [(0.1, 1000), (0.1, 1000), (1.0, 1000)]},
    )

    result = optimize(explored_program, optimization_level=1, progress_events=True)
    assert _get_selection(result) == {("1:19", 1)}

    output = capsys.readouterr().out
    events = [json.loads(line[len(PROGRESS_PREFIX) :]) for line in output.splitlines() if PROGRESS_PREFIX in line]
    assert [event["phase"] for event in events] == list(PHASES)
    times = json.loads((explored_program / "optimizer" / PHASE_TIMES_FILE).read_text())
    assert list(times) == list(PHASES) and all(0 <= seconds < 60 for seconds in times.values())
    assert "* code.cpp:19 do_all" in output and "  code.cpp:13 reduction" in output
    assert "step 1: code.cpp:19 do_all" in output and "sequential program: 100.00 %" in output
    assert "Not considered, as the hotspot data holds no time or entries: code.cpp:6, code.cpp:7" in output


@pytest.mark.parametrize("entries, expected", [(1000, {("1:19", 1)}), (1000000, set())])
def test_the_entries_decide_for_the_same_time(
    explored_program: Path, optimize: Optimize, entries: int, expected: Set[Tuple[str, int]]
) -> None:
    _write_hotspots(explored_program, [1.0, 100.0], {19: [(0.5, 1000), (50.0, entries)]})

    assert _get_selection(optimize(explored_program, optimization_level=1)) == expected


@pytest.mark.parametrize(
    "entries, inner_entries, expected",
    [
        (5000, 1, {("1:7", 1)}),
        (1000, 16000, {("1:6", 1)}),  # it is not collapsed, as the measurements do not tell a difference
        (1000, 3000, {("1:6", 2)}),  # 3 iterations are not enough for all threads
    ],
)
def test_the_better_loop_of_a_nest_is_selected(
    explored_program: Path, optimize: Optimize, entries: int, inner_entries: int, expected: Set[Tuple[str, int]]
) -> None:
    _write_hotspots(explored_program, [10.0], {6: [(9.0, entries)], 7: [(8.9, inner_entries)]})

    assert _get_selection(optimize(explored_program, optimization_level=1)) == expected


def test_a_loop_which_was_not_executed_in_every_run(explored_program: Path, optimize: Optimize) -> None:
    _write_hotspots(explored_program, [1.0, 10.0], {19: [None, (5.0, 1)]})

    assert _get_selection(optimize(explored_program, optimization_level=1)) == {("1:19", 1)}


def test_without_entries_the_performance_models_are_compared(
    explored_program: Path, optimize: Optimize, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_hotspots(explored_program, [1.0, 10.0], {19: [(0.5, None), (5.0, 1)]})

    optimize(explored_program, optimization_level=1)

    output = capsys.readouterr().out
    assert "Measure again" in output and "Greedy searching function" in output


def test_data_of_an_older_version_holds_no_entries_at_all(
    explored_program: Path, optimize: Optimize, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_hotspots(explored_program, [1.0, 10.0], {19: [(0.5, 1), (5.0, 1)]})
    path = explored_program / "hotspot_detection" / "Hotspots.json"
    data = json.loads(path.read_text())
    for region in data["code_regions"]:
        del region["entries"]
    path.write_text(json.dumps(data))
    (explored_program / "optimizer").mkdir()
    (explored_program / "optimizer" / "selection.json").write_text("of an earlier run")

    optimize(explored_program, optimization_level=1)

    assert "Measure again" in capsys.readouterr().out
    assert not (explored_program / "optimizer" / "selection.json").exists()


def test_the_rated_loops_are_written_to_a_file(explored_program: Path, optimize: Optimize) -> None:
    """The loop in line 6 excludes the one in line 7, the reduction does not pay off."""
    _write_hotspots(explored_program, [10.0], {6: [(6.0, 1)], 7: [(3.0, 16)], 13: [(0.1, 1000000)], 19: [(2.0, 1)]})

    experiment = optimize(explored_program, optimization_level=1)

    selection = json.loads((explored_program / "optimizer" / "selection.json").read_text())
    assert selection["system_configuration"] == "optimizer/system_configuration.json"
    loops = {(loop["loop"], loop["selected"], *loop["excluded_by"]) for loop in selection["loops"]}
    assert ("code.cpp:6 do_all", True) in loops and ("code.cpp:19 do_all", True) in loops
    assert ("code.cpp:7 do_all", False, "code.cpp:6 do_all") in loops
    assert ("code.cpp:13 reduction", False) in loops
    [time] = selection["program_times"].values()
    assert selection["threads"] > 0
    for loop in selection["loops"]:
        assert loop["saved_times"]["0"] / time == pytest.approx(loop["saved_share"])
        assert loop["scaling"] == {}  # no formulas
    shares = [loop["saved_share"] for loop in selection["loops"]]
    assert shares == sorted(shares, reverse=True) and shares[-1] < 0 < shares[0] < 1
    # the ids are those of the patches
    output: Any = experiment.detection_result.patterns.optimizer_output[-1]
    applied = {pattern["pattern_id"] for pattern in output.applied_patterns}
    assert {loop["suggestion"] for loop in selection["loops"] if loop["selected"]} == applied


def test_the_best_combination_is_found() -> None:
    """An outer loop has to save more than its inner loops together. Compared with all combinations."""
    conflicts = {1: {2, 3}, 2: {1}, 3: {1}}
    find = measured_selection._find_best_combination
    assert find({1: (10, 0), 2: (6, 0), 3: (6, 0)}, conflicts) == [2, 3]
    assert find({1: (10, 0), 2: (6, 0), 3: (3, 0)}, conflicts) == [1]
    # equal savings: the version which is not collapsed
    assert find({1: (10, -1), 2: (10, 0)}, {1: {2}, 2: {1}}) == [2]

    generator = random.Random(0)
    for _ in range(30):
        ranks = {option: (generator.randint(1, 50), 0) for option in range(9)}
        conflicts = {option: set() for option in ranks}
        for first, second in itertools.combinations(ranks, 2):
            if generator.random() < 0.3:
                conflicts[first].add(second)
                conflicts[second].add(first)
        combinations = itertools.chain.from_iterable(itertools.combinations(ranks, n) for n in range(10))
        best = max(
            sum(ranks[o][0] for o in combination)
            for combination in combinations
            if not any(conflicts[o].intersection(combination) for o in combination)
        )
        found = find(ranks, conflicts)
        assert not any(conflicts[o].intersection(found) for o in found)
        assert sum(ranks[o][0] for o in found) == best


def test_loops_at_the_same_position_are_alternatives(monkeypatch: pytest.MonkeyPatch) -> None:
    """The instances of a template share the measured time and the pragma."""
    monkeypatch.setattr(measured_selection, "check_configuration_validity", lambda *_: True)
    monkeypatch.setattr(measured_selection, "apply_options", lambda _, __, options: options)
    evaluator: Any = SimpleNamespace(experiment=SimpleNamespace(optimization_graph=None), arguments=None, sequential=[])
    candidates = [Candidate(option, (1, line), "", False, {0: 1.0}, {}) for option, line in ((1, 5), (2, 5), (3, 9))]

    assert measured_selection._get_conflicts(evaluator, candidates) == {1: {2}, 2: {1}, 3: set()}


@pytest.mark.parametrize("value", [None, 45, 0])
def test_the_slowdown_of_the_system_configuration(experiment: Experiment, value: Optional[int]) -> None:
    path = Path(experiment.arguments.system_configuration_path)
    configuration = json.loads(path.read_text())
    assert configuration.pop("hotspot_slowdown") == DEFAULT_HOTSPOT_SLOWDOWN
    if value is not None:
        configuration["hotspot_slowdown"] = value
    path.write_text(json.dumps(configuration))

    if value == 0:
        with pytest.raises(ValueError, match="hotspot_slowdown"):
            System(experiment.arguments)
    else:
        expected = DEFAULT_HOTSPOT_SLOWDOWN if value is None else value
        assert System(experiment.arguments).get_hotspot_slowdown() == expected


def test_the_formulas_rate_the_loops(explored_program: Path, optimize: Optimize, microbench_file: str) -> None:
    """The overhead of the formula contains a fourth of the time of a do-all loop, and half the one of a reduction.
    The 8 iterations keep 8 of the 16 threads busy."""
    _write_hotspots(explored_program, [100.0], {19: [(48.0, 1)], 13: [(48.0, 1)]})
    optimize(
        explored_program,
        optimization_level=1,
        doall_microbench_file=microbench_file,
        reduction_microbench_file=microbench_file,
    )
    selection = json.loads((explored_program / "optimizer" / "selection.json").read_text())
    loops = selection["loops"]
    shares = {loop["loop"]: loop["saved_share"] for loop in loops}
    for loop in loops:
        if loop["selected"]:
            scaling = loop["scaling"]["0"]
            assert len(scaling) == 16 and scaling[selection["threads"] - 1] == loop["saved_times"]["0"]
            assert scaling[0] <= 0 < scaling[7]
    assert shares["code.cpp:19 do_all"] == pytest.approx(0.48 * (1 - 1 / 8 - 1 / 4), rel=0.05)
    assert shares["code.cpp:13 reduction"] == pytest.approx(0.48 * (1 - 1 / 8 - 1 / 2), rel=0.05)
