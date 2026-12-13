# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import math
from typing import Any, Dict, Iterable, List, Optional, cast

from discopop_library.Amdahl.model import (
    SuggestionRegion,
    amdahl_ceiling,
    amdahl_limit,
    ceilings,
    finite_or_none,
    kept_region_records,
    parallel_fraction,
    set_ceiling,
    set_limit,
    without_iteration_cap,
)


def _r(
    i: int,
    f: int,
    s: int,
    e: int,
    share: Optional[float],
    function: Optional[str] = None,
    callees: Iterable[str] = (),
    iterations: Optional[int] = None,
) -> SuggestionRegion:
    return SuggestionRegion(i, f, s, e, share, function, frozenset(callees), iterations)


def test_ceiling_and_limit() -> None:
    assert amdahl_ceiling(0.5, 2) == 1 / (0.5 + 0.25)
    assert amdahl_ceiling(0.0, 16) == 1.0
    assert amdahl_ceiling(None, 4) is None
    assert amdahl_ceiling(0.9, 0) is None
    assert amdahl_limit(0.75) == 4.0
    assert amdahl_limit(1.0) == math.inf
    assert amdahl_limit(None) is None


def test_ceiling_never_exceeds_thread_count_or_limit() -> None:
    for p in (0.1, 0.5, 0.99):
        assert cast(float, amdahl_ceiling(p, 8)) <= 8
        assert cast(float, amdahl_ceiling(p, 8)) < cast(float, amdahl_limit(p))


def test_nested_suggestions_counted_once() -> None:
    regions = {1: _r(1, 1, 10, 50, 0.6), 2: _r(2, 1, 20, 30, 0.5), 3: _r(3, 1, 60, 70, 0.1)}
    assert math.isclose(cast(float, parallel_fraction([1, 2, 3], regions)), 0.7)
    assert math.isclose(cast(float, parallel_fraction([2, 3], regions)), 0.6)


def test_same_lines_in_other_file_not_nested() -> None:
    regions = {1: _r(1, 1, 10, 50, 0.3), 2: _r(2, 2, 20, 30, 0.2)}
    assert math.isclose(cast(float, parallel_fraction([1, 2], regions)), 0.5)


def test_identical_ranges_counted_once() -> None:
    regions = {1: _r(1, 1, 10, 50, 0.3), 2: _r(2, 1, 10, 50, 0.3)}
    assert math.isclose(cast(float, parallel_fraction([1, 2], regions)), 0.3)


def test_unknown_inputs_give_none() -> None:
    regions = {1: _r(1, 1, 10, 50, None)}
    assert parallel_fraction([1], regions) is None
    assert parallel_fraction([99], regions) is None
    assert parallel_fraction([], regions) == 0.0
    assert ceilings([99], 4, regions) == (None, None, None)


def test_fraction_clamped_to_one() -> None:
    regions = {1: _r(1, 1, 1, 5, 0.8), 2: _r(2, 1, 6, 9, 0.8)}
    assert parallel_fraction([1, 2], regions) == 1.0


def test_finite_or_none() -> None:
    assert finite_or_none(math.inf) is None
    assert finite_or_none(None) is None
    assert finite_or_none(1.23456) == 1.2346


# -- nesting through calls ------------------------------------------------------


def test_region_in_an_exclusive_callee_is_counted_once() -> None:
    regions = {
        1: _r(1, 1, 10, 50, 0.6, "1:1", ["1:100"]),
        2: _r(2, 1, 120, 130, 0.5, "1:100"),
        3: _r(3, 1, 60, 70, 0.1, "1:1"),
    }
    assert math.isclose(cast(float, parallel_fraction([1, 2, 3], regions)), 0.7)
    assert math.isclose(cast(float, parallel_fraction([2, 3], regions)), 0.6)


def test_callee_not_exclusive_is_not_merged() -> None:
    # 2 sits in a function that 1 does not own (its callees are empty): both count
    regions = {1: _r(1, 1, 10, 50, 0.6, "1:1"), 2: _r(2, 1, 120, 130, 0.3, "1:100")}
    assert math.isclose(cast(float, parallel_fraction([1, 2], regions)), 0.9)


def test_nesting_does_not_depend_on_the_order() -> None:
    regions = {
        1: _r(1, 1, 10, 50, 0.5, "1:1", ["1:100"]),
        2: _r(2, 2, 5, 9, 0.4, "2:1"),
        3: _r(3, 3, 5, 9, 0.2, "1:100"),
    }
    results = {
        round(cast(float, parallel_fraction(order, regions)), 9)
        for order in ([1, 2, 3], [3, 2, 1], [2, 3, 1], [3, 1, 2])
    }
    assert results == {0.9}


def test_mutual_coverage_keeps_exactly_one() -> None:
    # two regions that each own the function of the other (a call cycle): the larger share stays
    regions = {
        1: _r(1, 1, 10, 20, 0.4, "1:1", ["1:100"]),
        2: _r(2, 1, 110, 120, 0.3, "1:100", ["1:1"]),
    }
    assert parallel_fraction([1, 2], regions) == 0.4
    assert parallel_fraction([2, 1], regions) == 0.4
    kept = cast(List[Dict[str, Any]], kept_region_records([1, 2], regions))
    assert len(kept) == 1


