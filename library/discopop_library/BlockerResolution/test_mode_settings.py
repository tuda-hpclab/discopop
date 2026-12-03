# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from pathlib import Path

import pytest

from discopop_library.BlockerResolution.__main__ import _modes, build_parser
from discopop_library.BlockerResolution.mode_settings import (
    default_modes,
    save_default_modes,
    settings_path,
    stored_default_modes,
)


def test_without_a_file_discopops_defaults_apply(tmp_path: Path) -> None:
    assert stored_default_modes(str(tmp_path)) is None
    assert default_modes(str(tmp_path)) == ("accurate", "rounding", "relaxed")


def test_saved_modes_are_read_back_in_order(tmp_path: Path) -> None:
    assert save_default_modes(str(tmp_path), ["optimistic", "accurate"])
    assert default_modes(str(tmp_path)) == ("accurate", "optimistic")
    # DiscoPoP's defaults are not stored
    assert not save_default_modes(str(tmp_path), ["accurate", "rounding", "relaxed"])
    assert not Path(settings_path(str(tmp_path))).exists()
    with pytest.raises(ValueError):
        save_default_modes(str(tmp_path), [])
    with pytest.raises(ValueError):
        save_default_modes(str(tmp_path), ["loose"])


@pytest.mark.parametrize("content", ["not json", '{"default_modes": []}', '{"default_modes": ["loose"]}', "[]"])
def test_an_unusable_file_means_discopops_defaults(tmp_path: Path, content: str) -> None:
    path = Path(settings_path(str(tmp_path)))
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert default_modes(str(tmp_path)) == ("accurate", "rounding", "relaxed")


def test_a_run_without_modes_uses_the_projects_defaults(tmp_path: Path) -> None:
    save_default_modes(str(tmp_path), ["accurate", "optimistic"])
    parser = build_parser()
    assert _modes(parser, parser.parse_args(["--dot-dp-path", str(tmp_path)])) == ("accurate", "optimistic")
    # given on the command line, they win
    given = parser.parse_args(["--dot-dp-path", str(tmp_path), "--modes", "rounding"])
    assert _modes(parser, given) == ("rounding",)
