# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The execution time of a configuration, with fixed and with symbolic iterations of the loops."""

import signal
import warnings
from typing import Any, Callable, Dict, List, Tuple

import pytest
from sympy import Float, Integer, Symbol, symbols  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.Dependency import Dependency
from discopop_explorer.enums.EdgeType import EdgeType
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.Variables.ExperimentUtils import (
    initialize_free_symbol_ranges_and_distributions,
)
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop
from discopop_library.discopop_optimizer.classes.nodes.Workload import Workload
from discopop_library.discopop_optimizer.classes.system.system_utils import DEFAULT_START_UP_DELAYS
from discopop_library.discopop_optimizer.optimization import symbolic_evaluation
from discopop_library.discopop_optimizer.optimization.evaluate import resolve_symbols, evaluate_configuration
from discopop_library.discopop_optimizer.optimization.symbolic_evaluation import SymbolicEvaluator
from discopop_library.discopop_optimizer.utilities.MOGUtilities import add_child_edge
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at

AddOption = Callable[..., int]
SPEEDUP, DELAY = 9.5, DEFAULT_START_UP_DELAYS["doall"]  # of the default CPU


def _initialize(experiment: Experiment) -> None:
    initialize_free_symbol_ranges_and_distributions(experiment, experiment.arguments, experiment.get_system())


def _evaluate(experiment: Experiment, decisions: List[int]) -> float:
    used, costs, _ = evaluate_configuration(experiment, decisions, experiment.arguments)
    assert used == tuple(decisions)
    return float(costs)


def _time(experiment: Experiment, instructions: float) -> float:
    """The time for the given number of instructions in us."""
    device = experiment.get_system().get_device(0)
    return instructions * float(device.get_estimated_execution_time_in_micro_seconds(Integer(1), True))


def _call(experiment: Experiment, source: int, target: int) -> None:
    edge = Dependency(EdgeType.CALLSNODE)
    experiment.detection_result.pet.g.add_edge(NodeID("1:" + str(source)), NodeID("1:" + str(target)), data=edge)


def test_the_costs_of_a_program(program: Experiment, add_option: AddOption) -> None:
    first, second = add_option(program, "1:2"), add_option(program, "1:3")
    _initialize(program)

    rest = 10 + 30 + 40  # the workloads outside the loops, including the one of the called function
    sequential = _time(program, rest + 8 * 20 + 4 * 7)
    assert _evaluate(program, [2, 3]) == pytest.approx(sequential)
    assert _evaluate(program, [first, 3]) == pytest.approx(
        _time(program, rest + 8 * 20 / 8 + 4 * 7) + DELAY, rel=1e-9  # 8 iterations: not faster than 8 threads
    )
    assert _evaluate(program, [first, second]) == pytest.approx(
        _time(program, rest + 8 * 20 / 8 + 4 * 7 / 4) + 2 * DELAY, rel=1e-9
    )
    # evaluating a configuration does not influence the next one
    assert _evaluate(program, [2, 3]) == pytest.approx(sequential)


def test_the_costs_of_nested_calls(program: Experiment) -> None:
    """helper is called by the loop 3 (4 iterations) as well, and calls another function."""
    graph = program.optimization_graph
    graph.add_node(20, data=FunctionRoot(20, program, NodeID("1:20"), "nested"))
    graph.add_node(21, data=Workload(21, program, NodeID("1:21"), Integer(0), Integer(1000)))
    program.detection_result.pet.g.add_node(NodeID("1:21"))
    add_child_edge(graph, 20, 21)
    _call(program, 11, 20)
    _call(program, 6, 10)
    _initialize(program)

    assert _evaluate(program, []) == pytest.approx(
        _time(program, 10 + 8 * 20 + 4 * 7 + 30 + (4 + 1) * (40 + 1000)), rel=1e-9
    )


def test_the_sequential_part_of_a_loop_is_executed_once_per_iteration(
    program: Experiment, add_option: AddOption
) -> None:
    graph = program.optimization_graph
    graph.nodes[5]["data"] = Workload(5, program, NodeID("1:5"), Integer(1000), Integer(20))  # in loop 2
    option = add_option(program, "1:2")
    _initialize(program)

    rest = 10 + 4 * 7 + 30 + 40
    assert _evaluate(program, [2]) == pytest.approx(_time(program, rest + 8 * (1000 + 20)), rel=1e-9)
    assert _evaluate(program, [option]) == pytest.approx(_time(program, rest + 8 * (1000 + 20 / 8)) + DELAY, rel=1e-9)


def test_a_program_needs_a_main_function(program: Experiment) -> None:
    main = data_at(program.optimization_graph, 0)
    assert isinstance(main, FunctionRoot)
    main.name = "other"

    with pytest.raises(ValueError, match="No main function"):
        _evaluate(program, [])


def test_a_recursive_function_can_be_evaluated(program: Experiment) -> None:
    _call(program, 11, 10)
    _initialize(program)

    def stop(*_: Any) -> None:
        raise TimeoutError("still replacing symbols")

    previous = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, 1)
    try:
        _evaluate(program, [])
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


# --- symbolic iterations ---


@pytest.fixture
def options(program: Experiment, add_option: AddOption) -> Tuple[int, int]:
    result = add_option(program, "1:2"), add_option(program, "1:3")
    _initialize(program)
    return result


