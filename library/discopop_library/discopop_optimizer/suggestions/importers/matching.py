# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
import copy
from typing import List, Optional, Set, cast

import networkx as nx  # type: ignore

from discopop_explorer.aliases.NodeID import NodeID
from discopop_explorer.classes.PEGraph.LoopNode import LoopNode
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.pattern_detectors.do_all_detector import DoAllInfo
from discopop_library.discopop_optimizer.utilities.MOGUtilities import get_all_loop_nodes, get_all_nodes_in_function


def is_pattern_of_loop(pet: PEGraphX, loop_cu_id: Optional[NodeID], pattern_node_id: NodeID) -> bool:
    """True if a suggestion for pattern_node_id belongs to the loop loop_cu_id. The explorer names either the loop
    itself or its entry CU. loop_cu_id is None for the parallelization options created from a loop."""
    if loop_cu_id is None:
        return False
    if pattern_node_id == loop_cu_id:
        return True
    entry_node = cast(LoopNode, pet.node_at(loop_cu_id)).get_entry_node(pet)
    return entry_node is not None and entry_node.id == pattern_node_id


def get_loops_to_optimize(graph: nx.DiGraph, hotspot_function_node_ids: List[int]) -> Set[int]:
    """The loops for which suggestions are considered: those in the given functions, or all without hotspot data."""
    loops = set(get_all_loop_nodes(graph))
    if not hotspot_function_node_ids:
        return loops
    return loops.intersection(
        node for function in hotspot_function_node_ids for node in get_all_nodes_in_function(graph, function)
    )


def copy_classification(source: DoAllInfo, target: DoAllInfo) -> None:
    """Gives a device variant of a suggestion its clauses. A new DoAllInfo classifies the variables of the loop on its
    own, which can differ from what the explorer decided for the suggestion."""
    for attribute in ("first_private", "private", "last_private", "shared", "reduction"):
        setattr(target, attribute, copy.deepcopy(getattr(source, attribute)))
