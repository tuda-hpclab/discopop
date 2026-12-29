# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The data which a configuration moves, and what this costs. Only the CPU is considered: the data of a function is
created at its first use, stays on the host and is deleted at the end."""

from typing import Any, Callable, Dict, List, Tuple

import pytest
from sympy import Symbol  # type: ignore

from discopop_explorer.aliases.MemoryRegion import MemoryRegion
from discopop_library.discopop_optimizer.CostModels.CostModel import CostModel
from discopop_library.discopop_optimizer.CostModels.DataTransfer.DataTransferCosts import add_data_transfer_costs
from discopop_library.discopop_optimizer.DataTransfers.NewDataTransfers import (
    calculate_data_transfers_by_models,
    new_calculate_data_transfers,
)
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.classes.context.ContextObject import ContextObject
from discopop_library.discopop_optimizer.classes.context.ContextObjectUtils import get_transfer_costs
from discopop_library.discopop_optimizer.classes.context.Update import Update, construct_update_from_dict
from discopop_library.discopop_optimizer.classes.nodes.FunctionRoot import FunctionRoot
from discopop_library.discopop_optimizer.classes.types.DataAccessType import ReadDataAccess, WriteDataAccess
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at

AddOption = Callable[..., int]


def _read(experiment: Experiment, node_id: int, name: str) -> None:
    region = ReadDataAccess(MemoryRegion("region_" + name), name)
    data_at(experiment.optimization_graph, node_id).read_memory_regions.add(region)


def _write(experiment: Experiment, node_id: int, name: str, unique_id: int) -> None:
    region = WriteDataAccess(MemoryRegion("region_" + name), unique_id, name)
    data_at(experiment.optimization_graph, node_id).written_memory_regions.add(region)


def _describe(updates: List[Update]) -> List[Tuple[int, str, str]]:
    """The target node, the variable and what happens to it."""
    assert {(update.source_device_id, update.target_device_id) for update in updates} <= {(0, 0)}
    return [
        (
            update.target_node_id,
            str(update.write_data_access.var_name),
            "delete" if update.delete_data else "create" if update.is_first_data_occurrence else "update",
        )
        for update in updates
    ]


def test_data_is_created_once_and_deleted_at_the_end(program: Experiment) -> None:
    _read(program, 1, "a")
    _write(program, 4, "a", 1)
    _read(program, 4, "b")

    updates = new_calculate_data_transfers(program.optimization_graph, [], program, [0])

    assert _describe(updates) == [(1, "a", "create"), (4, "b", "create"), (4, "a", "delete"), (4, "b", "delete")]


def test_the_data_of_a_loop_body_is_deleted_after_the_loop(program: Experiment) -> None:
    _read(program, 1, "a")
    _read(program, 5, "a")
    _write(program, 5, "b", 1)

    updates = new_calculate_data_transfers(program.optimization_graph, [], program, [0])

    assert _describe(updates) == [(1, "a", "create"), (5, "b", "create"), (5, "b", "delete"), (4, "a", "delete")]


def test_only_the_selected_version_of_a_loop_moves_data(program: Experiment, add_option: AddOption) -> None:
    option = add_option(program, "1:2")
    _read(program, 2, "sequential")
    _read(program, option, "parallel")
    graph = program.optimization_graph

    moved: Dict[int, Any] = {
        decision: {name for _, name, _ in _describe(new_calculate_data_transfers(graph, decisions, program, [0]))}
        for decision, decisions in ((2, [2]), (option, [option]), (-1, []))
    }

    assert moved == {2: {"sequential"}, option: {"parallel"}, -1: {"sequential"}}


def test_the_calculations_are_independent_of_each_other(program: Experiment) -> None:
    _read(program, 1, "a")
    _write(program, 4, "a", 1)
    _read(program, 11, "a")
    graph = program.optimization_graph

    def calculate(functions: List[int]) -> List[Tuple[int, str, str]]:
        return _describe(new_calculate_data_transfers(graph, [], program, functions))

    main, helper = calculate([0]), calculate([10])

    assert helper == [(11, "a", "create"), (11, "a", "delete")]
    assert calculate([10, 0]) == helper + main
    assert calculate([0]) == main


def test_every_model_gets_the_updates_of_its_path(program: Experiment, add_option: AddOption) -> None:
    option = add_option(program, "1:2")
    _read(program, option, "parallel")
    main = data_at(program.optimization_graph, 0)
    assert isinstance(main, FunctionRoot)
    zero = CostModel(Symbol("p") * 0, Symbol("s") * 0)
    models = [CostModel(zero.parallelizable_costs, zero.sequential_costs, path_decisions=[d]) for d in (2, option)]

    result = calculate_data_transfers_by_models(program.optimization_graph, {main: models}, program)

    assert [model.path_decisions for model, _ in result[main]] == [[2], [option]]
    assert [len(context.necessary_updates) for _, context in result[main]] == [0, 2]


def test_the_transfer_costs_are_added_to_the_sequential_costs(program: Experiment) -> None:
    """8 bytes per memory region, which the host moves to itself at 1000 GB/s without a delay."""
    _read(program, 1, "a")
    _read(program, 1, "b")
    context = ContextObject(0, [0])
    context.necessary_updates = set(new_calculate_data_transfers(program.optimization_graph, [], program, [0]))
    assert len(context.necessary_updates) == 4

    costs = get_transfer_costs(context, program)

    assert costs.parallelizable_costs == 0
    assert costs.sequential_costs.free_symbols == set(costs.symbol_value_suggestions)
    expected = pytest.approx(4 * 8 / 1000000)
    assert float(costs.sequential_costs.xreplace(costs.symbol_value_suggestions)) == expected

    main = data_at(program.optimization_graph, 0)
    assert isinstance(main, FunctionRoot)
    p, s = Symbol("p"), Symbol("s")
    model = CostModel(p, s, path_decisions=[2])
    [(total, total_context)] = add_data_transfer_costs(program.optimization_graph, {main: [(model, context)]}, program)[
        main
    ]
    assert total_context is context and total.path_decisions == [2]
    assert (total.parallelizable_costs, total.sequential_costs) == (p, s + costs.sequential_costs)
    assert model.sequential_costs == s


def test_no_updates_cost_nothing(program: Experiment) -> None:
    costs = get_transfer_costs(ContextObject(0, [0]), program)

    assert (costs.parallelizable_costs, costs.sequential_costs) == (0, 0)


def test_an_update_survives_saving_and_loading() -> None:
    access = WriteDataAccess(MemoryRegion("region_a"), 3, "a", from_call=True)
    update: Any = Update(1, 2, 0, 0, access, True, "1:1", "1:2", range=(0, 7), delete_data=True)  # type: ignore[arg-type]

    loaded = construct_update_from_dict(update.toDict())

    assert loaded.toDict() == update.toDict()
    assert (loaded.range, loaded.delete_data, loaded.write_data_access.from_call) == ((0, 7), True, True)
