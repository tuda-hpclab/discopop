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
Microbench/parallel_loop_model.py) or, without them, the measured speedup and start-up delay. A loop with fewer
iterations than threads does not use all of them."""

from sympy import Expr, Float, Integer, Max, log  # type: ignore

from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.nodes.Loop import Loop


def get_cpu_speedup(environment: Experiment, device_id: int, suggestion_type: str) -> Expr:
    """Of a loop with enough iterations for all threads, without the overhead."""
    device = environment.get_system().get_device(device_id)
    if environment.get_system().get_parallel_loop_model(device, suggestion_type) is not None:
        return device.get_thread_count()
    return device.get_measured_speedup()


def get_cpu_factor(loop: Loop, environment: Experiment, device_id: int, suggestion_type: str) -> Expr:
    """An iteration is executed by one thread: 4 iterations are at most 4 times faster."""
    return Max(
        Integer(1) / get_cpu_speedup(environment, device_id, suggestion_type), Integer(1) / loop.iterations_symbol
    )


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
