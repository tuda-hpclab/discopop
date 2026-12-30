# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Terminal plots of the predicted execution times."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, cast

import pytest
from sympy import Integer, Symbol  # type: ignore

from discopop_library.discopop_optimizer.optimization import symbolic_evaluation
from discopop_library.discopop_optimizer.utilities.visualization import cost_model_plots as plots

N = Symbol("n_275", positive=True)


@pytest.mark.parametrize(
    "overhead, factor, expected",
    [
        (1000, 0.1, "faster than sequential from about 12 iterations"),
        (0, 0.1, "faster than sequential in the entire range"),
        (0, 2, "not faster than sequential in the entire range"),
        (-1000, 2, "slower than sequential from about 10 iterations"),
    ],
)
def test_the_break_even_point_is_described(overhead: int, factor: float, expected: str) -> None:
    x_values = plots._get_x_values(20)
    sequential, parallel = (plots._sample(costs, N, x_values) for costs in (100 * N, overhead + factor * 100 * N))

    assert plots._describe_break_even(x_values, sequential, parallel) == expected


@pytest.mark.parametrize("option_costs", [1000 + 10 * N, Integer(1500)])
def test_the_baseline_and_all_options_are_drawn_in_braille(option_costs: Any) -> None:
    x_values = plots._get_x_values(20)
    curves = [("sequential", 100 * N), ("do_all", option_costs), ("reduction", 200 + 20 * N), ("copy", option_costs)]
    samples: List[List[float]] = [plots._sample(costs, N, x_values) for _, costs in curves]

    text = plots._draw_curves(curves, samples, x_values, 20)

    plot, legend = text.split("profiled: 20 iterations")
    assert any("\u2801" <= character <= "\u28ff" for character in plot)
    assert all(letter in plot for letter in "ACD")  # D covers B
    assert all(label in legend for label in ("A sequential", "B do_all", "C reduction", "D copy", "same as B"))


def test_a_bad_option_does_not_hide_the_differences_between_the_others() -> None:
    sequential, parallel, bad = plots._draw_bars([("sequential", 100), ("parallel", 25), ("bad", 1e6)]).splitlines()

    assert (sequential.count("█"), parallel.count("█")) == (20, 5)
    assert "4x" in parallel
    assert "▶" in bad and "1,000,000.00 ms" in bad


def test_a_decision_shows_the_baseline_and_all_compared_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The loop 1 has the parallel versions 2, 3 (identical costs) and 4 (invalid)."""
    iterations = Symbol("iterations")
    nodes = {
        node_id: SimpleNamespace(
            position="1:275",
            iterations_symbol=iterations,
            suggestion_type=suggestion_type,
            suggestion=SimpleNamespace(collapse_level=2 if node_id == 3 else 1),
            collapse_level=1,
            device_id=0,
            represents_sequential_version=lambda is_sequential=(suggestion_type is None): is_sequential,
        )
        for node_id, suggestion_type in ((1, None), (2, "do_all"), (3, "reduction"), (4, "do_all"))
    }
    experiment: Any = SimpleNamespace(
        optimization_graph=nodes,
        substitutions={iterations: Integer(20)},
        file_mapping={1: Path("md.cpp")},
        get_system=lambda: SimpleNamespace(get_host_device_id=lambda: 0),
    )
    evaluated = []

    def evaluate(_experiment: Any, configuration: List[int], _arguments: Any, _cache: Any) -> Any:
        evaluated.append(configuration)
        factor = 100 if configuration == [1] else 10
        return configuration, factor * _experiment.substitutions[iterations], None

    monkeypatch.setattr(plots, "get_requirements", lambda *_: [])
    monkeypatch.setattr(plots, "data_at", lambda graph, node_id: graph[node_id])
    monkeypatch.setattr(symbolic_evaluation, "data_at", lambda graph, node_id: graph[node_id])
    monkeypatch.setattr(
        symbolic_evaluation, "get_available_decisions_for_functions", lambda *_: {"main": [[2, 1, 3, 4]]}
    )
    monkeypatch.setattr(symbolic_evaluation, "FunctionResultCache", lambda _: None)
    monkeypatch.setattr(symbolic_evaluation, "evaluate_configuration", evaluate)
    evaluator = symbolic_evaluation.SymbolicEvaluator(experiment, cast(Any, None))
    plotter = plots.CostModelPlotter(evaluator)

    plotter.print_decision([2, 1, 3, 4], {2: [2], 1: [1], 3: [3]}, selected=2)

    output = capsys.readouterr().out
    assert "rejected as invalid: md.cpp:275 do_all [4]" in output
    models, _ = output.split("   (ms)")
    assert models.count("100.0*n_275") == 2  # above the plot
    for line in (
        "A sequential program\n      100.0*n_275\n",
        "B md.cpp:275 do_all [2] (selected)\n      10.0*n_275\n",
        "C md.cpp:275 sequential [1]\n      100.0*n_275\n",
        "D md.cpp:275 reduction collapse(2) [3]\n      10.0*n_275\n",
        "same as A",
        "same as B",
    ):
        assert line in output
    assert evaluator.get_profiled_costs([2]) == 200
    assert evaluated == [[1], [2], [3]]  # every configuration is evaluated once only
    assert experiment.substitutions == {iterations: Integer(20)}


def test_the_best_solution_is_tracked_next_to_the_sequential_program(capsys: pytest.CaptureFixture[str]) -> None:
    history = plots.SolutionHistory(100, "ms")
    for value, change in ((100, "a.cpp:1"), (50, "a.cpp:2"), (50, "a.cpp:3"), (25, "a.cpp:4")):
        history.add_step(value, change)
    lines = capsys.readouterr().out.splitlines()
    # the steps which improved the solution
    assert [line.split()[:3] for line in lines] == [
        ["sequential", "program", "█" * 40],
        ["step", "2:", "a.cpp:2"],
        ["step", "4:", "a.cpp:4"],
    ]
    assert [line.count("█") for line in lines] == [40, 20, 10] and lines[2].endswith("4x")

    history.print_plot()
    output = capsys.readouterr().out
    assert "sequential program: 100.00 ms" in output and "best solution: 25.00 ms (4x)" in output


@pytest.mark.parametrize("value, delta, expected", [(5959.4, 700, "5959"), (2.0, 6, "2"), (3.25, 6, "3.25")])
def test_the_axes_show_whole_numbers_where_possible(value: float, delta: float, expected: str) -> None:
    assert plots._format_tick(value, 9, delta).strip() == expected


def test_nothing_is_plotted_without_an_improvement(capsys: pytest.CaptureFixture[str]) -> None:
    history = plots.SolutionHistory(100, "ms")
    history.add_step(100, "a.cpp:1")
    history.print_plot()
    assert capsys.readouterr().out == "No loop improves on the sequential program.\n"


def test_the_plotted_model_is_shown_next_to_the_complete_one() -> None:
    other = Symbol("n_280", positive=True)

    text = plots._describe_models([("sequential", N * other + 5)], [("sequential", 3 * N + 5)], N)

    assert "      n_275*n_280 + 5.0\n      other loops as profiled: 3.0*n_275 + 5.0\n" in text
