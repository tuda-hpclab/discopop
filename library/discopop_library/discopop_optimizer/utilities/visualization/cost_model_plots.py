# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Terminal plots of the predicted execution times."""

import math
from typing import Dict, List, Tuple, cast

import plotille  # type: ignore
import sympy  # type: ignore
from sympy import Expr, Symbol
from termcolor import colored

from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.optimization.evaluate import evaluate_configuration
from discopop_library.discopop_optimizer.optimization.validation import check_configuration_validity
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    get_available_decisions_for_functions,
    get_out_mutex_edges,
    get_requirements,
)
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at

# names known to plotille and termcolor
_COLORS = ["red", "green", "cyan", "magenta", "yellow", "blue"]
_BAR_WIDTH = 40
_NUMBER_OF_SAMPLES = 70


class CostModelPlotter(object):
    """Prints plots of the predicted execution time of the program. All configurations are evaluated once only, with
    the iterations of all loops with parallelization options kept symbolic."""

    def __init__(self, experiment: Experiment, arguments: OptimizerArguments):
        self.experiment = experiment
        self.arguments = arguments
        self.sequential: List[int] = []  # the configuration without any parallelization
        self.options_by_loop: Dict[int, List[int]] = dict()  # sequential version of the loop -> parallel versions
        self.symbol_by_loop: Dict[int, Symbol] = dict()
        self.profiled_iterations: Dict[Symbol, float] = dict()
        self.substitutions = dict(experiment.substitutions)
        self.costs: Dict[Tuple[int, ...], Expr] = dict()

        graph = experiment.optimization_graph
        for decision_sets in get_available_decisions_for_functions(graph, arguments).values():
            for decision_set in decision_sets:
                original = self.get_sequential_version(decision_set)
                self.sequential.append(original)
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

    def get_costs(self, configuration: List[int]) -> Expr:
        key = tuple(sorted(configuration))
        if key not in self.costs:
            substitutions = dict(self.experiment.substitutions)
            try:
                # the evaluation modifies the substitutions
                self.experiment.substitutions.clear()
                self.experiment.substitutions.update(self.substitutions)
                costs = evaluate_configuration(self.experiment, configuration, self.arguments)[1]
                self.costs[key] = sympy.expand(costs.evalf())
            finally:
                self.experiment.substitutions.clear()
                self.experiment.substitutions.update(substitutions)
        return self.costs[key]

    def print_decision(self, decision_set: List[int], configurations: Dict[int, List[int]], selected: int) -> None:
        """Plots the options compared for a loop during the search next to the entirely sequential program.
        configurations holds the compared configuration for every valid option of the decision set."""
        original = self.get_sequential_version(decision_set)
        if original not in self.options_by_loop:
            return
        print("Decision for the loop at " + _get_position(self.experiment, original))
        for option in decision_set:
            if option not in configurations:
                print("  rejected as invalid: " + self.__get_label(option))
        if len(configurations) < 2:
            print("  selected without alternatives: " + self.__get_label(selected))
            return
        labeled_costs = [("sequential program", self.get_costs(self.sequential))]
        for option, configuration in configurations.items():
            label = self.__get_label(option) + (" (selected)" if option == selected else "")
            labeled_costs.append((label, self.get_costs(configuration)))
        self.__print_curves(original, labeled_costs)

    def print_summary(self, selection: List[int]) -> None:
        """Compares the parallelization options, each applied on its own, and shows how they scale with the iterations
        of the loop, if they are faster than the sequential version for any of the shown numbers. Only the loops of
        the selection are considered, or all loops with options if nothing is selected."""
        options_by_loop = {
            original: options
            for original, options in self.options_by_loop.items()
            if not selection or any(option in selection for option in options)
        }
        if not options_by_loop:
            print("No parallelization options to plot.")
            return

        sequential_costs = self.get_costs(self.sequential)
        labeled_costs_by_loop: Dict[int, List[Tuple[str, Expr]]] = dict()
        for original, options in options_by_loop.items():
            labeled_costs_by_loop[original] = []
            for option in options:
                configuration = _apply(self.experiment, self.sequential, [option])
                if check_configuration_validity(self.experiment, self.arguments, configuration):
                    labeled_costs_by_loop[original].append((self.__get_label(option), self.get_costs(configuration)))
                else:
                    print("Not plotted, as the optimizer regards it as invalid: " + self.__get_label(option))
        selection_costs: List[Tuple[str, Expr]] = []
        if len(selection) > 1:
            configuration = _apply(self.experiment, self.sequential, selection)
            selection_costs = [("entire selection", self.get_costs(configuration))]

        # compare the options for the profiled input
        labeled_costs = [("sequential", sequential_costs)]
        for option_costs in labeled_costs_by_loop.values():
            labeled_costs += option_costs
        labeled_costs += selection_costs
        print("Predicted execution time of the program for the profiled input")
        print(
            _draw_bars([(label, float(costs.subs(self.profiled_iterations)) / 1000) for label, costs in labeled_costs])
        )

        # show the scaling with the iterations of the individual loops
        not_faster: List[str] = []
        for original, option_costs in labeled_costs_by_loop.items():
            if not option_costs:
                continue
            labeled_costs = [("sequential", sequential_costs)] + option_costs + selection_costs
            if not self.__print_curves(original, labeled_costs, only_if_faster=True):
                not_faster.append(_get_position(self.experiment, original))
        if not_faster:
            print(
                "No scaling plots, as no option is faster than the sequential version for up to twice the profiled "
                + "iterations: "
                + ", ".join(dict.fromkeys(not_faster))
            )

    def __get_label(self, node_id: int) -> str:
        return _get_label(self.experiment, node_id) + " [" + str(node_id) + "]"

    def __print_curves(
        self, original: int, labeled_costs: List[Tuple[str, Expr]], only_if_faster: bool = False
    ) -> bool:
        """The first entry is the sequential version. Returns False if nothing is printed."""
        symbol = self.symbol_by_loop[original]
        others = {s: v for s, v in self.profiled_iterations.items() if s != symbol}
        curves = [(label, costs.subs(others)) for label, costs in labeled_costs]
        x_values = _get_x_values(self.profiled_iterations[symbol])
        samples = [_sample(costs, symbol, x_values) for _, costs in curves]
        if only_if_faster and not any(
            y < reference for y_values in samples[1:] for y, reference in zip(y_values, samples[0])
        ):
            return False
        print(
            "Predicted execution time of the program over the iterations of the loop at "
            + _get_position(self.experiment, original)
        )
        print(_describe_models(labeled_costs, curves, symbol))
        print(_draw_curves(curves, samples, x_values, self.profiled_iterations[symbol]))
        return True


