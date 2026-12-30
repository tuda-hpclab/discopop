# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Tests of the entry counts in the output of the hotspot analyzer."""

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from discopop_hotspot_analyzer.hotspot_analyzer import HotspotAnalyzerArguments, run


def _analyze(dot_dp: Path, monkeypatch: pytest.MonkeyPatch, *results: str) -> Dict[str, Dict[str, Any]]:
    """``Hotspots.json`` by kind and line for a program with ``main`` and two loops."""
    private = dot_dp / "hotspot_detection" / "private"
    private.mkdir(parents=True)
    (dot_dp / "FileMapping.txt").write_text("1\t/src/main.c\n")
    (private / "cs_id.txt").write_text("1 func 1 1 main\n2 loop 10 1\n3 loop 20 1\n")
    for index, text in enumerate(results):
        (private / f"hotspot_result_{index}.txt").write_text(text)
    monkeypatch.chdir(dot_dp)  # the analyzer changes the directory and does not return
    run(HotspotAnalyzerArguments())
    regions = json.loads((dot_dp / "hotspot_detection" / "Hotspots.json").read_text())["code_regions"]
    return {f"{region['typ']}:{region['lineNum']}": region for region in regions}


def test_entries_and_runs_are_parallel_to_the_runtimes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    regions = _analyze(tmp_path, monkeypatch, "1 1.0 1\n2 0.5 10\n3 0.0 0\n", "1 4.0 1\n2 2.0 30\n3 1.0 5\n")
    loop = regions["LOOP:10"]
    assert (loop["runtimes"], loop["entries"], loop["runs"]) == ([0.5, 2.0], [10, 30], [0, 1])
    # only executed in the second run
    late = regions["LOOP:20"]
    assert (late["runtimes"], late["entries"], late["runs"]) == ([1.0], [5], [1])


def test_the_counts_do_not_change_the_classification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    counted = _analyze(tmp_path / "new", monkeypatch, "1 1.0 1\n2 0.5 10\n3 0.0 7\n", "1 4.0 1\n2 2.0 30\n3 1.0 5\n")
    old = _analyze(tmp_path / "old", monkeypatch, "1 1.0\n2 0.5\n3 0.0\n", "1 4.0\n2 2.0\n3 1.0\n")
    assert old["LOOP:10"]["entries"] == [None, None]
    for regions in (counted, old):
        for region in regions.values():
            del region["entries"]
    assert counted == old
