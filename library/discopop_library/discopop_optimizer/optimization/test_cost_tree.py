# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from discopop_library.ProjectManager.services.cost_tree import CostTree, read_cost_tree
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.Variables.ExperimentUtils import (
    initialize_free_symbol_ranges_and_distributions,
)
from discopop_library.discopop_optimizer.optimization.cost_tree import describe_costs
from discopop_library.discopop_optimizer.optimization.symbolic_evaluation import SymbolicEvaluator
from discopop_library.discopop_optimizer.optimization.validation import check_configuration_validity
from discopop_library.discopop_optimizer.utilities.MOGUtilities import apply_options
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at


def _compare(evaluator: SymbolicEvaluator, factor: int) -> CostTree:
    """The tree has to lead to the costs the optimizer calculates, for every parallel version of a loop. The iterations
    of all loops which are not collapsed are multiplied by the factor."""
    tree = CostTree(describe_costs(evaluator, []))
    graph = evaluator.experiment.optimization_graph
    configurations: List[List[int]] = [[]] + [[option] for option in tree.loop_by_option]
    for options in configurations:
        configuration = apply_options(graph, evaluator.sequential, options)
        if not check_configuration_validity(evaluator.experiment, evaluator.arguments, configuration):
            continue
        collapsed = {loop for option in options for loop in tree.get_option(option).collapsed_loops}
        changed = {loop: symbol for loop, symbol in evaluator.symbol_by_loop.items() if loop not in collapsed}
        values = dict(evaluator.profiled_iterations)
        values.update({symbol: factor * values[symbol] for symbol in changed.values()})
        iterations = {loop: values[symbol] for loop, symbol in changed.items()}
        expected = float(evaluator.evaluate(configuration)[0].xreplace(values))
        assert tree.get_total(tree.evaluate(options, iterations)) == pytest.approx(expected, rel=1e-9), options
    return tree


@pytest.mark.parametrize("factor", [1, 7])
@pytest.mark.parametrize("has_formulas", [False, True])
def test_the_tree_leads_to_the_costs_of_the_optimizer(
    explored_program: Path,
    optimize: Callable[..., Experiment],
    microbench_file: str,
    has_formulas: bool,
    factor: int,
) -> None:
    path = microbench_file if has_formulas else "None"
    experiment = optimize(explored_program, doall_microbench_file=path, reduction_microbench_file=path)
    tree = _compare(SymbolicEvaluator(experiment, experiment.arguments), factor)

    options = [tree.get_option(option) for option in tree.loop_by_option]
    assert set(tree.models) == ({"do_all", "reduction"} if has_formulas else set())
    assert {option.label for option in options} >= {"do_all", "do_all collapse(2)", "reduction"}
    [nest] = [option for option in options if option.collapsed_loops]
    assert tree.nodes[tree.loop_by_option[nest.id]].name == "code.cpp:6"
    assert [tree.nodes[loop].name for loop in nest.collapsed_loops] == ["code.cpp:7"]


def test_the_graph_is_not_changed(program: Experiment, add_option: Callable[..., int]) -> None:
    option = add_option(program, "1:2")
    initialize_free_symbol_ranges_and_distributions(program, program.arguments, program.get_system())
    evaluator = SymbolicEvaluator(program, program.arguments)
    before = {n: dict(data_at(program.optimization_graph, n).__dict__) for n in program.optimization_graph.nodes}
    substitutions = dict(program.substitutions)

    tree = _compare(evaluator, 3)

    assert list(tree.loop_by_option) == [option]
    after = {n: data_at(program.optimization_graph, n).__dict__ for n in program.optimization_graph.nodes}
    for node, attributes in before.items():
        for name in ("iterations_symbol", "sequential_workload", "parallelizable_workload", "overhead"):
            assert attributes.get(name) == after[node].get(name)
    assert program.substitutions == substitutions


def test_the_optimizer_writes_the_tree(explored_program: Path, optimize: Callable[..., Experiment]) -> None:
    optimize(explored_program, optimization_level=1)
    tree = read_cost_tree(str(explored_program))
    assert tree is not None
    names: Dict[str, Any] = {node.name.split("(")[0]: node for node in tree.nodes.values()}
    assert {"main", "fill", "sum", "code.cpp:19", "code.cpp:22"} <= set(names)
    # a loop without suggestions can be changed as well
    assert names["code.cpp:22"].options == () and names["code.cpp:22"].iterations > 0