def _apply(experiment: Experiment, sequential: List[int], options: List[int]) -> List[int]:
    """Replace the sequential versions by the given options and the versions they require."""
    chosen = list(options)
    for node_id in chosen:  # grows during the iteration
        chosen += [r for r in get_requirements(experiment.optimization_graph, node_id) if r not in chosen]
    result = []
    for decision_set_representative in sequential:
        alternatives = [
            node_id for node_id in chosen if _are_versions(experiment, node_id, decision_set_representative)
        ]
        result.append(alternatives[0] if alternatives else decision_set_representative)
    return result


def _are_versions(experiment: Experiment, node_id: int, other_id: int) -> bool:
    """Mutually exclusive nodes are versions of the same loop."""
    return node_id == other_id or other_id in get_out_mutex_edges(experiment.optimization_graph, node_id)


def _get_position(experiment: Experiment, node_id: int) -> str:
    file_id, line = cast(Loop, data_at(experiment.optimization_graph, node_id)).position.split(":")
    return experiment.file_mapping[int(file_id)].name + ":" + line


def _get_label(experiment: Experiment, node_id: int) -> str:
    loop = cast(Loop, data_at(experiment.optimization_graph, node_id))
    label = _get_position(experiment, node_id) + " "
    requirements = get_requirements(experiment.optimization_graph, node_id)
    if not loop.represents_sequential_version():
        label += str(loop.suggestion_type)
    elif requirements:
        label += "part of the collapsed loop " + str(requirements)
    else:
        label += "sequential"
    # the level is stored in the suggestion, if the explorer suggested the collapse
    collapse_level = max(loop.collapse_level, getattr(loop.suggestion, "collapse_level", 1))
    if collapse_level > 1:
        label += " collapse(" + str(collapse_level) + ")"
    if loop.device_id is not None and loop.device_id != experiment.get_system().get_host_device_id():
        label += " device " + str(loop.device_id)
    return label


