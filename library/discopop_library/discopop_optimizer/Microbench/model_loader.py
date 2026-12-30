# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Lets Extra-P derive the overhead of parallel loops from the results of the OpenMP microbenchmarks.

As a program (used by classes/system/calibration.py), it prints the models of the file given as its argument."""

import json
import statistics
import sys
from typing import List, Tuple

import sympy  # type: ignore
from sympy import Expr, Symbol

from discopop_library.discopop_optimizer.Microbench.ExtrapInterpolatedMicrobench import ExtrapInterpolatedMicrobench
from discopop_library.discopop_optimizer.Microbench.Microbench import MicrobenchDimension, MicrobenchType
from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import ParallelLoopModel, Term

_PARAMETERS = (Symbol("threads"), Symbol("workload"), Symbol("iterations"))
BENCH_TYPES = {"do_all": MicrobenchType.DOALL, "reduction": MicrobenchType.FOR}
# us; the time of shorter loops is dominated by the resolution of the clock and the costs of the loop itself
_MIN_REFERENCE_TIME = 50


def load_parallel_loop_model(path: str, bench_type: MicrobenchType) -> ParallelLoopModel:
    overhead = ExtrapInterpolatedMicrobench(path).getFunctionSympy(bench_type, MicrobenchDimension.OVERHEAD)
    with open(path, "r") as f:
        references = json.load(f)["measurements"][bench_type.value][MicrobenchDimension.REFERENCE.value]
    times: List[float] = []
    for entry in references:
        _, workload, iterations = entry["point"]
        time = statistics.median(entry["values"])
        if time >= _MIN_REFERENCE_TIME:
            times.append(time / (workload * iterations))
    if not times:
        raise ValueError("All loops of the microbenchmark results are too short: " + path)
    return ParallelLoopModel(
        get_terms(overhead), statistics.median(times), max(int(entry["point"][0]) for entry in references)
    )


def get_terms(overhead: Expr) -> Tuple[Term, ...]:
    terms: List[Term] = []
    for term in sympy.Add.make_args(sympy.expand(overhead)):
        coefficient, factors = term.as_coeff_mul()
        value = float(coefficient)
        exponents = [[0.0, 0.0] for _ in _PARAMETERS]
        for factor in factors:
            base, exponent = factor.as_base_exp()
            if not factor.free_symbols:
                value *= float(factor)
            elif base in _PARAMETERS:
                exponents[_PARAMETERS.index(base)][0] += float(exponent)
            elif isinstance(base, sympy.log) and base.args[0] in _PARAMETERS:
                exponents[_PARAMETERS.index(base.args[0])][1] += float(exponent)
                value *= float(sympy.log(2)) ** float(exponent)  # natural to binary logarithm
            else:
                raise ValueError("Unknown term in the overhead of the microbenchmarks: " + str(factor))
        terms.append((value, tuple((a, b) for a, b in exponents)))
    return tuple(terms)


if __name__ == "__main__":
    models = {kind: load_parallel_loop_model(sys.argv[1], bench_type) for kind, bench_type in BENCH_TYPES.items()}
    print(json.dumps({kind: model.to_json() for kind, model in models.items()}))
