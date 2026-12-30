# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The time of parallel loops according to the formulas which Extra-P derives from the OpenMP microbenchmarks.

The microbenchmarks define the overhead of a loop as

    parallel time - sequential time / threads

It contains everything that keeps the loop from scaling perfectly, not only the time to start it. So it belongs to the
factor 1 / threads and must not be combined with a measured speedup or start-up delay.

This module is used by the GUI too, and imports neither sympy nor Extra-P.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Tuple

import numpy

np: Any = numpy  # its type stubs are incomplete

# coefficient, and (exponent, exponent of the binary logarithm) of the threads, the workload and the iterations
Term = Tuple[float, Tuple[Tuple[float, float], ...]]


def _simplify(exponent: float) -> float:
    """Sympy treats x**1.0 and x as different expressions."""
    return int(exponent) if exponent == int(exponent) else exponent


@dataclass(frozen=True)
class LoopPoint:
    """A measured loop; times in us."""

    threads: int
    workload: int
    iterations: int
    sequential: float
    overhead: float

    def to_json(self) -> List[float]:
        return [self.threads, self.workload, self.iterations, round(self.sequential, 3), round(self.overhead, 3)]

    @classmethod
    def from_json(cls, data: List[float]) -> "LoopPoint":
        threads, workload, iterations, sequential, overhead = data
        return cls(int(threads), int(workload), int(iterations), float(sequential), float(overhead))


@dataclass(frozen=True)
class ParallelLoopModel:
    terms: Tuple[Term, ...]
    time_per_workload: float  # us, translates the time of an iteration to the workload of the microbenchmarks
    max_threads: int  # of the measurements; a formula does not know how many CPUs there are

    def get_overhead(self, threads: Any, time_per_iteration: Any, iterations: Any) -> Any:
        """In us, like the time of an iteration. Numbers or arrays."""
        return self.build_overhead(threads, time_per_iteration, iterations, np.log2, np.maximum)

    def get_saved_time(self, threads: Any, time: float, entries: int, iterations: float) -> Any:
        """In s, like ``time``: of a loop in all of its entries, for a number of threads or an array of them;
        ``iterations``: per entry. Negative if the overhead is larger."""
        if entries == 0:
            return time * 0.0 * threads
        # The iterations only split the measured time: the overhead depends on the time of the loop much more than on
        # them
        overhead = self.get_overhead(threads, time / entries / iterations * 1e6, iterations)
        return time * (1 - 1 / np.maximum(1, np.minimum(threads, iterations))) - entries * overhead / 1e6

    def build_overhead(
        self,
        threads: Any,
        time_per_iteration: Any,
        iterations: Any,
        log2: Callable[[Any], Any],
        maximum: Callable[[Any, Any], Any],
    ) -> Any:
        """The functions allow to create a sympy expression as well."""
        values = (threads, maximum(time_per_iteration / self.time_per_workload, 1), maximum(iterations, 1))
        overhead: Any = 0.0
        for coefficient, exponents in self.terms:
            product: Any = coefficient
            for value, (exponent, log_exponent) in zip(values, exponents):
                if exponent:
                    product = product * value ** _simplify(exponent)
                if log_exponent:
                    product = product * log2(value) ** _simplify(log_exponent)
            overhead = overhead + product
        return maximum(overhead, 0)

    def to_json(self) -> Dict[str, Any]:
        return {
            "terms": self.terms,
            "time_per_workload": self.time_per_workload,
            "max_threads": self.max_threads,
        }

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> "ParallelLoopModel":
        terms: List[Term] = [
            (float(coefficient), tuple((float(a), float(b)) for a, b in exponents))
            for coefficient, exponents in data["terms"]
        ]
        return cls(tuple(terms), float(data["time_per_workload"]), int(data["max_threads"]))
