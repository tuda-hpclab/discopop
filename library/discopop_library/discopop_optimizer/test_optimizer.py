# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The optimizer loads the results of the explorer, and its own results can be loaded again."""

import json
import shutil
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, List, Set, Tuple, cast

import jsonpickle  # type: ignore
import pytest

from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.Variables.ExperimentUtils import restore_session
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.classes.system.system_utils import generate_default_system_configuration
from discopop_library.discopop_optimizer.optimization.symbolic_evaluation import SymbolicEvaluator
from discopop_library.discopop_optimizer.optimization.validation import check_configuration_validity
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at
from discopop_library.global_data.version.utils import get_version
from discopop_library.result_classes.DetectionResult import DetectionResult

Optimize = Callable[..., Experiment]

DUMP = Path("explorer") / "detection_result_dump.json"
SUGGESTIONS = {("1:6", "do_all", 1), ("1:6", "do_all", 2), ("1:7", "do_all", 1), ("1:19", "do_all", 1)}
SUGGESTIONS |= {("1:13", "reduction", 1)}


def _get_loops(experiment: Experiment) -> List[Loop]:
    graph = experiment.optimization_graph
    return [node for node in (data_at(graph, node_id) for node_id in graph.nodes) if type(node) is Loop]


def _decode(path: Path) -> DetectionResult:
    result: DetectionResult = jsonpickle.decode(path.read_text(), keys=True)
    return result


def _get_suggestions(result: DetectionResult) -> Set[Tuple[str, str, int]]:
    suggestions = {(str(p.start_line), "do_all", p.collapse_level) for p in result.patterns.do_all}
    return suggestions | {(str(p.start_line), "reduction", 1) for p in result.patterns.reduction}


def _write_hotspots(directory: Path, functions: Dict[str, int]) -> None:
    """Hotspot data with the given functions (name -> line) as the hot ones."""
    regions = [
        {"typ": "FUNCTION", "fid": 1, "lineNum": line, "name": name, "hotness": "YES", "avr": 1.0}
        for name, line in functions.items()
    ]
    (directory / "hotspot_detection").mkdir()
    (directory / "hotspot_detection" / "Hotspots.json").write_text(json.dumps({"code_regions": regions}))


def _slow_down(directory: Path) -> None:
    """A slow system, on which parallelizing the few iterations of the test program pays off."""
    path = directory / "optimizer" / "system_configuration.json"
    path.parent.mkdir()
    generate_default_system_configuration(str(path))
    configuration = json.loads(path.read_text())
    configuration["devices"][0]["frequency"] = 100000
    path.write_text(json.dumps(configuration))


def test_the_suggestions_arrive_at_their_loops(explored_program: Path, optimize: Optimize) -> None:
    suggested = _decode(explored_program / DUMP)
    assert _get_suggestions(suggested) == SUGGESTIONS

    experiment = optimize(explored_program)

    graph = experiment.optimization_graph
    for pattern in suggested.patterns.do_all + suggested.patterns.reduction:
        [option] = experiment.suggestion_to_node_ids_dict[pattern.pattern_id]
        loop = data_at(graph, option)
        assert type(loop) is Loop and loop.position == pattern.start_line
        assert loop.suggestion is not None and loop.suggestion.pattern_id == pattern.pattern_id
    sequential = [loop for loop in _get_loops(experiment) if loop.represents_sequential_version()]
    assert {loop.position for loop in sequential} == {"1:6", "1:7", "1:13", "1:19", "1:22"}
    assert "1:22" not in {loop.position for loop in _get_loops(experiment) if loop.suggestion is not None}


def test_the_loops_have_the_profiled_iterations(explored_program: Path, optimize: Optimize) -> None:
    experiment = optimize(explored_program)

    profiled = {"1:6": 8, "1:7": 6, "1:13": 8, "1:19": 8, "1:22": 7}
    originals = [loop for loop in _get_loops(experiment) if loop.cu_id is not None and loop.iterations != 1]
    assert {loop.position: loop.iterations for loop in originals} == profiled


def test_the_results_can_be_loaded_again(explored_program: Path, optimize: Optimize) -> None:
    suggested = _decode(explored_program / DUMP)

    experiment = optimize(explored_program)

    result = _decode(explored_program / "optimizer" / "detection_result_dump.json")
    assert set(result.pet.g.nodes) == set(suggested.pet.g.nodes)
    assert result.version == get_version()
    # nothing is lost, and what the optimizer adds is in the dump, in patterns.json and in the experiment
    assert set(suggested.patterns.get_pattern_ids()) < set(result.patterns.get_pattern_ids())
    assert sorted(result.patterns.get_pattern_ids()) == sorted(experiment.detection_result.patterns.get_pattern_ids())
    written = json.loads((explored_program / "optimizer" / "patterns.json").read_text())
    assert "pet" not in written
    assert sorted(p["pattern_id"] for patterns in written["patterns"].values() for p in patterns) == sorted(
        result.patterns.get_pattern_ids()
    )


