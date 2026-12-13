# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
from pathlib import Path

import pytest

from discopop_library.LineMapping.load import load_line_mapping
from discopop_library.LineMapping.save import save_line_mapping


def test_the_line_mapping_is_written_and_read_back(tmp_path: Path) -> None:
    save_line_mapping({"1": {"1": 1, "2": 3}}, str(tmp_path))
    assert load_line_mapping(str(tmp_path)) == {"1": {"1": 1, "2": 3}}
    assert sorted(os.listdir(tmp_path)) == ["line_mapping.json"]


def test_a_killed_write_leaves_the_old_line_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save_line_mapping({"1": {"1": 1}}, str(tmp_path))

    def killed(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt  # what a killed process does to the half written file

    monkeypatch.setattr(json, "dump", killed)
    with pytest.raises(KeyboardInterrupt):
        save_line_mapping({"1": {"1": 99}}, str(tmp_path))
    assert json.loads((tmp_path / "line_mapping.json").read_text()) == {"1": {"1": 1}}
