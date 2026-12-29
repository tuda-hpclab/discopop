# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The costs of a function are those of the path which the decisions select."""

from typing import Callable, Dict, List, Optional, Set

import pytest

from discopop_library.discopop_optimizer.CostModels.CostModel import CostModel
from discopop_library.discopop_optimizer.CostModels.utilities import get_performance_models_for_functions
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.Workload import Workload

AddOption = Callable[..., int]


def _get_models(experiment: Experiment, decisions: Optional[Set[int]] = None) -> Dict[str, List[CostModel]]:
    graph = experiment.optimization_graph
    models = get_performance_models_for_functions(experiment, graph, restrict_to_decisions=decisions)
    return {function.name: models[function] for function in models}


def test_a_function_without_options_has_a_single_path(program: Experiment) -> None:
    models = _get_models(program)

    assert {name: [model.path_decisions for model in models[name]] for name in models} == {"main": [[]], "helper": [[]]}


def test_all_combinations_of_the_options_are_paths(program: Experiment, add_option: AddOption) -> None:
    first, second = add_option(program, "1:2"), add_option(program, "1:3", "reduction")

    paths = [model.path_decisions for model in _get_models(program)["main"]]

    assert sorted(paths) == sorted([[2, 3], [2, second], [first, 3], [first, second]])


def test_the_decisions_select_the_path(program: Experiment, add_option: AddOption) -> None:
    first, second = add_option(program, "1:2"), add_option(program, "1:3")

    for decisions in ([2, 3], [2, second], [first, 3], [first, second]):
        [model] = _get_models(program, set(decisions))["main"]
        assert model.path_decisions == decisions


def test_loops_without_a_decision_are_sequential(program: Experiment, add_option: AddOption) -> None:
    first, _ = add_option(program, "1:2"), add_option(program, "1:3")

    [sequential] = _get_models(program, set())["main"]
    [partial] = _get_models(program, {first})["main"]

    assert (sequential.path_decisions, partial.path_decisions) == ([2, 3], [first, 3])


def test_functions_which_are_not_hot_keep_their_costs(program: Experiment) -> None:
    [expected] = _get_models(program)["helper"]
    program.hotspot_function_node_ids = [0]

    [helper] = _get_models(program)["helper"]

    assert helper.parallelizable_costs == expected.parallelizable_costs
    assert helper.sequential_costs == expected.sequential_costs


def test_an_incomplete_function_gets_constant_costs_with_a_warning(
    program: Experiment, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Workload, *_: object) -> CostModel:
        raise KeyError(self.node_id)

    monkeypatch.setattr(Workload, "get_cost_model", fail)

    with pytest.warns(UserWarning, match="No performance model for main"):
        [main] = _get_models(program)["main"]

    assert (int(main.parallelizable_costs), int(main.sequential_costs)) == (0, 1)
