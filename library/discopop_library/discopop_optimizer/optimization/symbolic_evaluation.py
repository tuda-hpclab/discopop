# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Evaluates every configuration once and shares the results between the search and the plots."""

from typing import Dict, List, Tuple, cast

import sympy  # type: ignore
from sympy import Expr, Symbol

from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.context.ContextObject import ContextObject
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.optimization.evaluate import FunctionResultCache, evaluate_configuration
from discopop_library.discopop_optimizer.utilities.MOGUtilities import get_available_decisions_for_functions
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at


class SymbolicEvaluator(object):
    """Evaluates configurations with the iterations of all loops with parallelization options kept symbolic."""

    def __init__(self, experiment: Experiment, arguments: OptimizerArguments):
        self.experiment = experiment
        self.arguments = arguments
        self.sequential: List[int] = []  # the configuration without any parallelization
        self.decision_sets: Dict[int, List[int]] = dict()  # sequential version of the loop -> all versions
        self.options_by_loop: Dict[int, List[int]] = dict()  # sequential version of the loop -> parallel versions
        self.symbol_by_loop: Dict[int, Symbol] = dict()
        self.profiled_iterations: Dict[Symbol, float] = dict()
        self.substitutions = dict(experiment.substitutions)
        self.results: Dict[Tuple[int, ...], Tuple[Expr, ContextObject]] = dict()

        graph = experiment.optimization_graph
        self.function_results = FunctionResultCache(graph)
        for decision_sets in get_available_decisions_for_functions(graph, arguments).values():
            for decision_set in decision_sets:
                original = self.get_sequential_version(decision_set)
                self.sequential.append(original)
                self.decision_sets[original] = decision_set
                options = [d for d in decision_set if not data_at(graph, d).represents_sequential_version()]
                if options:
                    self.options_by_loop[original] = sorted(options)
                    self.__keep_iterations_symbolic(original, options)

    def get_sequential_version(self, decision_set: List[int]) -> int:
        graph = self.experiment.optimization_graph
        return min(d for d in decision_set if data_at(graph, d).represents_sequential_version())

    def __keep_iterations_symbolic(self, original: int, options: List[int]) -> None:
        graph = self.experiment.optimization_graph
        loop = cast(Loop, data_at(graph, original))
        value = self.substitutions[loop.iterations_symbol]
        if value.free_symbols:
            # copies of a loop share the symbol, which is replaced already
            symbol = next(iter(value.free_symbols))
        else:
            name = "n_" + loop.position.split(":")[1]
            if name in [s.name for s in self.profiled_iterations]:
                # the same line of another file
                name += "_" + str(original)
            symbol = Symbol(name, positive=True)
            self.profiled_iterations[symbol] = float(value)
            self.substitutions[loop.iterations_symbol] = symbol
        self.symbol_by_loop[original] = symbol
        for option in options:
            # a collapsed loop has the iterations of the entire nest
            option_symbol = cast(Loop, data_at(graph, option)).iterations_symbol
            value = self.substitutions[option_symbol]
            if not value.free_symbols:
                self.substitutions[option_symbol] = symbol * (value / self.profiled_iterations[symbol])

    def evaluate(self, configuration: List[int]) -> Tuple[Expr, ContextObject]:
        """The execution time of the program over the iterations of the loops, and the context of the configuration."""
        key = tuple(sorted(configuration))
        if key not in self.results:
            substitutions = dict(self.experiment.substitutions)
            try:
                # the evaluation modifies the substitutions
                self.experiment.substitutions.clear()
                self.experiment.substitutions.update(self.substitutions)
                _, costs, context = evaluate_configuration(
                    self.experiment, configuration, self.arguments, self.function_results
                )
                self.results[key] = (sympy.expand(costs.evalf()), context)
            finally:
                self.experiment.substitutions.clear()
                self.experiment.substitutions.update(substitutions)
        return self.results[key]

    def get_profiled_costs(self, configuration: List[int]) -> float:
        """The execution time of the program for the profiled input."""
        return float(self.evaluate(configuration)[0].xreplace(self.profiled_iterations))
