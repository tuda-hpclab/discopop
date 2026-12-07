# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The callpath states of the profiler: which calls led to the instance of a function that made an access.

``stateID_to_callpath_mapping.txt`` is a prefix tree, one line ``<state id> <parent state id> <label>`` per state; the
label is a function name (``put``), a call (``call_68``: the call instruction with the id 68) or a loop state. The
state ids of a dependence tell which call of a function that several callers share produced it.
``callpath_runtime_states.txt`` adds the states the profiler created during the run (see add_runtime_states).
"""

import os
import re
import warnings
from typing import Dict, List, Optional, Set, Tuple

# state id -> (parent state id, label)
CallpathTree = Dict[str, Tuple[str, str]]

_CALL_LABEL = re.compile(r"call_(\d+)$")


def read_callpath_tree(path: str) -> CallpathTree:
    """The callpath tree of the file; empty if it does not exist."""
    tree: CallpathTree = dict()
    if not os.path.exists(path):
        return tree
    with open(path, "r") as f:
        for line in f:
            fields = line.split()
            if len(fields) >= 3 and not fields[0].startswith("#"):
                tree[fields[0]] = (fields[1], fields[2])
    return tree


def call_instructions_of_state(tree: CallpathTree, state_id: Optional[str]) -> Optional[Set[int]]:
    """The ids of the call instructions on the callpath of the state, from the root to the state. None if the state is
    unknown (no state recorded, or not in the tree): the callpath cannot be told."""
    if state_id is None or state_id not in tree:
        return None
    calls: Set[int] = set()
    visited: Set[str] = set()
    current = state_id
    while current in tree and current not in visited:
        visited.add(current)
        parent, label = tree[current]
        match = _CALL_LABEL.match(label)
        if match:
            calls.add(int(match.group(1)))
        current = parent
    return calls


# The callpath states the profiler created during the run, for functions entered without a call transition of the
# caller's module (a call into another module, an indirect call, a callback), one set per calling context.
RUNTIME_STATES_FILE = "callpath_runtime_states.txt"


def read_runtime_states(path: str) -> List[Tuple[str, str, str, bool]]:
    """The lines ``<state id> <base state id> <static state id> <include root 0|1>`` of the file: the callpath of the
    state is that of the base state, followed by the callpath of the static state from the root entry state of its
    function on, that root's own label left out unless include root is 1. Empty if the file does not exist."""
    records: List[Tuple[str, str, str, bool]] = []
    if not os.path.exists(path):
        return records
    with open(path, "r") as f:
        for line in f:
            fields = line.split()
            if len(fields) != 4 or fields[0].startswith("#") or not all(field.isdigit() for field in fields):
                continue
            records.append((fields[0], fields[1], fields[2], fields[3] == "1"))
    return records


def _function_chain(tree: CallpathTree, state_id: str) -> Optional[List[str]]:
    """The states from the root entry state of the state's function (the state below a root of the tree) down to the
    state itself; None if the state is unknown or its path does not end at a root."""
    chain: List[str] = []
    visited: Set[str] = set()
    current = state_id
    while current in tree and current not in visited:
        visited.add(current)
        parent = tree[current][0]
        if parent == current:
            return None  # a root of the tree itself carries no callpath
        chain.append(current)
        if parent in tree and tree[parent][0] == parent:
            chain.reverse()
            return chain
        current = parent
    return None


def add_runtime_states(tree: CallpathTree, path: str) -> int:
    """Adds the states of the file (see read_runtime_states) to the prefix tree, as the nodes of the callpaths they
    stand for: a static state the profiler did not enter in a context gets an id of its own there, after all others.
    A state whose id the tree knows already is left out with a warning. Returns the number of nodes added."""
    records = read_runtime_states(path)
    if not records:
        return 0
    # (base, include root, static state) -> id
    by_key: Dict[Tuple[str, bool, str], str] = {
        (base, include, static): state for state, base, static, include in records
    }
    next_id = 1 + max(
        max((int(key) for key in tree if key.isdigit()), default=0), max(int(record[0]) for record in records)
    )
    # many states share the chain of a static state (one per calling context)
    chains: Dict[str, Optional[List[str]]] = dict()
    static_states = set(tree)
    added = 0
    clashes = 0
    for state_id, base, static, include_root in records:
        if state_id in static_states:
            clashes += 1
            continue
        if static not in chains:
            chains[static] = _function_chain(tree, static)
        chain = chains[static]
        if chain is None:
            continue
        previous = base
        for position, member in enumerate(chain):
            if position == 0 and not include_root:
                continue
            node = by_key.get((base, include_root, member))
            if node is None:
                node = str(next_id)
                next_id += 1
                by_key[(base, include_root, member)] = node
            if node not in tree:
                tree[node] = (previous, tree[member][1])
                added += 1
            previous = node
    if clashes > 0:
        warnings.warn(
            str(clashes) + " callpath states of " + path + " have the ids of static states and were left out: the "
            "dependencies in them are not tied to the calls that led to them."
        )
    return added
