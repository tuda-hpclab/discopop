# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Selects the combination of parallel loops which saves the most time in the runs of the hotspot detection.

The runs show how the loops behave for different inputs: a parallel loop saves a share of its measured time and costs
its start-up delay for every entry, in every run. Nothing is assumed about how the inputs of the runs differ, and none
of them has to be the input of the dependence profiling. The savings are summed over the runs, i.e. every run counts,
and a run counts the more, the longer it takes.

The result is meant to rank the combinations relative to the sequential program, not to predict execution times.
"""

import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, cast

import numpy

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.LoopNode import LoopNode
from discopop_explorer.pattern_detectors.loop_collapse_analysis import get_cleanly_nested_child_loop
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.detailed_hotspot_loader import (
    HotspotRegionInfo,
    is_loop_with_entries,
    load_detailed_hotspots,
)
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.optimization.symbolic_evaluation import SymbolicEvaluator
from discopop_library.discopop_optimizer.optimization.validation import check_configuration_validity
from discopop_library.discopop_optimizer.utilities.MOGUtilities import apply_options
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at
from discopop_library.discopop_optimizer.utilities.visualization.cost_model_plots import SolutionHistory

logger = logging.getLogger("Optimizer")

# in the directory "optimizer": the rated loops, for the GUI (ProjectManager/services/optimizer_selection.py)
SELECTION_FILE = "selection.json"


@dataclass
class Measurements:
    """The times (in seconds) and entries of the loops in the runs of the hotspot detection."""

    program: Dict[int, float]  # run -> time of the program
    # (file id, line) -> run -> (time, entries). A loop is missing in the runs which did not execute it
    loops: Dict[Tuple[int, int], Dict[int, Tuple[float, int]]]


@dataclass
class Candidate:
    """A parallel version of a loop."""

    option: int
    position: Tuple[int, int]
    label: str
    is_collapsed: bool
    savings: Dict[int, float]  # run -> saved time in seconds; negative if the start-up takes longer
    # run -> the same for 1, 2, ... threads; empty without a formula, which is needed for other numbers of threads
    scaling: Dict[int, List[float]]

    @property
    def total(self) -> float:
        return sum(self.savings.values())


def load_measurements(dot_discopop: str) -> Optional[Measurements]:
    """None if there is no hotspot data, or none with the entries of the loops (measured by an older version)."""
    regions = load_detailed_hotspots(dot_discopop)
    mains = [r for r in regions if r.node_type == HotspotNodeType.FUNCTION and r.name == "main"]
    if not mains or not mains[0].runs:
        return None
    loops: Dict[Tuple[int, int], Dict[int, Tuple[float, int]]] = dict()
    for region in regions:
        if is_loop_with_entries(region):
            loops[(region.file_id, region.start_line)] = _by_run(region)
    if not loops:
        return None
    return Measurements(dict(zip(mains[0].runs, mains[0].runtimes)), loops)


def _by_run(region: HotspotRegionInfo) -> Dict[int, Tuple[float, int]]:
    return {run: (time, cast(int, entries)) for run, time, entries in zip(region.runs, region.runtimes, region.entries)}


def select_by_measurements(evaluator: SymbolicEvaluator, measurements: Measurements, optimizer_dir: str) -> List[int]:
    """Returns the configuration with the largest savings, and writes the rated loops to SELECTION_FILE."""
    slowdown = evaluator.experiment.get_system().get_hotspot_slowdown()
    program = {run: time / slowdown for run, time in measurements.program.items()}
    print(
        "Selecting the loops by their times and entries in "
        + str(len(program))
        + " run(s) of the hotspot detection (hotspot_slowdown: "
        + f"{slowdown:g})"
    )
    candidates, unrated = _get_candidates(evaluator, measurements, slowdown)
    worthwhile = {c.option: c for c in candidates if c.total > 0}
    conflicts = _get_conflicts(evaluator, list(worthwhile.values()))
    selected = _find_best_combination(
        {option: _get_rank(candidate) for option, candidate in worthwhile.items()}, conflicts
    )
    selected = _ensure_validity(evaluator, sorted(selected, key=lambda option: -worthwhile[option].total))
    _print_savings(candidates, set(selected), unrated, program)
    with open(os.path.join(optimizer_dir, SELECTION_FILE), "w") as f:
        json.dump(_describe(evaluator, candidates, set(selected), conflicts, unrated, program), f, indent=4)
    return apply_options(evaluator.experiment.optimization_graph, evaluator.sequential, selected)


def _get_candidates(
    evaluator: SymbolicEvaluator, measurements: Measurements, slowdown: float
) -> Tuple[List[Candidate], List[str]]:
    """The candidates and the labels of the loops without usable measurements."""
    experiment = evaluator.experiment
    graph = experiment.optimization_graph
    host = experiment.get_system().get_host_device_id()
    candidates: List[Candidate] = []
    unrated: List[str] = []
    for loop, options in evaluator.options_by_loop.items():
        pet_node = cast(
            LoopNode, experiment.detection_result.pet.node_at(cast(NodeID, data_at(graph, loop).original_cu_id))
        )
        position = _get_position(pet_node)
        path = experiment.file_mapping.get(position[0])
        name = (path.name if path is not None else str(position[0])) + ":" + str(position[1])
        if position not in measurements.loops:
            unrated.append(name)
            continue
        for option in options:
            node = cast(Loop, data_at(graph, option))
            if node.device_id != host:
                # the costs of the data transfers are only known for the input of the dependence profiling
                continue
            if not check_configuration_validity(
                experiment, evaluator.arguments, apply_options(graph, evaluator.sequential, [option])
            ):
                continue
            device = experiment.get_system().get_device(node.device_id)
            model = experiment.get_system().get_parallel_loop_model(device, str(node.suggestion_type))
            speedup = float(device.get_measured_speedup())
            delay = device.get_start_up_delay(str(node.suggestion_type))
            level = max(node.collapse_level, getattr(node.suggestion, "collapse_level", 1))
            savings = {}
            scaling = {}
            for run, (time, entries) in measurements.loops[position].items():
                counted = _count_iterations(experiment, measurements, pet_node, run)
                # those of a collapsed loop are the ones of the whole nest
                iterations = max(node.iterations, counted) if level > 1 else counted or node.iterations
                if model is not None:
                    counts = numpy.arange(1, model.max_threads + 1)
                    scaling[run] = [
                        float(s) for s in model.get_saved_time(counts, time / slowdown, entries, iterations)
                    ]
                    savings[run] = scaling[run][int(device.get_thread_count()) - 1]
                else:
                    saved_share = 1 - 1 / max(1, min(speedup, iterations))
                    savings[run] = time / slowdown * saved_share - entries * delay / 1e6
            label = name + " " + str(node.suggestion_type) + (f" collapse({level})" if level > 1 else "")
            candidates.append(Candidate(option, position, label, level > 1, savings, scaling))
    return candidates, unrated


def _get_position(loop: LoopNode) -> Tuple[int, int]:
    """The file id of a node is the one of its translation unit, if the loop is part of a header."""
    return loop.source_file_id or loop.file_id, loop.start_line


def _count_iterations(experiment: Experiment, measurements: Measurements, loop: LoopNode, run: int) -> float:
    """The iterations per entry in a run, 0 if they are not known. The hotspot detection does not count them, but the
    only loop directly inside of a loop is entered once per iteration. The dependence profiling can have a smaller
    input, whose iterations would limit the speedup too much."""
    inner = get_cleanly_nested_child_loop(experiment.detection_result.pet, loop.id)
    entries = measurements.loops[_get_position(loop)][run][1]
    if inner is None or entries == 0:
        return 0
    return measurements.loops.get(_get_position(inner), {}).get(run, (0, 0))[1] / entries


def _get_rank(candidate: Candidate) -> Tuple[int, int]:
    """If the savings do not tell the collapsed version of a loop from the other one, that one is preferred: the gain is
    not known, and it needs fewer changes. Nanoseconds, as sums of floats depend on the order."""
    return round(candidate.total * 1e9), -1 if candidate.is_collapsed else 0


def _get_conflicts(evaluator: SymbolicEvaluator, candidates: List[Candidate]) -> Dict[int, Set[int]]:
    """The options which can not be combined with an option."""
    graph = evaluator.experiment.optimization_graph
    conflicts: Dict[int, Set[int]] = {candidate.option: set() for candidate in candidates}
    for index, first in enumerate(candidates):
        for second in candidates[index + 1 :]:
            options = [first.option, second.option]
            # loops at the same position, e.g. of two instances of a template, share the measured time and the pragma
            if first.position != second.position:
                configuration = apply_options(graph, evaluator.sequential, options)
                if set(options).issubset(configuration) and check_configuration_validity(
                    evaluator.experiment, evaluator.arguments, configuration
                ):
                    continue
            conflicts[first.option].add(second.option)
            conflicts[second.option].add(first.option)
    return conflicts


def _find_best_combination(ranks: Dict[int, Tuple[int, int]], conflicts: Dict[int, Set[int]]) -> List[int]:
    """The options without conflicts and with the largest sum of ranks. An outer loop has to save more than all of its
    inner loops which can be combined, so comparing pairs is not sufficient."""
    known: Dict[FrozenSet[int], List[int]] = dict()

    def total(options: List[int]) -> Tuple[int, int]:
        return sum(ranks[o][0] for o in options), sum(ranks[o][1] for o in options)

    def find(options: FrozenSet[int]) -> List[int]:
        if options not in known:
            known[options] = [o for component in _get_components(options, conflicts) for o in solve(component)]
        return known[options]

    def solve(component: FrozenSet[int]) -> List[int]:
        """The options of a component are connected by conflicts."""
        if len(component) == 1:
            return list(component)
        # decide the option with the most conflicts first, the others are often independent without it
        option = min(component, key=lambda o: (-len(conflicts[o] & component), o))
        with_option = [option] + find(component - conflicts[option] - {option})
        without_option = find(component - {option})
        return with_option if total(with_option) >= total(without_option) else without_option

    return sorted(find(frozenset(ranks)))


def _get_components(options: FrozenSet[int], conflicts: Dict[int, Set[int]]) -> List[FrozenSet[int]]:
    components: List[FrozenSet[int]] = []
    remaining = set(options)
    while remaining:
        queue = [min(remaining)]
        component: Set[int] = set()
        while queue:
            option = queue.pop()
            if option in component:
                continue
            component.add(option)
            queue += (conflicts[option] & remaining) - component
        remaining -= component
        components.append(frozenset(component))
    return components


def _ensure_validity(evaluator: SymbolicEvaluator, options: List[int]) -> List[int]:
    """The conflicts only cover pairs. If the entire combination is not valid, drops options from the end of the list
    until it is."""
    graph = evaluator.experiment.optimization_graph
    kept: List[int] = []
    if check_configuration_validity(
        evaluator.experiment, evaluator.arguments, apply_options(graph, evaluator.sequential, options)
    ):
        return options
    for option in options:
        configuration = apply_options(graph, evaluator.sequential, kept + [option])
        if check_configuration_validity(evaluator.experiment, evaluator.arguments, configuration):
            kept.append(option)
        else:
            logger.warning("Not combinable with the other selected loops: " + str(option))
    return kept


def _describe(
    evaluator: SymbolicEvaluator,
    candidates: List[Candidate],
    selected: Set[int],
    conflicts: Dict[int, Set[int]],
    unrated: List[str],
    program: Dict[int, float],
) -> Dict[str, Any]:
    """The rated loops, the most beneficial first. excluded_by: the selected loops which can not be combined with a loop
    that would save time as well."""
    system = evaluator.experiment.get_system()
    total = sum(program.values())
    labels = {candidate.option: candidate.label for candidate in candidates}
    loops = [
        {
            "suggestion": evaluator.experiment.node_id_to_suggestion_dict[candidate.option],
            "loop": candidate.label,
            "selected": candidate.option in selected,
            "saved_share": candidate.total / total,
            "saved_times": candidate.savings,
            # for 1, 2, ... threads, only of the selected loops: the selection is the one for "threads"
            "scaling": candidate.scaling if candidate.option in selected else {},
            "excluded_by": sorted(labels[o] for o in conflicts.get(candidate.option, set()) & selected),
        }
        for candidate in sorted(candidates, key=lambda c: (-c.total, c.option))
    ]
    return {
        "loops": loops,
        "not_considered": list(dict.fromkeys(unrated)),
        # in s, by the run of the hotspot detection like saved_times: predicts the speedup for each input
        "program_times": program,
        "threads": int(system.get_device(system.get_host_device_id()).get_thread_count()),
        # the GUI marks the prediction as out of date if this file changes
        "system_configuration": evaluator.arguments.system_configuration_path,
    }


def _print_savings(
    candidates: List[Candidate], selected: Set[int], unrated: List[str], program: Dict[int, float]
) -> None:
    runs = sorted(program)
    total = sum(program.values())

    def format_row(values: List[float]) -> str:
        return "".join(f"{value:9.1%}" for value in values)

    print("Saved share of the time of the sequential program, per run and for all runs weighted by their time")
    width = max([len(c.label) for c in candidates] + [len("combination")]) + 2
    print(" " * (width + 2) + "".join(f"{'run ' + str(run):>9}" for run in runs) + f"{'all':>9}")
    for candidate in sorted(candidates, key=lambda c: (-c.total, c.option)):
        shares = [candidate.savings.get(run, 0.0) / program[run] for run in runs]
        mark = "* " if candidate.option in selected else "  "
        print(mark + f"{candidate.label:<{width}}" + format_row(shares + [candidate.total / total]))
    chosen = [c for c in candidates if c.option in selected]
    shares = [sum(c.savings.get(run, 0.0) for c in chosen) / program[run] for run in runs]
    print("* " + f"{'combination':<{width}}" + format_row(shares + [sum(c.total for c in chosen) / total]))
    history = SolutionHistory(100.0, "%")
    for candidate in sorted(chosen, key=lambda c: -c.total):
        history.add_step(history.values[-1] - 100 * candidate.total / total, candidate.label)
    history.print_plot()
    if unrated:
        print("Not considered, as the hotspot data holds no time or entries: " + ", ".join(dict.fromkeys(unrated)))
