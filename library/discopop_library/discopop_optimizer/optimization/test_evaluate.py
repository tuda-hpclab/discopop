# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
import warnings

import pytest
from sympy import Integer, symbols  # type: ignore

from discopop_library.discopop_optimizer.optimization.evaluate import _remove_recursive_calls

MAIN, F, G, H = symbols("main f g h")


def test_recursive_calls_are_free() -> None:
    """main calls f and h. f calls itself and g, which calls f again."""
    substitutions = {MAIN: F + H, F: 2 * F + G + 1, G: F + H, H: Integer(5)}

    with pytest.warns(UserWarning, match="recursive"):
        _remove_recursive_calls(substitutions, {MAIN})

    assert substitutions[MAIN] == F + H
    result = MAIN
    for _ in substitutions:
        result = result.xreplace(substitutions)
    assert result == 11


def test_repeated_calls_are_no_recursion() -> None:
    substitutions = {MAIN: F + G + H, F: G + 2 * H, G: 3 * H, H: Integer(5)}
    expected = dict(substitutions)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _remove_recursive_calls(substitutions, {MAIN})

    assert substitutions == expected