def test_the_options_are_grouped_by_loop(program: Experiment, options: Tuple[int, int]) -> None:
    evaluator = SymbolicEvaluator(program, program.arguments)

    assert sorted(evaluator.sequential) == [2, 3]
    assert evaluator.options_by_loop == {2: [options[0]], 3: [options[1]]}
    assert {str(symbol): value for symbol, value in evaluator.profiled_iterations.items()} == {"n_2": 8, "n_3": 4}


def test_symbolic_and_profiled_iterations_lead_to_the_same_costs(program: Experiment, options: Tuple[int, int]) -> None:
    evaluator = SymbolicEvaluator(program, program.arguments)

    for configuration in ([2, 3], [options[0], 3], [2, options[1]], list(options)):
        assert evaluator.get_profiled_costs(configuration) == pytest.approx(_evaluate(program, configuration))


def test_the_costs_depend_on_the_iterations(program: Experiment, options: Tuple[int, int]) -> None:
    evaluator = SymbolicEvaluator(program, program.arguments)

    costs = evaluator.evaluate([options[0], 3])[0]

    n_2, n_3 = (evaluator.symbol_by_loop[loop] for loop in (2, 3))
    assert costs.free_symbols == {n_2, n_3}
    few, many, more = [float(costs.xreplace({n_2: Integer(count), n_3: Integer(4)})) for count in (3, 100, 200)]
    assert more - many == pytest.approx(100 * _time(program, 20) / SPEEDUP)
    # all of them at once
    assert many - few == pytest.approx(100 * _time(program, 20) / SPEEDUP - _time(program, 20))
    assert float(costs.xreplace({n_2: Integer(100), n_3: Integer(5)})) - many == pytest.approx(_time(program, 7))


def test_a_configuration_is_evaluated_once(
    program: Experiment, options: Tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: List[List[int]] = []

    def evaluate(experiment: Experiment, decisions: List[int], arguments: Any, cache: Any) -> Any:
        calls.append(decisions)
        return evaluate_configuration(experiment, decisions, arguments, cache)

    monkeypatch.setattr(symbolic_evaluation, "evaluate_configuration", evaluate)
    evaluator = SymbolicEvaluator(program, program.arguments)

    assert evaluator.evaluate([2, 3]) is evaluator.evaluate([3, 2])
    evaluator.get_profiled_costs([2, 3])
    assert calls == [[2, 3]]
    evaluator.evaluate([options[0], 3])
    assert len(calls) == 2


@pytest.mark.parametrize("fails", [False, True])
def test_the_values_of_the_symbols_are_restored(
    program: Experiment, options: Tuple[int, int], monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    evaluator = SymbolicEvaluator(program, program.arguments)
    before: Dict[Any, Any] = dict(program.substitutions)
    shared = program.substitutions
    if fails:

        def fail(experiment: Experiment, *_: Any) -> Any:
            experiment.substitutions.clear()
            raise ValueError("no path")

        monkeypatch.setattr(symbolic_evaluation, "evaluate_configuration", fail)
        with pytest.raises(ValueError, match="no path"):
            evaluator.evaluate([2, 3])
        assert evaluator.results == {}
    else:
        evaluator.evaluate([2, 3])

    assert program.substitutions is shared and program.substitutions == before


def test_loops_at_the_same_line_of_two_files_have_different_symbols(program: Experiment, add_option: AddOption) -> None:
    loop = data_at(program.optimization_graph, 3)
    assert isinstance(loop, Loop)
    loop.position = "2:2"
    add_option(program, "1:2")
    add_option(program, "1:3")
    _initialize(program)

    evaluator = SymbolicEvaluator(program, program.arguments)

    assert len(set(evaluator.symbol_by_loop.values())) == 2
    assert sorted(evaluator.profiled_iterations.values()) == [4, 8]


def test_a_collapsed_loop_keeps_the_ratio_of_its_iterations(program: Experiment, options: Tuple[int, int]) -> None:
    """A collapsed loop has the iterations of the nest: 6 times as many as the outer loop."""
    collapsed = data_at(program.optimization_graph, options[0])
    assert isinstance(collapsed, Loop)
    collapsed.iterations_symbol = Symbol("collapsed_iterations")
    program.substitutions[collapsed.iterations_symbol] = Float(48)

    evaluator = SymbolicEvaluator(program, program.arguments)

    iterations = evaluator.substitutions[collapsed.iterations_symbol]
    assert float(iterations / evaluator.symbol_by_loop[2]) == 6


MAIN, F, G, H = symbols("main f g h")


def test_recursive_calls_are_free() -> None:
    """main calls f and h. f calls itself and g, which calls f again."""
    substitutions = {MAIN: F + H, F: 2 * F + G + 1, G: F + H, H: Integer(5)}

    with pytest.warns(UserWarning, match="recursive"):
        assert resolve_symbols(substitutions, {MAIN})[MAIN] == 11


def test_repeated_calls_are_no_recursion() -> None:
    iterations = Symbol("n")  # is not substituted
    substitutions = {MAIN: F + G * iterations + H, F: G + 2 * H, G: 3 * H, H: Integer(5)}

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert resolve_symbols(substitutions, {MAIN})[MAIN] == 30 + 15 * iterations
