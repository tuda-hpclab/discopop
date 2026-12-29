# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Terminal plots of the predicted execution times, logged with the level INFO."""

import logging
import math
from typing import Dict, List, Optional, Tuple, cast

import plotille  # type: ignore
import sympy  # type: ignore
from sympy import Expr, Symbol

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

logger = logging.getLogger("Optimizer").getChild("CostModelPlots")

# the lines differ in character and color, as logs may be written to files
_STYLES = [("s", "red"), ("o", "green"), ("x", "cyan"), ("+", "magenta"), ("*", "yellow"), ("#", "blue")]
_BAR_WIDTH = 40
_NUMBER_OF_SAMPLES = 70


def log_cost_model_plots(experiment: Experiment, arguments: OptimizerArguments, selection: List[int]) -> None:
    """Compares the predicted execution times of the parallelization options, each applied on its own, and shows how
    they scale with the iterations of the loop, if they are faster than the sequential version for any of the shown
    numbers. Only the loops of the selection are considered, or all loops with options if nothing is selected."""
    if not logger.isEnabledFor(logging.INFO):
        return
    substitutions = dict(experiment.substitutions)
    try:
        _log_plots(experiment, arguments, selection)
    finally:
        # the evaluation of a configuration modifies the substitutions
        experiment.substitutions.clear()
        experiment.substitutions.update(substitutions)


def _log_plots(experiment: Experiment, arguments: OptimizerArguments, selection: List[int]) -> None:
    graph = experiment.optimization_graph
    sequential: List[int] = []
    options_by_loop: Dict[int, List[int]] = dict()  # sequential version of the loop -> parallel versions
    for decision_sets in get_available_decisions_for_functions(graph, arguments).values():
        for decision_set in decision_sets:
            original = min(d for d in decision_set if data_at(graph, d).represents_sequential_version())
            sequential.append(original)
            options = [d for d in decision_set if not data_at(graph, d).represents_sequential_version()]
            if options and (not selection or any(d in selection for d in options)):
                options_by_loop[original] = sorted(options)
    if not options_by_loop:
        logger.info("No parallelization options to plot.")
        return

    # keep the iterations of the considered loops symbolic. The versions of a loop share the symbol
    profiled_iterations: Dict[Symbol, float] = dict()
    symbol_by_loop: Dict[int, Symbol] = dict()
    for original, options in options_by_loop.items():
        loop = cast(Loop, data_at(graph, original))
        original_symbol = loop.iterations_symbol
        if original_symbol in symbol_by_loop.values():
            symbol_by_loop[original] = original_symbol
            continue
        value = experiment.substitutions[original_symbol]
        if value.free_symbols:
            # set by another version of the same loop already
            symbol_by_loop[original] = next(iter(value.free_symbols))
        else:
            symbol = Symbol("n_" + loop.position, positive=True)
            symbol_by_loop[original] = symbol
            profiled_iterations[symbol] = float(value)
            experiment.substitutions[original_symbol] = symbol
        symbol = symbol_by_loop[original]
        for option in options:
            # a collapsed loop has the iterations of the entire nest
            option_symbol = cast(Loop, data_at(graph, option)).iterations_symbol
            value = experiment.substitutions[option_symbol]
            if not value.free_symbols:
                experiment.substitutions[option_symbol] = symbol * (value / profiled_iterations[symbol])
    symbolic = dict(experiment.substitutions)

    def get_costs(configuration: List[int]) -> Expr:
        experiment.substitutions.clear()
        experiment.substitutions.update(symbolic)
        return sympy.expand(evaluate_configuration(experiment, configuration, arguments)[1].evalf())

    sequential_costs = get_costs(sequential)
    option_costs: Dict[int, Expr] = dict()
    for options in options_by_loop.values():
        for option in options:
            configuration = _apply(experiment, sequential, [option])
            if check_configuration_validity(experiment, arguments, configuration):
                option_costs[option] = get_costs(configuration)
            else:
                logger.info(
                    "Not plotted, as the optimizer regards it as invalid: "
                    + _get_label(experiment, option)
                    + " ["
                    + str(option)
                    + "]"
                )
    selection_costs: Optional[Expr] = None
    if len(selection) > 1:
        selection_costs = get_costs(_apply(experiment, sequential, selection))

    # compare the options for the profiled input
    labeled_costs = [("sequential", sequential_costs)]
    for options in options_by_loop.values():
        labeled_costs += _get_labeled_costs(experiment, options, option_costs)
    if selection_costs is not None:
        labeled_costs.append(("entire selection", selection_costs))
    logger.info(
        "Predicted execution time of the program for the profiled input\n"
        + _draw_bars([(label, float(costs.subs(profiled_iterations)) / 1000) for label, costs in labeled_costs])
    )

    # show the scaling with the iterations of the individual loops
    not_faster: List[str] = []
    for original, options in options_by_loop.items():
        symbol = symbol_by_loop[original]
        labeled_costs = [("sequential", sequential_costs)] + _get_labeled_costs(experiment, options, option_costs)
        if len(labeled_costs) == 1:
            continue
        if selection_costs is not None:
            labeled_costs.append(("entire selection", selection_costs))
        others = {s: v for s, v in profiled_iterations.items() if s != symbol}
        curves = [(label, costs.subs(others)) for label, costs in labeled_costs]
        x_values = _get_x_values(profiled_iterations[symbol])
        samples = [_sample(costs, symbol, x_values) for _, costs in curves]
        if not any(y < reference for y_values in samples[1:] for y, reference in zip(y_values, samples[0])):
            not_faster.append(_get_position(experiment, original))
            continue
        logger.info(
            "Predicted execution time of the program over the iterations of the loop at "
            + _get_position(experiment, original)
            + "\n"
            + _draw_curves(curves, samples, x_values, symbol, profiled_iterations[symbol], not arguments.write_log)
        )
    if not_faster:
        logger.info(
            "No scaling plots, as no option is faster than the sequential version for up to twice the profiled "
            + "iterations: "
            + ", ".join(dict.fromkeys(not_faster))
        )


