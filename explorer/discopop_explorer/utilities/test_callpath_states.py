# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from discopop_explorer.utilities.callpath_states import (
    add_runtime_states,
    call_instructions_of_state,
    read_callpath_tree,
    read_runtime_states,
)

# main -> h -> put (called by the instruction 68), and a second call of put by the instruction 72
TREE = {
    "14": ("1", "main"),
    "21": ("14", "call_85"),
    "22": ("21", "h"),
    "24": ("22", "call_68"),
    "25": ("24", "put"),
    "23": ("22", "call_72"),
    "31": ("23", "put"),
}


def test_the_calls_on_the_callpath_of_a_state_are_listed() -> None:
    assert call_instructions_of_state(TREE, "25") == {85, 68}
    assert call_instructions_of_state(TREE, "31") == {85, 72}
    assert call_instructions_of_state(TREE, "22") == {85}


def test_an_unknown_state_or_none_has_no_callpath() -> None:
    assert call_instructions_of_state(TREE, "99") is None
    assert call_instructions_of_state(TREE, None) is None


def test_a_cycle_in_the_tree_ends_the_walk() -> None:
    assert call_instructions_of_state({"1": ("2", "call_5"), "2": ("1", "call_6")}, "1") == {5, 6}


def test_the_tree_is_read_from_the_mapping_file(tmp_path: Path) -> None:
    mapping = tmp_path / "stateID_to_callpath_mapping.txt"
    mapping.write_text("# comment\n1 1 ROOT\n14 1 main\n21 14 call_85\n\n")
    assert read_callpath_tree(str(mapping)) == {"1": ("1", "ROOT"), "14": ("1", "main"), "21": ("14", "call_85")}
    assert read_callpath_tree(str(tmp_path / "missing.txt")) == {}


# main.cpp (root 1): main -> its loop iterations 23 / 25 -> call_22 -> draw (29 / 30, declarations: draw is defined in
# random.cpp). random.cpp (root 1001): draw (1013) -> draw_loopstate0 (1014) -> call_40 (1015) -> next (1016)
TWO_MODULES = {
    "1": ("1", "ROOT"),
    "20": ("1", "main"),
    "23": ("20", "main_loopstate0"),
    "25": ("23", "main_loopstate1"),
    "28": ("23", "call_22"),
    "29": ("28", "_Z4drawv"),
    "26": ("25", "call_22"),
    "30": ("26", "_Z4drawv"),
    "1001": ("1001", "ROOT"),
    "1013": ("1001", "_Z4drawv"),
    "1014": ("1013", "_Z4drawv_loopstate0"),
    "1015": ("1014", "call_40"),
    "1016": ("1015", "_Z4nextv"),
}


def _callpath(tree: Dict[str, Tuple[str, str]], state: str) -> List[str]:
    labels: List[str] = []
    while tree[state][0] != state:
        labels.append(tree[state][1])
        state = tree[state][0]
    return list(reversed(labels))


def _runtime_states(tmp_path: Path, lines: List[str]) -> Path:
    path = tmp_path / "callpath_runtime_states.txt"
    path.write_text("# Format: <state_id> <base_state_id> <static_state_id> <include_root 0|1>\n" + "\n".join(lines))
    return path


def test_a_state_below_a_declaration_continues_its_callpath(tmp_path: Path) -> None:
    tree = dict(TWO_MODULES)
    # draw's loop iteration in the calls of the iterations 0 and 1 of main's loop
    added = add_runtime_states(tree, str(_runtime_states(tmp_path, ["2001 29 1014 0", "2002 30 1014 0"])))
    assert added == 2
    assert _callpath(tree, "2001") == ["main", "main_loopstate0", "call_22", "_Z4drawv", "_Z4drawv_loopstate0"]
    assert _callpath(tree, "2002") == [
        "main",
        "main_loopstate0",
        "main_loopstate1",
        "call_22",
        "_Z4drawv",
        "_Z4drawv_loopstate0",
    ]


def test_states_the_run_did_not_enter_get_ids_of_their_own(tmp_path: Path) -> None:
    tree = dict(TWO_MODULES)
    # next, called from draw's loop: its parents in that context were left out by fall-through transitions
    add_runtime_states(tree, str(_runtime_states(tmp_path, ["2001 29 1016 0"])))
    assert _callpath(tree, "2001") == [
        "main",
        "main_loopstate0",
        "call_22",
        "_Z4drawv",
        "_Z4drawv_loopstate0",
        "call_40",
        "_Z4nextv",
    ]
    new_ids = set(tree) - set(TWO_MODULES) - {"2001"}
    assert len(new_ids) == 2
    assert all(int(state) > 2001 for state in new_ids)


@pytest.mark.filterwarnings("error")
def test_a_state_entered_later_shares_the_nodes_of_its_context(tmp_path: Path) -> None:
    tree = dict(TWO_MODULES)
    add_runtime_states(tree, str(_runtime_states(tmp_path, ["2002 29 1016 0", "2001 29 1014 0"])))
    assert tree["2002"][0] != "2001" and _callpath(tree, tree["2002"][0])[-2:] == ["_Z4drawv_loopstate0", "call_40"]
    assert tree[tree["2002"][0]][0] == "2001"


def test_a_state_with_its_root_follows_the_call_without_a_declaration(tmp_path: Path) -> None:
    """an indirect call in iteration 0: no state stands for draw in main.cpp"""
    tree = dict(TWO_MODULES)
    add_runtime_states(tree, str(_runtime_states(tmp_path, ["2001 23 1013 1", "2002 2001 1014 0"])))
    assert _callpath(tree, "2001") == ["main", "main_loopstate0", "_Z4drawv"]
    assert _callpath(tree, "2002") == ["main", "main_loopstate0", "_Z4drawv", "_Z4drawv_loopstate0"]
    assert call_instructions_of_state(tree, "2002") == set()


def test_a_state_with_the_id_of_a_static_one_is_left_out(tmp_path: Path) -> None:
    tree = dict(TWO_MODULES)
    with pytest.warns(UserWarning, match="ids of static states"):
        added = add_runtime_states(tree, str(_runtime_states(tmp_path, ["1014 29 1014 0"])))
    assert added == 0
    assert tree == TWO_MODULES


def test_without_the_file_nothing_is_added(tmp_path: Path) -> None:
    tree = dict(TWO_MODULES)
    assert add_runtime_states(tree, str(tmp_path / "missing.txt")) == 0
    assert tree == TWO_MODULES


def test_malformed_lines_are_skipped(tmp_path: Path) -> None:
    path = _runtime_states(tmp_path, ["2001 29 1014", "x 29 1014 0", "2002 29 1014 0"])
    assert read_runtime_states(str(path)) == [("2002", "29", "1014", False)]