def test_the_selected_configuration_is_written(explored_program: Path, optimize: Optimize) -> None:
    _slow_down(explored_program)

    experiment = optimize(explored_program, optimization_level=1)

    written = json.loads((explored_program / "optimizer" / "patterns.json").read_text())["patterns"]
    selected = written["optimizer_output"][-1]
    pattern_id = (explored_program / "optimizer" / "evolutionary_pattern_id.txt").read_text()
    assert selected["pattern_id"] == int(pattern_id)
    # one suggestion per loop nest which is worth it, all of them written to the same file
    positions = {p["pattern_id"]: p["start_line"] for p in written["do_all"] + written["reduction"]}
    assert sorted(positions[p["pattern_id"]] for p in selected["applied_patterns"]) == ["1:13", "1:19", "1:6"]
    assert {p["device_id"] for p in selected["applied_patterns"]} == {0}
    evaluator = SymbolicEvaluator(experiment, experiment.arguments)
    replaced = {data_at(experiment.optimization_graph, option).original_cu_id for option in selected["decisions"]}
    kept = [
        loop
        for loop in evaluator.sequential
        if data_at(experiment.optimization_graph, loop).original_cu_id not in replaced
    ]
    configuration = kept + selected["decisions"]
    assert check_configuration_validity(experiment, experiment.arguments, configuration)
    assert evaluator.get_profiled_costs(configuration) < evaluator.get_profiled_costs(evaluator.sequential)


def test_without_any_suggestions_the_program_stays_sequential(explored_program: Path, optimize: Optimize) -> None:
    result = _decode(explored_program / DUMP)
    result.patterns.do_all = []
    result.patterns.reduction = []
    (explored_program / DUMP).write_text(result.dump_to_pickled_json())

    experiment = optimize(explored_program, optimization_level=1)

    assert all(loop.represents_sequential_version() for loop in _get_loops(experiment))
    assert experiment.detection_result.patterns.optimizer_output == []


# --- missing, damaged and outdated files ---


@pytest.mark.parametrize("name", ["explorer/patterns.json", "FileMapping.txt"])
def test_missing_results_of_the_explorer(explored_program: Path, optimize: Optimize, name: str) -> None:
    (explored_program / name).unlink()

    with pytest.raises(FileNotFoundError, match="execute the discopop_explorer") as error:
        optimize(explored_program)

    assert str(explored_program / name) in str(error.value)


def test_a_missing_dump_is_named(explored_program: Path, optimize: Optimize) -> None:
    (explored_program / DUMP).unlink()

    with pytest.raises(FileNotFoundError, match="detection_result_dump.json"):
        optimize(explored_program)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="the errors do not tell which file is damaged")
@pytest.mark.parametrize(
    "name, content",
    [
        (str(DUMP), ""),
        (str(DUMP), "{}"),
        # a class which the current version does not have: jsonpickle returns a dictionary
        (str(DUMP), '{"py/object": "discopop_library.result_classes.Removed.DetectionResult"}'),
        ("explorer/patterns.json", ""),
        ("hotspot_detection/Hotspots.json", ""),
    ],
    ids=["empty dump", "dump without content", "dump of a removed class", "empty patterns", "empty hotspots"],
)
def test_a_damaged_file_is_named(explored_program: Path, optimize: Optimize, name: str, content: str) -> None:
    (explored_program / name).parent.mkdir(exist_ok=True)
    (explored_program / name).write_text(content)

    with pytest.raises(Exception) as error:
        optimize(explored_program)

    assert Path(name).name in str(error.value)


@pytest.mark.parametrize("version", ["0.0.1", None])
def test_a_dump_of_another_version_causes_a_warning(explored_program: Path, optimize: Optimize, version: Any) -> None:
    dump = json.loads((explored_program / DUMP).read_text())
    if version is None:
        del dump["version"]
    else:
        dump["version"] = version
    (explored_program / DUMP).write_text(json.dumps(dump))

    with pytest.warns(UserWarning, match="might be outdated" if version is None else "version: 0.0.1; current: "):
        optimize(explored_program)


def test_a_dump_of_the_same_version_causes_no_warning(explored_program: Path, optimize: Optimize) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        optimize(explored_program)

    assert not [w for w in caught if "DetectionResult" in str(w.message)]


@pytest.mark.xfail(
    strict=True,
    raises=AttributeError,
    reason="PatternStorage has no lists for patterns which were not searched for, e.g. with --enable-patterns task",
)
def test_a_result_without_loop_patterns_can_be_loaded(explored_program: Path, optimize: Optimize) -> None:
    result = _decode(explored_program / DUMP)
    del result.patterns.do_all
    del result.patterns.reduction
    (explored_program / DUMP).write_text(result.dump_to_pickled_json())

    optimize(explored_program)


