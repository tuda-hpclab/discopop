# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The greedy search selects the versions of inner loops which a collapsed loop requires."""

from types import SimpleNamespace
from typing import Any, List, cast

import networkx as nx  # type: ignore
import pytest
from sympy import Integer  # type: ignore

from discopop_library.discopop_optimizer.classes.edges.RequirementEdge import RequirementEdge
from discopop_library.discopop_optimizer.optimization import greedy

OUTER, OUTER_PARALLEL, OUTER_COLLAPSED, INNER, INNER_PARALLEL, INNER_COLLAPSED = 1, 2, 3, 11, 12, 13


class _Function(object):
    node_id = 0
    name = "main"


@pytest.mark.parametrize(
    "outer_costs, expected", [(50, [OUTER_COLLAPSED, INNER_COLLAPSED]), (500, [OUTER_PARALLEL, INNER])]
)
@pytest.mark.parametrize("inner_first", [True, False])
def test_a_collapsed_loop_can_be_selected(
    monkeypatch: pytest.MonkeyPatch, outer_costs: int, expected: List[int], inner_first: bool
) -> None:
    graph = nx.DiGraph()
    for node_id in (OUTER, OUTER_PARALLEL, OUTER_COLLAPSED, INNER, INNER_PARALLEL, INNER_COLLAPSED):
        is_sequential = node_id in (OUTER, INNER, INNER_COLLAPSED)
        graph.add_node(
            node_id,
            data=SimpleNamespace(
                represents_sequential_version=lambda is_sequential=is_sequential: is_sequential, device_id=0
            ),
        )
    graph.add_edge(OUTER_COLLAPSED, INNER_COLLAPSED, data=RequirementEdge())
    graph.add_edge(INNER_COLLAPSED, OUTER_COLLAPSED, data=RequirementEdge())
    experiment: Any = SimpleNamespace(
        optimization_graph=graph, get_system=lambda: SimpleNamespace(get_host_device_id=lambda: 0)
    )
    costs = {
        (OUTER, INNER): 1000,
        (OUTER_PARALLEL, INNER): 100,
        (OUTER, INNER_PARALLEL): 900,
        (OUTER_COLLAPSED, INNER_COLLAPSED): outer_costs,
    }
    monkeypatch.setattr(greedy, "check_configuration_validity", lambda _, __, c: tuple(sorted(c)) in costs)
    monkeypatch.setattr(
        greedy, "evaluate_configuration", lambda _, c, __: (c, Integer(costs[tuple(sorted(c))]), object())
    )
    monkeypatch.setattr(greedy, "__get_optimizer_output_pattern", lambda selection, *_: selection)
    decision_sets = [[OUTER, OUTER_PARALLEL, OUTER_COLLAPSED], [INNER, INNER_PARALLEL, INNER_COLLAPSED]]
    if inner_first:
        decision_sets.reverse()
    function: Any = _Function()

    plotter: Any = SimpleNamespace(print_decision=lambda *_: None)

    selection: Any = greedy.greedy_search(experiment, {function: decision_sets}, cast(Any, None), "", plotter)

    assert sorted(selection) == expected
