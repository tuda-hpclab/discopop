# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Writes the cost functions of the program as a tree, for the GUI (ProjectManager/services/cost_tree.py).

The costs of the program are assembled from those of its functions and loops, which contain the costs of the functions
and loops inside of them as symbols. These definitions are written instead of the finished formula, which does not tell
the parts of the program from each other. They are created once, for the sequential program: a parallel version of a
loop only sets its factor and its overhead, which are symbols too. A definition is a sum of products:

    [[2.5], [1.0, "n4", "p4", "m4"]]  is  2.5 + n4 * p4 * m4

  p<id>, s<id>: the parallelizable resp. sequential costs (us) of a function or of an iteration of a loop
  n<id>: the iterations of a loop
  m<id>, o<id>: the factor for the parallelizable costs of a loop (1: sequential) and its overhead (us)

The overhead of an option is a number, or null if it depends on the loop: then it follows from the formula of its type
in "parallel_loop_models" (Microbench/parallel_loop_model.py) for n<id>, p<id> and "threads".
"""

import json
import logging
import os
from typing import Any, Dict, List, Tuple, cast

import sympy  # type: ignore
from sympy import Expr, Integer, Symbol

from discopop_library.discopop_optimizer.CostModels.CostModel import CostModel
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.optimization.evaluate import (
    FunctionResultCache,
    get_function_definitions,
    resolve_symbols,
)
from discopop_library.discopop_optimizer.optimization.symbolic_evaluation import SymbolicEvaluator
from discopop_library.discopop_optimizer.utilities.MOGUtilities import get_requirements
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at

logger = logging.getLogger("Optimizer")

COST_TREE_FILE = "cost_tree.json"

Definition = List[List[Any]]


class _UnsupportedCosts(Exception):
    pass


def write_cost_tree(evaluator: SymbolicEvaluator, selection: List[int], optimizer_dir: str) -> None:
    """selection: the configuration to show at first."""
    try:
        tree = describe_costs(evaluator, selection)
    except _UnsupportedCosts as error:
        logger.warning("The cost functions can not be shown as a tree: " + str(error))
        return
    with open(os.path.join(optimizer_dir, COST_TREE_FILE), "w") as f:
        json.dump(tree, f)


def describe_costs(evaluator: SymbolicEvaluator, selection: List[int]) -> Dict[str, Any]:
    graph = evaluator.experiment.optimization_graph
    options_by_loop = _get_options(evaluator)
    main, definitions = _get_definitions(evaluator)
    nodes: Dict[str, Dict[str, Any]] = dict()
    for node_id in sorted({int(name[1:]) for name in definitions}):
        node = data_at(graph, node_id)
        if isinstance(node, Loop):
            nodes[str(node_id)] = {
                "kind": "loop",
                "name": _get_position(evaluator, node),
                "iterations": node.iterations,
                "options": options_by_loop.get(node_id, []),
            }
        else:
            nodes[str(node_id)] = {"kind": "function", "name": cast(FunctionRoot, node).name}
    offered = {option["id"] for options in options_by_loop.values() for option in options}
    system = evaluator.experiment.get_system()
    host = system.get_device(system.get_host_device_id())
    models = {kind: system.get_parallel_loop_model(host, kind) for kind in ("do_all", "reduction")}
    return {
        "threads": int(host.get_thread_count()),
        "parallel_loop_models": {kind: model.to_json() for kind, model in models.items() if model is not None},
        "main": main,
        "nodes": nodes,
        "definitions": definitions,
        "selection": [option for option in selection if option in offered],
    }


def _get_position(evaluator: SymbolicEvaluator, loop: Loop) -> str:
    file_id, line = loop.position.split(":")
    path = evaluator.experiment.file_mapping.get(int(file_id))
    return (path.name if path is not None else file_id) + ":" + line


def _get_options(evaluator: SymbolicEvaluator) -> Dict[int, List[Dict[str, Any]]]:
    """The parallel versions of the loops for the CPU."""
    experiment = evaluator.experiment
    graph = experiment.optimization_graph
    # a loop of a collapsed nest is replaced by a copy
    original_by_node = {
        node: original for original, decision_set in evaluator.decision_sets.items() for node in decision_set
    }
    result: Dict[int, List[Dict[str, Any]]] = dict()
    for original, options in evaluator.options_by_loop.items():
        result[original] = []
        for option in options:
            node = cast(Loop, data_at(graph, option))
            if node.device_id != experiment.get_system().get_host_device_id():
                continue
            kind = str(node.suggestion_type)
            has_model = (
                experiment.get_system().get_parallel_loop_model(
                    experiment.get_system().get_device(node.device_id), kind
                )
                is not None
            )
            overhead = sympy.sympify(node.overhead.sequential_costs)
            overhead = overhead.xreplace(resolve_symbols(dict(experiment.substitutions), overhead.free_symbols))
            if overhead.free_symbols and not has_model:
                logger.warning("The overhead of a loop is not known: " + str(option))
                continue
            level = max(node.collapse_level, getattr(node.suggestion, "collapse_level", 1))
            result[original].append(
                {
                    "id": option,
                    "suggestion": experiment.node_id_to_suggestion_dict[option],
                    "type": kind,
                    "label": kind + (f" collapse({level})" if level > 1 else ""),
                    "factor": float(node.cost_multiplier.parallelizable_costs),
                    "overhead": None if has_model else float(overhead),
                    # runs the iterations of these loops as well, which are executed once then
                    "collapsed_loops": _get_collapsed_loops(evaluator, option, original_by_node),
                }
            )
    return result


def _get_collapsed_loops(evaluator: SymbolicEvaluator, option: int, original_by_node: Dict[int, int]) -> List[int]:
    graph = evaluator.experiment.optimization_graph
    collapsed: List[int] = []
    queue = get_requirements(graph, option)
    seen = {option}
    while queue:
        node = queue.pop()
        if node in seen:
            continue
        seen.add(node)
        queue += get_requirements(graph, node)
        if cast(Loop, data_at(graph, node)).represents_sequential_version():
            collapsed.append(original_by_node[node])
    return sorted(collapsed)


def _get_definitions(evaluator: SymbolicEvaluator) -> Tuple[int, Dict[str, Definition]]:
    """The id of the main function, and the definitions of everything it depends on."""
    experiment = evaluator.experiment
    graph = experiment.optimization_graph
    loops = {n: cast(Loop, data_at(graph, n)) for n in graph.nodes if isinstance(data_at(graph, n), Loop)}
    attributes = [dict(loop.__dict__) for loop in loops.values()]
    substitutions = dict(experiment.substitutions)
    names: Dict[Symbol, str] = dict()
    try:
        for node_id, loop in loops.items():
            costs = (loop.per_iteration_parallelizable_workload, loop.per_iteration_sequential_workload)
            symbols = {kind: Symbol(kind + str(node_id)) for kind in "npsmo"}
            names.update({symbol: symbol.name for symbol in symbols.values()})
            for old, new in zip(costs, (symbols["p"], symbols["s"])):
                experiment.substitutions[new] = experiment.substitutions[old]
            loop.iterations_symbol = symbols["n"]
            loop.per_iteration_parallelizable_workload = loop.parallelizable_workload = symbols["p"]
            loop.per_iteration_sequential_workload = loop.sequential_workload = symbols["s"]
            loop.cost_multiplier = CostModel(symbols["m"], Integer(1))
            loop.overhead = CostModel(Integer(0), symbols["o"])
        main, costs_by_symbol = get_function_definitions(experiment, evaluator.sequential, FunctionResultCache(graph))
        for node_id in graph.nodes:
            function = data_at(graph, node_id)
            if isinstance(function, FunctionRoot):
                names[cast(Symbol, function.parallelizable_costs)] = "p" + str(node_id)
                names[cast(Symbol, function.sequential_costs)] = "s" + str(node_id)
        # removes recursive calls, like the evaluation does
        resolved = resolve_symbols(costs_by_symbol, {main.parallelizable_costs, main.sequential_costs})
        definitions = {
            names[symbol]: _to_sum(costs_by_symbol[symbol], names, costs_by_symbol)
            for symbol in resolved
            if symbol in names
        }
    finally:
        for loop, values in zip(loops.values(), attributes):
            loop.__dict__.clear()
            loop.__dict__.update(values)
        experiment.substitutions.clear()
        experiment.substitutions.update(substitutions)
    return main.node_id, definitions


def _to_sum(costs: Expr, names: Dict[Symbol, str], values: Dict[Symbol, Expr]) -> Definition:
    costs = sympy.sympify(costs).xreplace({Expr(Integer(0)): Integer(0)})
    # e.g. properties of the system
    costs = costs.xreplace({s: values[s] for s in costs.free_symbols if s not in names and s in values})
    terms: Definition = []
    for term in sympy.Add.make_args(sympy.expand(costs)):
        coefficient, factors = term.as_coeff_mul()
        if coefficient == 0:
            continue
        product: List[Any] = [float(coefficient)]
        for factor in factors:
            base, exponent = factor.as_base_exp()
            if base in names and exponent.is_Integer and exponent > 0:
                product += [names[base]] * int(exponent)
            elif not factor.free_symbols:
                product[0] *= float(factor)
            else:
                raise _UnsupportedCosts(str(factor))
        terms.append(product)
    return terms
