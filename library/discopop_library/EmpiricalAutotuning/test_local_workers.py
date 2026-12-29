# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Candidates built by several processes (--local-workers; executor.LocalExecutor, build_workers.py), with real
scripts that record when they start and end."""

import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.executor import Job, JobKind, JobResult, LocalExecutor, Stage, packages_of
from discopop_library.EmpiricalAutotuning.testing import SUGGESTIONS, intervals, jobs, left_over, overlaps


def _executor(project: Path, **overrides: Any) -> LocalExecutor:
    values: Dict[str, Any] = dict(
        log_level="WARNING",
        write_log=False,
        dot_dp_path=str(project / ".discopop"),
        skip_cleanup=False,
        sanitize=False,
        configuration="cfg",
        suggestions=None,
        allow_plots=False,
        thread_count=1,
        local_workers=3,
    )
    values.update(overrides)
    ids = iter(range(1, 100))
    return LocalExecutor(AutotunerArguments(**values), lambda: next(ids))


def test_the_packages_are_even_and_consecutive() -> None:
    assert packages_of(5, 3) == [[0], [1, 2], [3, 4]]
    assert packages_of(2, 4) == [[0], [1]]


@pytest.mark.parametrize("kept_build_trees", [True, False])
def test_candidates_are_built_in_parallel_and_run_alone(project: Path, events: Path, kept_build_trees: bool) -> None:
    executor = _executor(project, kept_build_trees=kept_build_trees)
    ended: List[JobResult] = []
    results = executor.run(Stage("s", jobs(JobKind.MEASURE)), ended.append)
    assert [r.job for r in results] == jobs(JobKind.MEASURE) and len(ended) == len(SUGGESTIONS)
    assert [r.state for r in results] == ["valid", "valid", "failed", "valid", "valid"]
    assert results[2].execution.compilation_failed

    steps = intervals(project)
    builds = [i for i in steps if i[0] == "build"]
    runs = [i for i in steps if i[0] == "run"]
    assert len(builds) == 5 and len(runs) == 4  # nothing is built twice
    assert any(overlaps(a, b) for a in builds for b in builds if a is not b)
    assert not any(overlaps(run, other) for run in runs for other in steps if other is not run)

    # every measurement is recorded
    stored = json.loads((project / ".discopop" / "project" / "execution_results.json").read_text())
    entries = stored["cfg"]["execute.sh"]["par_settings.json"]
    assert sorted(entry["applied_suggestions"] for entry in entries) == [["1"], ["2"], ["4"], ["5"]]
    states: Dict[int, List[str]] = {}
    for event in map(json.loads, events.read_text().splitlines()):
        if event["event"] == "job_state":
            states.setdefault(event["job"], []).append(event["state"])
    assert states[0] == ["preparing", "building", "waiting", "running", "valid"]
    assert states[2] == ["preparing", "building", "failed"]

    executor.close()
    assert left_over(project) == (["cfg_par"] if kept_build_trees else [])
    if kept_build_trees:
        records = project / ".discopop" / "project" / "builds"
        assert not [p for p in records.rglob("*") if "_w" in p.name]


def test_jobs_that_only_build_do_not_wait_for_each_other(project: Path) -> None:
    executor = _executor(project, compile_only=True)
    results = executor.run(Stage("s", jobs(JobKind.COMPILE)))
    executor.close()
    assert [r.state for r in results] == ["built", "built", "failed", "built", "built"]
    assert {step for step, _, _ in intervals(project)} == {"build"}


def test_copies_are_kept_if_asked_for(project: Path) -> None:
    executor = _executor(project, skip_cleanup=True)
    results = executor.run(Stage("s", jobs(JobKind.MEASURE)[:2]))
    executor.close()
    assert [(Path(r.root_path) / "prog.out").read_text() for r in results] == ["main 1\n", "main 2\n"]


@pytest.mark.parametrize("kept_build_trees", [True, False])
@pytest.mark.parametrize("step", ["build", "run"])
def test_an_interrupt_stops_the_scripts_and_leaves_nothing(project: Path, kept_build_trees: bool, step: str) -> None:
    """A signal to the tuner alone, as sent by ``kill -INT``; a terminal and the GUI signal its process group."""
    script = project / ".discopop" / "project" / "configs" / ("compile.sh" if step == "build" else "cfg/execute.sh")
    # in the run it is the test itself that waits for the script, which gets no signal here
    script.write_text(script.read_text().replace("sleep 0.", "sleep 30.0" if step == "build" else "sleep 1."))
    executor = _executor(project, kept_build_trees=kept_build_trees)
    log = project.parent / "log.txt"

    def interrupt() -> None:
        for _ in range(200):
            if log.read_text().count("start " + step) >= (2 if step == "build" else 1):
                break
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    thread = threading.Thread(target=interrupt)
    thread.start()
    started = time.time()
    with pytest.raises(KeyboardInterrupt):
        executor.run(Stage("s", jobs(JobKind.MEASURE)))
    thread.join()
    executor.close()
    assert time.time() - started < 20
    assert left_over(project) == (["cfg_par"] if kept_build_trees else [])
    if step == "build":
        intervals(project)  # all scripts ended

    # the executor can be used again: a search measures its best candidate after an interrupt
    script.write_text("#!/bin/bash\ncp main.c prog.out\n")
    assert [r.state for r in executor.run(Stage("s", jobs(JobKind.MEASURE)[:1]))] == ["valid"]


@pytest.mark.parametrize("kept_build_trees", [True, False])
def test_the_candidates_of_a_dead_worker_are_built_in_this_process(
    project: Path, caplog: pytest.LogCaptureFixture, kept_build_trees: bool
) -> None:
    script = project / ".discopop" / "project" / "configs" / "compile.sh"
    once = project.parent / "killed"
    # the worker is the parent or, with a shell in between, the grandparent of the script
    kill = f"""if (set -C; : > "{once}") 2>/dev/null; then
  for pid in $PPID $(ps -o ppid= -p $PPID); do grep -qa spawn_main /proc/$pid/cmdline && kill -9 $pid && exit 1; done
fi
cp main.c prog.out
"""
    script.write_text("#!/bin/bash\n" + kill)
    executor = _executor(project, kept_build_trees=kept_build_trees)
    results = executor.run(Stage("s", jobs(JobKind.MEASURE)))
    executor.close()
    assert [r.state for r in results] == ["valid"] * 5
    assert "ended unexpectedly" in caplog.text
    assert left_over(project) == (["cfg_par"] if kept_build_trees else [])


def test_a_worker_goes_on_incrementally_in_its_tree(project: Path) -> None:
    configs = project / ".discopop" / "project" / "configs"
    (configs / "compile_incremental.sh").write_text((configs / "compile.sh").read_text())
    (configs / "cfg" / "execute.sh").write_text('#!/bin/bash\necho "$(basename $PWD) $(cat prog.out)" >> ../../ran\n')
    executor = _executor(project, local_workers=2)
    executor.run(Stage("s", [Job((suggestion,), JobKind.MEASURE) for suggestion in (1, 2, 4, 5)]))
    executor.close()
    stored = json.loads((configs.parent / "execution_results.json").read_text())["cfg"]["execute.sh"]
    kinds = {entry["applied_suggestions"][0]: entry["build_kind"] for entry in stored["par_settings.json"]}
    assert kinds == {"1": "full", "2": "incremental", "4": "full", "5": "incremental"}
    ran = (project.parent / "ran").read_text().splitlines()
    assert sorted(ran) == ["cfg_par main 1", "cfg_par main 2", "cfg_par_w1 main 4", "cfg_par_w1 main 5"]
