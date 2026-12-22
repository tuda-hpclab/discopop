# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from pathlib import Path
from typing import Optional

import pytest

from discopop_library.EmpiricalAutotuning import slurm_header
from discopop_library.EmpiricalAutotuning.slurm_header import (
    JobFile,
    SlurmHeader,
    header_problems,
    job_file,
    load_header,
    log_folder,
    parse_options,
    required_options,
    save_header,
    summary,
)

MEASUREMENT = """#!/bin/bash -l
#SBATCH -A p001 --partition=standard   # the usual one
#SBATCH --time 02:00:00
#SBATCH --mem-per-cpu=2G
#SBATCH --comment="two words"
#SBATCH --nodes=1 --exclusive --requeue
##SBATCH --account=other

module load gcc
"""
BUILD = """#SBATCH -p shared
#SBATCH --mem=8G
export JOBS=4
"""


def _file(measurement: str, build: Optional[str] = None, exclusive: bool = True, given: str = "") -> JobFile:
    required = required_options(exclusive, 8, 4)
    options = parse_options(given.split())
    return job_file(SlurmHeader(measurement, build), exclusive, options, required, "/proj", "/log_%a.txt", "exec tuner")


def test_the_job_file_of_the_measurement_jobs() -> None:
    assert _file(MEASUREMENT, BUILD).text == """#!/bin/bash -l
# set by DiscoPoP
#SBATCH --array=0-7%4
#SBATCH --nodes=1
#SBATCH --exclusive
#SBATCH --no-requeue
#SBATCH --job-name=discopop_autotuner
#SBATCH --output=/log_%a.txt
# header
#SBATCH --account=p001
#SBATCH --partition=standard
#SBATCH --time=02:00:00
#SBATCH --mem-per-cpu=2G
#SBATCH --comment="two words"

##SBATCH --account=other

module load gcc

exec tuner
"""


def test_build_jobs_take_over_the_header_except_for_what_they_replace() -> None:
    file = _file(MEASUREMENT, BUILD, exclusive=False)
    options = [line[len("#SBATCH ") :] for line in file.text.splitlines() if line.startswith("#SBATCH ")]
    assert "--account=p001" in options and "--partition=shared" in options and "--partition=standard" not in options
    # the ways to say how much memory is needed exclude each other
    assert "--mem=8G" in options and "--mem-per-cpu=2G" not in options
    assert "--exclusive" not in options and "--cpus-per-task=4" in options
    assert file.text.index("module load gcc") < file.text.index("export JOBS=4") < file.text.index("exec tuner")
    assert any("--exclusive is left out" in note for note in file.notes)


@pytest.mark.parametrize("option", ["-c 96", "-n 96", "--ntasks-per-node=96", "--mem=0"])
def test_build_jobs_do_not_take_over_the_size_of_a_whole_node(option: str) -> None:
    size = option.split("=")[0]
    file = _file("#SBATCH " + option + "\n", exclusive=False)
    assert "96" not in file.text and "--mem=0" not in file.text and "--cpus-per-task=4" in file.text
    assert "build jobs share their nodes" in file.notes[0]
    assert not _file("#SBATCH " + option + "\n").notes
    # unless the header of the build jobs says so
    asked = _file("#SBATCH " + option + "\n", "#SBATCH " + option + "\n", exclusive=False)
    assert ("96" in asked.text or size + "=0" in asked.text) and not asked.notes


def test_build_jobs_keep_other_limits_of_the_memory() -> None:
    assert "--mem=8G" in _file("#SBATCH --mem=8G\n", exclusive=False).text


def test_a_build_job_can_ask_for_a_node_of_its_own() -> None:
    file = _file("", "#SBATCH --exclusive\n", exclusive=False)
    assert "#SBATCH --exclusive\n" in file.text and "--cpus-per-task" not in file.text and not file.notes


def test_options_of_the_command_line_win_over_the_header() -> None:
    text = _file(MEASUREMENT, given="-A p002 --mem=0").text
    assert "account" not in text.split("##SBATCH")[0] and "mem" not in text and "--partition=standard" in text


def test_without_a_header_the_defaults_are_used() -> None:
    assert "#SBATCH --mem=0\n" in _file("").text and "#SBATCH --cpus-per-task=4\n" in _file("", None, False).text


@pytest.mark.parametrize(
    "path, expected",
    [
        ("logs/%A_%a.out", "/proj/.discopop/project/builds/slurm/logs/%A_%a.out"),
        ("/w/%j.out", "/w/%j.out"),
        ("~/%A_%4a", "/home/me/%A_%4a"),
    ],
)
def test_the_place_of_the_output(path: str, expected: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", "/home/me")
    file = _file("#SBATCH -o " + path + "\n#SBATCH -e /e/%A_%a\n")
    assert file.logs == [expected, "/e/%A_%a"] and not file.warnings and "/log_%a.txt" not in file.text


def test_output_that_would_be_overwritten_or_lost_is_noted() -> None:
    assert "overwrite" in _file("#SBATCH -o /w/%a.out\n").warnings[0]
    assert "does not create" in _file("#SBATCH -o /w/%x/%j.out\n").warnings[0]
    assert "out of date" in _file("#SBATCH -o /proj/logs/%j.out\n").warnings[0]
    assert log_folder("/w/a/%x/%j.out") == "/w/a" and log_folder("/w/run_%x/%j.out") == "/w"
    assert log_folder("/w/%j.out") == "/w" and log_folder("x.out") == ""


@pytest.mark.parametrize(
    "text, problem",
    [
        ("#SBATCH --array=0-3", "--array cannot be used"),
        ("#SBATCH -N 2", "--nodes must be 1"),
        ("#SBATCH --exclusive=user", "share the node"),
        ("\n#SBATCH account", "line 2"),
        ('#SBATCH --comment="open', "line 1"),
        ("#!/bin/tcsh", "only bash"),
        ("#SBATCH -o $HOME/x_%j", "does not replace variables"),
    ],
)
def test_what_cannot_be_used_is_named(text: str, problem: str) -> None:
    found = header_problems(SlurmHeader(text))
    assert len(found) == 1 and problem in found[0] and found[0].startswith("Measurement jobs, ")
    assert not header_problems(SlurmHeader(MEASUREMENT, BUILD + "#SBATCH --exclusive=user\n"))


def test_the_header_of_the_project_replaces_the_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project_dir = str(tmp_path / "project")
    assert load_header(project_dir) == (SlurmHeader(), "")
    save_header(slurm_header.default_header_directory(), SlurmHeader("#SBATCH -A mine\n", "#SBATCH -p shared\n"))
    assert load_header(project_dir) == (SlurmHeader("#SBATCH -A mine\n", "#SBATCH -p shared\n"), "default")
    # also an empty one: this project needs none
    directory = slurm_header.project_header_directory(project_dir)
    save_header(directory, SlurmHeader(""))
    assert load_header(project_dir) == (SlurmHeader(""), "project")
    slurm_header.delete_header(directory)
    assert load_header(project_dir)[1] == "default"


def test_the_summary_names_what_identifies_a_header() -> None:
    assert summary(SlurmHeader(MEASUREMENT)) == "p001 · standard · 02:00:00 · 5 more options"
    assert summary(SlurmHeader("#SBATCH -q long\n")) == "1 option"
    assert summary(SlurmHeader("module load gcc\n")) == "commands only" and summary(SlurmHeader()) == "empty"
