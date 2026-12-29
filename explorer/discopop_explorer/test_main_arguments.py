# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The command line of the explorer: the defaults of the options for the pragmas of the do-all patterns."""

from pathlib import Path

import pytest

from discopop_explorer.__main__ import parse_args
from discopop_library.HostpotLoader.HotspotType import HotspotType


@pytest.fixture  # type: ignore[misc]
def dot_discopop(tmp_path: Path) -> Path:
    """A .discopop directory with the files the explorer checks for (empty: the arguments are only parsed)."""
    (tmp_path / "profiler").mkdir()
    for name in ("Data.xml", "dynamic_dependencies.txt", "loop_counter_output.txt", "reduction.txt"):
        (tmp_path / "profiler" / name).write_text("")
    (tmp_path / "FileMapping.txt").write_text("")
    return tmp_path


def test_default_none_is_on_by_default(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop)]).doall_default_none is True


def test_default_none_can_be_switched_off(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop), "--no-doall-default-none"]).doall_default_none is False


def test_default_none_can_still_be_requested_explicitly(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop), "--doall-default-none"]).doall_default_none is True


def test_gui_dump_flag_is_enabled(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop), "--gui-dump"]).gui_dump is True


def test_explorer_plotting_flags_are_removed(dot_discopop: Path) -> None:
    with pytest.raises(SystemExit):
        parse_args(["--path", str(dot_discopop), "--visualize"])
    with pytest.raises(SystemExit):
        parse_args(["--path", str(dot_discopop), "--plot-task-graph"])
    with pytest.raises(SystemExit):
        parse_args(["--path", str(dot_discopop), "--plot-context-graph"])


def test_all_blocking_dependencies_is_off_by_default(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop)]).all_blocking_dependencies is False


def test_all_blocking_dependencies_reaches_the_explorer_arguments(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop), "--all-blocking-dependencies"]).all_blocking_dependencies is True


def test_unsure_suggestions_are_off_by_default(dot_discopop: Path) -> None:
    arguments = parse_args(["--path", str(dot_discopop)])
    assert arguments.enable_unsure_suggestions_file is None
    assert arguments.unsure_max_blockers == 4


def test_unsure_suggestions_are_written_to_the_default_file(dot_discopop: Path) -> None:
    arguments = parse_args(["--path", str(dot_discopop), "--unsure-suggestions", "--unsure-max-blockers", "2"])
    assert arguments.enable_unsure_suggestions_file == "explorer/unsure_suggestions.json"
    assert arguments.unsure_max_blockers == 2


def test_unsure_max_blockers_must_be_positive(dot_discopop: Path) -> None:
    with pytest.raises(SystemExit):
        parse_args(["--path", str(dot_discopop), "--unsure-max-blockers", "0"])


def test_collapsing_of_cold_regions_is_off_by_default(dot_discopop: Path) -> None:
    arguments = parse_args(["--path", str(dot_discopop)])
    assert (arguments.collapse_cold_regions, arguments.collapse_max_steps) == (False, None)


def test_collapsing_of_cold_regions_reaches_the_explorer_arguments(dot_discopop: Path) -> None:
    arguments = parse_args(["--path", str(dot_discopop), "--collapse-cold-regions", "--collapse-max-steps", "3"])
    assert (arguments.collapse_cold_regions, arguments.collapse_max_steps) == (True, 3)


def test_collapse_until_is_maybe_by_default_and_configurable(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop)]).collapse_until == HotspotType.MAYBE
    assert parse_args(["--path", str(dot_discopop), "--collapse-until", "yes"]).collapse_until == HotspotType.YES
    with pytest.raises(SystemExit):
        parse_args(["--path", str(dot_discopop), "--collapse-until", "hot"])


def test_unclassified_code_is_collapsed_unless_kept(dot_discopop: Path) -> None:
    assert parse_args(["--path", str(dot_discopop)]).collapse_keep_unclassified is False
    assert parse_args(["--path", str(dot_discopop), "--collapse-keep-unclassified"]).collapse_keep_unclassified