def _get_labeled_costs(
    experiment: Experiment, options: List[int], option_costs: Dict[int, Expr]
) -> List[Tuple[str, Expr]]:
    """Versions of a loop which only differ in their node id share an entry."""
    merged: Dict[Tuple[str, Expr], List[int]] = dict()
    for option in options:
        if option in option_costs:
            merged.setdefault((_get_label(experiment, option), option_costs[option]), []).append(option)
    return [(label + " " + str(node_ids), costs) for (label, costs), node_ids in merged.items()]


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
    label = _get_position(experiment, node_id) + " " + str(loop.suggestion_type)
    if loop.collapse_level > 1:
        label += " collapse(" + str(loop.collapse_level) + ")"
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


def _draw_curves(
    curves: List[Tuple[str, Expr]],
    samples: List[List[float]],
    x_values: List[float],
    symbol: Symbol,
    profiled: float,
    use_colors: bool,
) -> str:
    """The first curve is the sequential version."""
    figure = plotille.Figure()
    figure.width, figure.height = 70, 15
    figure.x_label, figure.y_label = "iterations", "ms"
    figure.register_label_formatter(float, _format_tick)
    legend = [f"  profiled: {profiled:g} iterations"]
    for index, ((label, costs), y_values) in enumerate(zip(curves, samples)):
        marker, color = _STYLES[index % len(_STYLES)]
        figure.plot(x_values, y_values, lc=color if use_colors else None, marker=marker)
        legend.append(f"  {marker} {label}: {str(sympy.N(costs, 6)).replace(str(symbol), 'n')} us")
        if index > 0:
            legend.append("      " + _describe_break_even(x_values, samples[0], y_values))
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
