# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Terminal plots of the predicted execution times."""

from typing import Any, List

import pytest
from sympy import Integer, Symbol  # type: ignore

from discopop_library.discopop_optimizer.utilities.visualization import cost_model_plots as plots

N = Symbol("n_1:275", positive=True)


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

    text = plots._draw_curves(curves, samples, x_values, N, 20)

    plot, legend = text.split("profiled: 20 iterations")
    assert any("\u2801" <= character <= "\u28ff" for character in plot)
    assert all(letter in plot for letter in "ACD")  # D covers B
    assert all(label in legend for label in ("A sequential", "B do_all", "C reduction", "D copy", "same as B"))


def test_a_bad_option_does_not_hide_the_differences_between_the_others() -> None:
    sequential, parallel, bad = plots._draw_bars([("sequential", 100), ("parallel", 25), ("bad", 1e6)]).splitlines()

    assert (sequential.count("█"), parallel.count("█")) == (20, 5)
    assert "4x" in parallel
    assert "▶" in bad and "1,000,000.00 ms" in bad