def test_equal_shares_prefer_the_larger_range_then_the_id() -> None:
    regions = {1: _r(1, 1, 20, 30, 0.3), 2: _r(2, 1, 10, 50, 0.3), 3: _r(3, 1, 10, 50, 0.3)}
    kept = cast(List[Dict[str, Any]], kept_region_records([1, 2, 3], regions))
    assert len(kept) == 1


# -- iteration cap ----------------------------------------------------------------


def test_iteration_cap_values() -> None:
    def speedup(k: Optional[int], n: int = 8) -> float:
        regions = {1: _r(1, 1, 1, 9, 1.0, iterations=k)}
        return cast(float, set_ceiling([1], n, regions))

    assert math.isclose(speedup(11), 5.5)  # ceil(11 / 8) = 2 rounds of 11 iterations
    assert math.isclose(speedup(3), 3.0)
    assert math.isclose(speedup(None), 8.0)
    assert math.isclose(speedup(125), 125 / 16)
    assert math.isclose(speedup(8), 8.0)


def test_limit_is_finite_with_caps() -> None:
    regions = {1: _r(1, 1, 1, 9, 0.5, iterations=10), 2: _r(2, 1, 20, 29, 0.25, iterations=5)}
    assert math.isclose(cast(float, set_limit([1, 2], regions)), 1 / (0.25 + 0.05 + 0.05))
    # without iteration data a region is unbounded: only its serial part limits
    assert set_limit([1], {1: _r(1, 1, 1, 9, 1.0)}) == math.inf
    assert math.isclose(cast(float, set_limit([1], {1: _r(1, 1, 1, 9, 0.5)})), 2.0)
    assert set_limit([1], {1: _r(1, 1, 1, 9, 1.0, iterations=4)}) == 4.0


def test_no_iteration_cap_path() -> None:
    regions = {1: _r(1, 1, 1, 9, 1.0, iterations=3)}
    assert set_ceiling([1], 8, regions) == 3.0
    uncapped = without_iteration_cap(regions)
    assert uncapped[1].iterations is None
    assert set_ceiling([1], 8, uncapped) == 8.0
    assert set_ceiling([1], 8, regions) == 3.0  # the original is untouched


def test_set_functions_with_unknown_inputs() -> None:
    regions = {1: _r(1, 1, 10, 50, None)}
    assert set_ceiling([1], 4, regions) is None
    assert set_ceiling([1], 0, {1: _r(1, 1, 1, 2, 0.5)}) is None
    assert set_limit([99], regions) is None
    assert set_ceiling([], 8, regions) == 1.0
    assert set_limit([], regions) == 1.0


def test_kept_region_records() -> None:
    regions = {
        1: _r(1, 1, 10, 50, 0.6, "1:1", ["1:100"], iterations=11),
        2: _r(2, 1, 120, 130, 0.5, "1:100", iterations=3),
    }
    assert kept_region_records([1, 2], regions) == [{"share": 0.6, "iterations": 11}]
    assert kept_region_records([7], regions) is None


def test_lulesh_like_set() -> None:
    regions = {
        776: _r(776, 1, 2348, 2400, 0.246, "f776", ["f781", "f795"], 11),
        781: _r(781, 1, 2211, 2230, 0.237, "f781"),
        795: _r(795, 1, 2009, 2020, 0.056, "f795"),
        748: _r(748, 1, 1495, 1520, 0.143, "f748", (), 125),
        760: _r(760, 1, 1700, 1710, 0.083, "f760", (), 11),
        778: _r(778, 1, 2420, 2430, 0.115, "f778", (), 11),
        779: _r(779, 1, 2440, 2450, 0.056, "f779", (), 11),
    }
    ids = [748, 760, 776, 778, 779, 781, 795]
    p, ceiling, limit = ceilings(ids, 8, regions)
    assert math.isclose(cast(float, p), 0.643)
    # the 781 and 795 shares belong to 776
    assert [r["share"] for r in cast(List[Dict[str, Any]], kept_region_records(ids, regions))] == [
        0.246,
        0.143,
        0.115,
        0.083,
        0.056,
    ]
    expected_time = (1 - 0.643) + 0.246 * 2 / 11 + 0.143 * 16 / 125 + (0.115 + 0.083 + 0.056) * 2 / 11
    assert math.isclose(cast(float, ceiling), 1 / expected_time)
    assert math.isclose(cast(float, ceiling), 2.1449, abs_tol=5e-4)
    assert cast(float, limit) < 1 / (1 - 0.643)
    # without the nesting through calls the old model would report 5.5x
    old = amdahl_ceiling(0.246 + 0.143 + 0.115 + 0.083 + 0.056 + 0.237 + 0.056, 8)
    assert cast(float, old) > 4.0
