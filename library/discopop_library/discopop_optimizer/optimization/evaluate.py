# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import copy
from typing import Dict, FrozenSet, List, Optional, Set, Tuple, cast
import warnings

import networkx as nx  # type: ignore
from sympy import Expr, Integer, Symbol, sympify  # type: ignore
import sympy
from discopop_library.discopop_optimizer.CostModels.CostModel import CostModel
from discopop_library.discopop_optimizer.CostModels.DataTransfer.DataTransferCosts import add_data_transfer_costs
from discopop_library.discopop_optimizer.CostModels.utilities import (
    get_performance_models_for_functions,
)
from discopop_library.discopop_optimizer.DataTransfers.NewDataTransfers import calculate_data_transfers_by_models

from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.context.ContextObject import ContextObject
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    get_all_function_nodes,
    get_all_nodes_in_function,
)
from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at


class FunctionResultCache(object):
    """The results of the functions of a graph, which only depend on the decisions within the respective function. The
    graph must not be modified while a cache is used."""

    def __init__(self, graph: nx.DiGraph):
        self.nodes_by_function = {
            function: set(get_all_nodes_in_function(graph, function)) for function in get_all_function_nodes(graph)
        }
        # the models of the function and the values which the evaluation assigned to the symbols of its loops
        self.results: Dict[
            Tuple[int, FrozenSet[int]], Tuple[List[Tuple[CostModel, ContextObject]], Dict[Symbol, Expr]]
        ] = dict()


def evaluate_configuration(
    experiment: Experiment,
    decisions: List[int],
    arguments: OptimizerArguments,
    cache: Optional[FunctionResultCache] = None,
) -> Tuple[Tuple[int, ...], Expr, ContextObject]:
    """Evaluate the configuration specified by the decisions for the current set of substitutions.
    Returns the used decisions and the calculated costs as a tuple.
    Note: To compare values across ranges of system specifications, use the ranges obtainable via
    System.get_symbol_values_and_distributions
    to update the substitutions and execute evaluate_configuration for each set of values."""
    result = Expr(-42)
    graph = experiment.optimization_graph
    cache = cache if cache is not None else FunctionResultCache(graph)
    # get main function
    main_function: Optional[FunctionRoot] = None
    selected_function_models: Dict[FunctionRoot, Tuple[CostModel, ContextObject]] = dict()
    for function_id, function_nodes in cache.nodes_by_function.items():
        function = cast(FunctionRoot, data_at(graph, function_id))
        if function.name == "main":
            main_function = function
        key = (function_id, frozenset(function_nodes.intersection(decisions)))
        if key not in cache.results:
            cache.results[key] = __evaluate_function(experiment, function_id, function_nodes, set(decisions))
        models, loop_costs = cache.results[key]
        experiment.substitutions.update(loop_costs)
        if len(models) > 1:
            warnings.warn("Selection for function:" + function.name + " not unambiguous!")
            for m, c in models:
                print("--> ", m.path_decisions)
        elif len(models) < 1:
            raise ValueError("No generated models for function:", function.name, " for decisions: ", decisions)
        selected_function_models[function] = models[0]
    if main_function is None:
        raise ValueError("No main function found!")

    # apply selected substitutions
    # collect substitutions
    local_substitutions = dict(experiment.substitutions)
    for function in selected_function_models:
        # register substitution
        local_substitutions[cast(Symbol, function.sequential_costs)] = selected_function_models[function][
            0
        ].sequential_costs
        local_substitutions[cast(Symbol, function.parallelizable_costs)] = selected_function_models[function][
            0
        ].parallelizable_costs

    result_model = copy.deepcopy(selected_function_models[main_function][0])
    result_context = copy.deepcopy(selected_function_models[main_function][1])

    _remove_recursive_calls(
        local_substitutions, result_model.parallelizable_costs.free_symbols | result_model.sequential_costs.free_symbols
    )

    # perform iterative substitutions
    modification_found = True
    while modification_found:
        modification_found = False
        # note: xreplace is much faster than subs and equivalent here, as only symbols are replaced
        # apply substitution to parallelizable costs
        tmp_model = result_model.parallelizable_costs.xreplace(local_substitutions)
        if tmp_model != result_model.parallelizable_costs:
            modification_found = True
        result_model.parallelizable_costs = tmp_model

        # apply substitutions to sequential costs
        tmp_model = result_model.sequential_costs.xreplace(local_substitutions)
        if tmp_model != result_model.sequential_costs:
            modification_found = True
        result_model.sequential_costs = tmp_model

    # replace Expr(0) with 0
    result_model.sequential_costs = result_model.sequential_costs.subs({Expr(Integer(0)): Integer(0)})
    result_model.parallelizable_costs = result_model.parallelizable_costs.subs({Expr(Integer(0)): Integer(0)})

    # unmark replaced free symbols
    for symbol in experiment.substitutions:
        if symbol in experiment.free_symbols:
            experiment.free_symbols.remove(symbol)

    # calculate costs
    result = sympy.re(result_model.parallelizable_costs + result_model.sequential_costs) + sympy.im(
        result_model.parallelizable_costs + result_model.sequential_costs
    )

    return (tuple(decisions), result, result_context)


def _remove_recursive_calls(substitutions: Dict[Symbol, Expr], symbols: Set[Symbol]) -> None:
    """The costs of a recursive function contain themselves, so replacing the symbols would never end. The recursive
    calls are regarded as free. symbols: the symbols of the expression the substitutions will be applied to."""
    active: Set[Symbol] = set()
    finished: Set[Symbol] = set()
    stack = [(symbol, False) for symbol in symbols]
    while stack:
        symbol, is_done = stack.pop()
        if is_done:
            active.remove(symbol)
            finished.add(symbol)
        elif symbol in substitutions and symbol not in finished and symbol not in active:
            contained = sympify(substitutions[symbol]).free_symbols
            active.add(symbol)
            recursive = contained & active
            if recursive:
                warnings.warn("The costs of recursive function calls are not considered: " + str(recursive))
                substitutions[symbol] = substitutions[symbol].xreplace({s: Integer(0) for s in recursive})
            stack.append((symbol, True))
            stack += [(s, False) for s in contained - recursive]


def __evaluate_function(
    experiment: Experiment, function_id: int, function_nodes: Set[int], decisions: Set[int]
) -> Tuple[List[Tuple[CostModel, ContextObject]], Dict[Symbol, Expr]]:
    graph = experiment.optimization_graph
    models_without_context = get_performance_models_for_functions(
        experiment, graph, restrict_to_decisions=decisions, functions=[function_id]
    )
    models = calculate_data_transfers_by_models(graph, models_without_context, experiment)
    models = add_data_transfer_costs(graph, models, experiment)
    # the costs of a loop body are not part of the model, but registered as values of the symbols of the loop
    loop_costs: Dict[Symbol, Expr] = dict()
    for node_id in function_nodes:
        loop = data_at(graph, node_id)
        if isinstance(loop, Loop):
            for symbol in (loop.per_iteration_parallelizable_workload, loop.per_iteration_sequential_workload):
                loop_costs[symbol] = experiment.substitutions[symbol]
    return models[cast(FunctionRoot, data_at(graph, function_id))], loop_costs
