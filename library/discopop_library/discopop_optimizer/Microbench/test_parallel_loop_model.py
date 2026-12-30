# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
from pathlib import Path
from typing import Callable

import numpy
import pytest
from sympy import Rational, log, symbols  # type: ignore

from discopop_library.discopop_optimizer.Microbench.Microbench import MicrobenchType
from discopop_library.discopop_optimizer.Microbench.model_loader import get_terms, load_parallel_loop_model
from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import ParallelLoopModel
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment


@pytest.mark.parametrize("bench_type, factor", [(MicrobenchType.DOALL, 1), (MicrobenchType.FOR, 2)])
def test_the_formula_follows_the_measurements(microbench_file: str, bench_type: MicrobenchType, factor: int) -> None:
    model = load_parallel_loop_model(microbench_file, bench_type)

    assert model.time_per_workload == pytest.approx(0.002) and model.max_threads == 16
    # 1000 iterations of 0.2 us, i.e. of the workload 100
    assert model.get_overhead(8, 0.2, 1000) == pytest.approx(factor * (12 + 50), rel=0.05)
    copy = ParallelLoopModel.from_json(json.loads(json.dumps(model.to_json())))
    assert copy == model


def test_the_terms_of_a_formula() -> None:
    threads, workload, iterations = symbols("threads workload iterations")
    formula = 3 + 2 * threads * log(iterations, 2) ** 2 * workload ** Rational(1, 2) - iterations
    model = ParallelLoopModel(get_terms(formula), 1.0, 8)
    assert model.get_overhead(4, 9.0, 8) == pytest.approx(3 + 2 * 4 * 9 * 3 - 8)
    assert model.get_overhead(4, 9.0, numpy.array([1, 8])) == pytest.approx([2, 211])


def test_the_overhead_is_never_negative() -> None:
    model = ParallelLoopModel(((-5.0, ((0.0, 0.0),) * 3),), 1.0, 8)
    assert model.get_overhead(1, 0.0, 0) == 0


def test_the_saved_time_for_numbers_of_threads() -> None:
    model = ParallelLoopModel(((2.0, ((1.0, 0.0), (0.0, 0.0), (0.0, 0.0))),), 1.0, 8)  # 2 us per thread
    threads = numpy.array([1, 2, 8])
    # 10 entries with 4 iterations: not more than 4 threads are of use
    expected = [0 - 20e-6, 0.5 - 40e-6, 0.75 - 160e-6]
    assert model.get_saved_time(threads, 1.0, 10, 4) == pytest.approx(expected)
    assert model.get_saved_time(8, 1.0, 10, 4) == pytest.approx(expected[-1])
    assert list(model.get_saved_time(threads, 0.0, 0, 4)) == [0, 0, 0]


def test_too_many_threads_for_the_formula(
    explored_program: Path, optimize: Callable[..., Experiment], microbench_file: str
) -> None:
    data = json.loads(Path(microbench_file).read_text())
    for metrics in data["measurements"].values():
        for name in metrics:
            for entry in metrics[name]:
                entry["point"][0] /= 2
    Path(microbench_file).write_text(json.dumps(data))

    with pytest.warns(UserWarning, match="up to 8 threads, not with 16"):
        experiment = optimize(explored_program, doall_microbench_file=microbench_file)

    system = experiment.get_system()
    assert system.get_parallel_loop_model(system.get_device(0), "do_all") is None