def _draw_bars(values: List[Tuple[str, float]]) -> str:
    """One bar per label. The first value is the reference for the speedup. Bars of more than twice its length are cut
    off, as a single bad option would hide the differences between the others."""
    label_width = max(len(label) for label, _ in values)
    maximum = min(max(value for _, value in values), 2 * values[0][1])
    lines = []
    for label, value in values:
        length = max(1, round(_BAR_WIDTH * value / maximum)) if maximum > 0 else 0
        bar = "█" * length if length <= _BAR_WIDTH else "█" * (_BAR_WIDTH - 1) + "▶"
        speedup = values[0][1] / value if value > 0 else math.inf
        lines.append(f"  {label:<{label_width}}  {bar:<{_BAR_WIDTH}} {value:>14,.2f} ms {speedup:>7.3g}x")
    return "\n".join(lines)


def _get_x_values(profiled: float) -> List[float]:
    x_max = max(10.0, 2 * profiled)
    return [1 + (x_max - 1) * i / (_NUMBER_OF_SAMPLES - 1) for i in range(_NUMBER_OF_SAMPLES)]


def _sample(costs: Expr, symbol: Symbol, x_values: List[float]) -> List[float]:
    """The costs in milliseconds"""
    function = sympy.lambdify(symbol, costs, "math")
    return [float(function(x)) / 1000 for x in x_values]


def _describe_models(models: List[Tuple[str, Expr]], curves: List[Tuple[str, Expr]], symbol: Symbol) -> str:
    """The complete models, and the ones which are plotted, i.e. depend on the iterations of a single loop only."""
    lines = ["  Models in us, n_<line>: iterations of the loop at this line"]
    for index, ((label, model), (_, reduced_model)) in enumerate(zip(models, curves)):
        lines.append("  " + _get_colored_name(index, label))
        lines.append("      " + str(sympy.N(model, 6)))
        if model.free_symbols - {symbol}:
            lines.append("      other loops as profiled: " + str(sympy.N(reduced_model, 6)))
    return "\n".join(lines) + "\n"


def _get_colored_name(index: int, label: str) -> str:
    return colored(_get_letter(index) + " " + label, _COLORS[index % len(_COLORS)])


def _get_letter(index: int) -> str:
    """Identifies a curve if colors are not available"""
    return chr(ord("A") + index % 26)


def _draw_curves(
    curves: List[Tuple[str, Expr]],
    samples: List[List[float]],
    x_values: List[float],
    profiled: float,
) -> str:
    """The first curve is the sequential version."""
    figure = plotille.Figure()
    figure.width, figure.height = 70, 15
    figure.x_label, figure.y_label = "iterations", "ms"
    figure.register_label_formatter(float, _format_tick)
    legend = [f"  profiled: {profiled:g} iterations"]
    for index, ((label, _), y_values) in enumerate(zip(curves, samples)):
        color = _COLORS[index % len(_COLORS)]
        figure.plot(x_values, y_values, lc=color)
        figure.text([x_values[-2]], [y_values[-2]], [_get_letter(index)], lc=color)  # text at the edge would be cut off
        legend.append("  " + _get_colored_name(index, label))
        if index > 0:
            if y_values != samples[0]:
                legend.append("      " + _describe_break_even(x_values, samples[0], y_values))
            if y_values in samples[:index]:
                legend.append("      same as " + _get_letter(samples.index(y_values)))
    # fit the axis to the values, otherwise the differences between options of small loops are invisible
    minimum, maximum = min(map(min, samples)), max(map(max, samples))
    margin = 0.05 * (maximum - minimum) or 1.0
    figure.set_x_limits(0, x_values[-1])
    figure.set_y_limits(max(0.0, minimum - margin), maximum + margin)
    return "\n".join([figure.show(), ""] + legend)


def _format_tick(value: float, chars: int, delta: float, left: bool = False) -> str:
    text = f"{value:.6g}"
    return text.ljust(chars) if left else text.rjust(chars)


def _describe_break_even(x_values: List[float], reference: List[float], y_values: List[float]) -> str:
    gains = [r - y for r, y in zip(reference, y_values)]
    if all(gain > 0 for gain in gains):
        return "faster than sequential in the entire range"
    if all(gain <= 0 for gain in gains):
        return "not faster than sequential in the entire range"
    index = next(i for i in range(len(gains) - 1) if (gains[i] > 0) != (gains[i + 1] > 0))
    share = gains[index] / (gains[index] - gains[index + 1])
    crossing = x_values[index] + (x_values[index + 1] - x_values[index]) * share
    return (
        "faster" if gains[index + 1] > 0 else "slower"
    ) + f" than sequential from about {math.ceil(crossing)} iterations"
