# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Amdahl ceilings for a set of applied parallelization suggestions.

For a set of suggestions, ``p`` is the fraction of the sequential runtime spent in the
regions those suggestions parallelize. Amdahl's law then bounds the achievable speedup:

* ``amdahl_ceiling(p, n) = 1 / ((1 - p) + p / n)`` for ``n`` threads, and
* ``amdahl_limit(p) = 1 / (1 - p)`` for an unlimited number of threads.

Those pure formulas assume that every parallelized region splits perfectly over ``n`` threads and that the
regions are disjoint. :func:`set_ceiling` and :func:`set_limit` refine both for a *set* of suggestions:

* **Nesting.** A selected region that is part of another selected region is counted once (:func:`kept_regions`):
  statically (its lines lie inside the other region's lines of the same file) and dynamically (it sits in a
  function that is called only from inside the other region, ``SuggestionRegion.exclusive_callees``).
* **Iteration cap.** A loop of ``k`` iterations of equal cost cannot use more than ``k`` threads: on ``n`` threads
  it needs ``share * ceil(k / n) / k`` of the runtime (``share / n`` without iteration data). With unlimited
  threads it needs ``share / k``, so the limit is finite for such a region as well.

``p`` is an *estimate*: region runtimes come from the instrumented hotspot-detection runs (``Hotspots.json``), not
from the measured program. The iteration counts come from the *dependence profiling* input (usually the smallest
configuration), not from the hotspot or tuning input: a loop whose trip count grows with the input is under-counted
when profiled on a small input, which lowers its ceiling (``--no-iteration-cap`` ignores them). Every function
returns None rather than a guess when an input is unknown, so a consumer can leave the point out.
"""

import dataclasses
import math
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple


@dataclass(frozen=True)
class SuggestionExtent:
    """The source range one suggestion parallelizes (from the detection result, without runtimes)."""

    suggestion_id: int
    file_id: int
    start_line: int
    end_line: int
    # "file:line" of the function containing the suggestion's first line, None if unknown
    function: Optional[str] = None
    # functions whose calls all happen (transitively) from inside this region, see regions.py
    exclusive_callees: FrozenSet[str] = frozenset()
    # average iteration count of the loop the suggestion parallelizes (>= 1), None if it is no loop / unknown
    iterations: Optional[int] = None


@dataclass(frozen=True)
class SuggestionRegion:
    """The source range one suggestion parallelizes and its share of the program's runtime."""

    suggestion_id: int
    file_id: int
    start_line: int
    end_line: int
    # region runtime / whole-program runtime, None if no hotspot region matched
    time_share: Optional[float]
    function: Optional[str] = None
    exclusive_callees: FrozenSet[str] = frozenset()
    iterations: Optional[int] = None


def without_iteration_cap(regions: Dict[int, SuggestionRegion]) -> Dict[int, SuggestionRegion]:
    """The same regions without iteration counts: every region then splits over any number of threads."""
    return {k: dataclasses.replace(r, iterations=None) for k, r in regions.items()}


def _statically_nested(inner: SuggestionRegion, outer: SuggestionRegion) -> bool:
    return inner.file_id == outer.file_id and outer.start_line <= inner.start_line and inner.end_line <= outer.end_line


def _covers(outer: SuggestionRegion, inner: SuggestionRegion) -> bool:
    """Whether ``inner`` is part of ``outer``: contained in its lines, or in a function only ``outer`` calls."""
    if outer.suggestion_id == inner.suggestion_id:
        return False
    if _statically_nested(inner, outer):
        return True
    return inner.function is not None and inner.function in outer.exclusive_callees


def kept_regions(
    suggestion_ids: Iterable[int], regions: Dict[int, SuggestionRegion]
) -> Optional[List[SuggestionRegion]]:
    """The regions of the suggestions that are not part of another selected suggestion's region (None if the share
    of any suggestion is unknown).

    Candidates are processed by share, largest first (ties: the larger line range, then the id); a region is kept
    only if no region kept before covers it. The result does not depend on the order of ``suggestion_ids``.
    """
    selected: Dict[int, SuggestionRegion] = {}
    for suggestion_id in suggestion_ids:
        region = regions.get(int(suggestion_id))
        if region is None or region.time_share is None:
            return None
        selected[region.suggestion_id] = region
    ordered = sorted(
        selected.values(),
        key=lambda r: (-(r.time_share or 0.0), -(r.end_line - r.start_line), r.file_id, r.start_line, r.suggestion_id),
    )
    kept: List[SuggestionRegion] = []
    for region in ordered:
        if any(_covers(k, region) for k in kept):
            continue
        kept.append(region)
    return kept


