# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Which loop of the optimization graph a suggestion of the explorer belongs to."""

from types import SimpleNamespace
from typing import Any

from discopop_explorer.aliases.NodeID import NodeID
from discopop_library.discopop_optimizer.suggestions.importers.matching import copy_classification, is_pattern_of_loop


def _pet() -> Any:
    """The loop 1:5 with the entry CU 1:6."""
    loop = SimpleNamespace(get_entry_node=lambda pet: SimpleNamespace(id=NodeID("1:6")))
    return SimpleNamespace(node_at=lambda node_id: {NodeID("1:5"): loop}[node_id])


def test_a_suggestion_names_the_loop_or_its_entry_cu() -> None:
    assert is_pattern_of_loop(_pet(), NodeID("1:5"), NodeID("1:5"))
    assert is_pattern_of_loop(_pet(), NodeID("1:5"), NodeID("1:6"))
    assert not is_pattern_of_loop(_pet(), NodeID("1:5"), NodeID("1:11"))


def test_a_parallelization_option_matches_no_suggestion() -> None:
    assert not is_pattern_of_loop(_pet(), None, NodeID("1:6"))


def test_a_device_variant_takes_over_the_clauses() -> None:
    source: Any = SimpleNamespace(first_private=["a"], private=["b"], last_private=[], shared=["c"], reduction=["+:s"])
    target: Any = SimpleNamespace(first_private=[], private=["x"], last_private=["y"], shared=[], reduction=[])

    copy_classification(source, target)

    assert vars(target) == vars(source)
