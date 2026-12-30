# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The costs of a parallel loop on a CPU:

    parallelizable costs * factor + overhead

Both come from the same source: the formulas of the OpenMP microbenchmarks (1 / threads and the overhead, see
Microbench/parallel_loop_model.py) or, without them, the measured speedup and start-up delay."""

from sympy import Expr, Float, Integer, Max, log  # type: ignore

from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop


def get_cpu_factor(environment: Experiment, device_id: int, suggestion_type: str) -> Expr:
    device = environment.get_system().get_device(device_id)
    if environment.get_system().get_parallel_loop_model(device, suggestion_type) is not None:
        return Integer(1) / device.get_thread_count()
    return Integer(1) / device.get_measured_speedup()


def get_cpu_overhead(loop: Loop, environment: Experiment, device_id: int, suggestion_type: str) -> Expr:
    """In us."""
    device = environment.get_system().get_device(device_id)
    model = environment.get_system().get_parallel_loop_model(device, suggestion_type)
    if model is None:
        return Float(device.get_start_up_delay(suggestion_type))
    # the symbol stands for the time (us) of the code inside of the loop, see Loop.register_child
    time_per_iteration = loop.per_iteration_parallelizable_workload
    return model.build_overhead(
        device.get_thread_count(), time_per_iteration, loop.iterations_symbol, lambda value: log(value, 2), Max
    )