def _shares(kept: List[SuggestionRegion]) -> Tuple[List[float], float]:
    """Shares of the kept regions, scaled to sum to at most 1 (estimates may add up to more), and their sum."""
    raw = [r.time_share or 0.0 for r in kept]
    total = sum(raw)
    scale = 1.0 / total if total > 1.0 else 1.0
    return [s * scale for s in raw], min(1.0, total)


def region_time(share: float, iterations: Optional[int], threads: Optional[int]) -> float:
    """Runtime share a region needs on ``threads`` threads (None: unlimited): ``k`` iterations of equal cost take
    ``ceil(k / n) / k`` of the sequential time, a region without iteration data ``1 / n``."""
    if iterations is None or iterations < 1:
        return 0.0 if threads is None else share / threads
    if threads is None:
        return share / iterations
    return share * math.ceil(iterations / threads) / iterations


def parallel_fraction(suggestion_ids: Iterable[int], regions: Dict[int, SuggestionRegion]) -> Optional[float]:
    """Fraction of the sequential runtime covered by the suggestions, or None if unknown.

    A suggestion whose region is part of another selected suggestion's region is already covered by it and is
    counted once (see :func:`kept_regions`). The empty set covers nothing: p = 0.
    """
    kept = kept_regions(suggestion_ids, regions)
    if kept is None:
        return None
    return _shares(kept)[1]


def _bound(kept: List[SuggestionRegion], threads: Optional[int]) -> float:
    shares, p = _shares(kept)
    parallel = sum(region_time(s, r.iterations, threads) for s, r in zip(shares, kept))
    denominator = (1.0 - p) + parallel
    return math.inf if denominator <= 1e-12 else 1.0 / denominator


def set_ceiling(suggestion_ids: Iterable[int], threads: int, regions: Dict[int, SuggestionRegion]) -> Optional[float]:
    """Speedup bound of a set of suggestions on ``threads`` threads, with nesting and the iteration cap (None if
    unknown)."""
    if threads < 1:
        return None
    kept = kept_regions(suggestion_ids, regions)
    return None if kept is None else _bound(kept, threads)


def set_limit(suggestion_ids: Iterable[int], regions: Dict[int, SuggestionRegion]) -> Optional[float]:
    """Speedup bound of a set of suggestions on unlimited threads: ``math.inf`` if no iteration count bounds a
    region and p == 1, None if unknown."""
    kept = kept_regions(suggestion_ids, regions)
    return None if kept is None else _bound(kept, None)


def kept_region_records(
    suggestion_ids: Iterable[int], regions: Dict[int, SuggestionRegion]
) -> Optional[List[Dict[str, Any]]]:
    """``[{"share", "iterations"}]`` of the kept regions, enough to compute the ceiling at any thread count (with
    :func:`region_time`; shares adding up to more than 1 are scaled down); None if unknown."""
    kept = kept_regions(suggestion_ids, regions)
    if kept is None:
        return None
    return [{"share": round(r.time_share or 0.0, 6), "iterations": r.iterations} for r in kept]


def amdahl_ceiling(p: Optional[float], threads: int) -> Optional[float]:
    """Speedup bound for parallel fraction ``p`` on ``threads`` threads (None if unknown)."""
    if p is None or threads < 1:
        return None
    return 1.0 / ((1.0 - p) + p / threads)


def amdahl_limit(p: Optional[float]) -> Optional[float]:
    """Speedup bound for an unlimited number of threads; ``math.inf`` if p == 1, None if unknown."""
    if p is None:
        return None
    if p >= 1.0:
        return math.inf
    return 1.0 / (1.0 - p)


def finite_or_none(value: Optional[float]) -> Optional[float]:
    """Rounded value for JSON: None and infinity (not valid JSON) both become None."""
    if value is None or math.isinf(value) or math.isnan(value):
        return None
    return round(value, 4)


def ceilings(
    suggestion_ids: Iterable[int], threads: int, regions: Dict[int, SuggestionRegion]
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """(parallel fraction, set ceiling at ``threads``, set ceiling at unlimited threads)."""
    ids = list(suggestion_ids)
    return parallel_fraction(ids, regions), set_ceiling(ids, threads, regions), set_limit(ids, regions)
