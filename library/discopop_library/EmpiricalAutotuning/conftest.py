# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import pytest

from discopop_library.EmpiricalAutotuning import __main__ as autotuner_main
from discopop_library.EmpiricalAutotuning import slurm, slurm_executor, slurm_site
from discopop_library.EmpiricalAutotuning.output.progress import ProgressReporter, set_active_reporter
from discopop_library.EmpiricalAutotuning.testing import SUGGESTIONS

_LOGGED = """#!/bin/bash
trap 'echo "$(date +%s.%N) end {step} $BASHPID" >> "{log}"' EXIT
echo "$(date +%s.%N) start {step} $BASHPID" >> "{log}"
{command}
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    dot = root / ".discopop"
    configs = dot / "project" / "configs"
    (configs / "cfg").mkdir(parents=True)
    for directory in ("profiler", "explorer"):
        (dot / directory).mkdir()
    source = root / "main.c"
    source.write_text("main 0\n")
    log = tmp_path / "log.txt"
    log.write_text("")
    build = "sleep 0.3; grep -q broken main.c && exit 1; cp main.c prog.out"
    (configs / "compile.sh").write_text(_LOGGED.format(step="build", log=log, command=build))
    (configs / "cfg" / "execute.sh").write_text(_LOGGED.format(step="run", log=log, command="sleep 0.1; cat prog.out"))
    (configs / "par_settings.json").write_text(json.dumps({"CC": "cc", "CXX": "c++"}))
    (configs / "seq_settings.json").write_text(json.dumps({"CC": "cc", "CXX": "c++"}))
    (dot / "FileMapping.txt").write_text("1\t" + str(source) + "\n")
    (dot / "line_mapping.json").write_text(json.dumps({"1": {"1": 1}}))
    for suggestion in SUGGESTIONS:
        modified = tmp_path / "patched"
        modified.write_text("broken\n" if suggestion == 3 else "main " + str(suggestion) + "\n")
        diff = subprocess.run(["diff", "-Naru", str(source), str(modified)], stdout=subprocess.PIPE).stdout
        (dot / "patch_generator" / str(suggestion)).mkdir(parents=True)
        (dot / "patch_generator" / str(suggestion) / "1.patch").write_bytes(diff)
    return root


@pytest.fixture
def no_signal_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    """``main()`` in this process must not change how the tests react to signals."""
    monkeypatch.setattr(autotuner_main, "leave_on_signals", lambda: None)


@pytest.fixture
def events(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "progress.jsonl"
    reporter = ProgressReporter("cfg", str(path))
    set_active_reporter(reporter)
    yield path
    set_active_reporter(None)
    reporter.close()


@pytest.fixture
def fake_slurm(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The commands of ``fake_slurm.py``; the directory of their state."""
    state = tmp_path_factory.mktemp("slurm")
    commands = tmp_path_factory.mktemp("commands")
    for name in slurm.COMMANDS:
        # not a link: the commands go by their name
        (commands / name).write_text(
            "#!" + sys.executable + "\n" + Path(__file__).with_name("fake_slurm.py").read_text()
        )
        (commands / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(commands) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_SLURM", str(state))
    monkeypatch.setattr(slurm_site, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(slurm_site, "QUERY_SECONDS", 0.2)
    monkeypatch.setattr(slurm_executor, "GRACE_SECONDS", 0.5)
    monkeypatch.setattr(slurm, "_SUBMIT_PAUSE_SECONDS", 0)
    return state