@pytest.mark.xfail(
    strict=True,
    raises=KeyError,
    reason="load_file_mapping drops the file with a warning, printing the first decision then fails before the results "
    "are saved",
)
def test_the_source_code_may_be_missing(explored_program: Path, optimize: Optimize) -> None:
    (explored_program / "FileMapping.txt").write_text("1\t/does/not/exist/code.cpp\n")

    with pytest.warns(UserWarning, match="/does/not/exist/code.cpp"):
        optimize(explored_program, optimization_level=1)


# --- hotspots ---


def _get_functions_with_options(experiment: Experiment) -> Set[str]:
    lines = {"1:6": "_Z4fillv", "1:7": "_Z4fillv", "1:13": "_Z3sumv", "1:19": "main", "1:22": "main"}
    graph = experiment.optimization_graph
    options = [data_at(graph, node) for nodes in experiment.suggestion_to_node_ids_dict.values() for node in nodes]
    return {lines[cast(Loop, option).position] for option in options}


def test_only_the_loops_of_hot_functions_are_considered(
    explored_program: Path, optimize: Optimize, tmp_path: Path
) -> None:
    all_functions = Path(shutil.copytree(explored_program, tmp_path / "all" / ".discopop"))
    _write_hotspots(explored_program, {"main": 18, "_Z3sumv": 11})

    experiment = optimize(explored_program)

    assert _get_functions_with_options(experiment) == {"main", "_Z3sumv"}
    # the loops of the other functions contribute to the costs
    positions = [{loop.position for loop in _get_loops(e)} for e in (experiment, optimize(all_functions))]
    assert "1:6" in positions[0] and positions[0] == positions[1]


def test_a_hot_function_is_found_if_its_id_names_another_file(explored_program: Path, optimize: Optimize) -> None:
    _write_hotspots(explored_program, {"main": 18, "_Z4fillv": 5})

    assert _get_functions_with_options(optimize(explored_program)) == {"main", "_Z4fillv"}


def test_the_configurations_differ_if_main_is_not_hot(explored_program: Path, optimize: Optimize) -> None:
    _slow_down(explored_program)
    _write_hotspots(explored_program, {"_Z3sumv": 11})

    experiment = optimize(explored_program)

    evaluator = SymbolicEvaluator(experiment, experiment.arguments)
    sequential = list(evaluator.options_by_loop)
    [loop] = [
        node for node in sequential if cast(Loop, data_at(experiment.optimization_graph, node)).position == "1:13"
    ]
    parallel = [evaluator.options_by_loop[loop][0] if node == loop else node for node in sequential]
    assert evaluator.get_profiled_costs(parallel) < evaluator.get_profiled_costs(sequential)


# --- loop nests collapsed by the explorer ---


def _get_nest(experiment: Experiment) -> Tuple[int, int]:
    """The options for the loop nest collapsed by the explorer and for its inner loop."""
    patterns = experiment.detection_result.patterns.do_all
    [collapsed] = [p for p in patterns if p.collapse_level == 2 and p.collapsed_pattern_ids]
    [inner] = [p for p in patterns if p.start_line == "1:7"]
    options = experiment.suggestion_to_node_ids_dict
    return options[collapsed.pattern_id][0], options[inner.pattern_id][0]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="the importer treats a collapsed do-all of the explorer like one of the outer loop only",
)
def test_a_nest_collapsed_by_the_explorer_excludes_its_inner_loop(explored_program: Path, optimize: Optimize) -> None:
    """A pragma between two collapsed loops does not compile (DoAllInfo.collapsed_pattern_ids)."""
    experiment = optimize(explored_program, allow_nested_parallelism=True)

    assert not check_configuration_validity(experiment, experiment.arguments, list(_get_nest(experiment)))


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="the importer ignores the collapse level of the suggestion"
)
def test_a_nest_collapsed_by_the_explorer_has_the_iterations_of_the_nest(
    explored_program: Path, optimize: Optimize
) -> None:
    experiment = optimize(explored_program)

    nest = data_at(experiment.optimization_graph, _get_nest(experiment)[0])
    assert isinstance(nest, Loop) and (nest.collapse_level, nest.iterations) == (2, 48)


# --- the session for the interactive optimizer ---


def test_a_session_can_be_restored(explored_program: Path, optimize: Optimize) -> None:
    experiment = optimize(explored_program)

    restored = restore_session(str(explored_program / "optimizer" / "last_experiment.pickle"))

    assert set(restored.optimization_graph.edges) == set(experiment.optimization_graph.edges)
    assert restored.suggestion_to_node_ids_dict == experiment.suggestion_to_node_ids_dict


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Experiment keeps the values of the symbols in class attributes, which are not part of the pickle",
)
def test_a_restored_session_holds_the_values_of_the_symbols(
    explored_program: Path, optimize: Optimize, shared_state: Callable[[], None]
) -> None:
    substitutions = dict(optimize(explored_program).substitutions)
    assert substitutions

    shared_state()  # a new process

    restored = restore_session(str(explored_program / "optimizer" / "last_experiment.pickle"))
    assert dict(restored.substitutions) == substitutions
