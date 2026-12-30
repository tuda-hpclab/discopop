# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Searches that are killed and resumed, each time in a new process (run_file.py)."""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from discopop_library.Cluster.conftest import fake_ssh  # noqa: F401
from discopop_library.Cluster.settings import Cluster, save_cluster

SUGGESTIONS = (1, 2, 3, 4, 5)

# The tuner with a detection result of one do-all per suggestion, which would otherwise need the explorer.
_TUNER = """
from types import SimpleNamespace
from discopop_library.EmpiricalAutotuning import Autotuner, cluster_site, slurm_executor, slurm_site
from discopop_library.EmpiricalAutotuning.__main__ import main
from discopop_library.EmpiricalAutotuning.optimization.test_hotspot_guided_combination import (
    _detection_result, _FakePattern
)
Autotuner.load_detection_result = lambda _path: _detection_result([_FakePattern(i, i, 1, 3) for i in range(1, 6)])
# the waiting of a real cluster
slurm_site.POLL_SECONDS, slurm_site.QUERY_SECONDS, slurm_executor.GRACE_SECONDS = 0.05, 0.2, 0.5
for name in ("FIRST_POLL_SECONDS", "RUNNING_POLL_SECONDS", "WAITING_POLL_SECONDS", "LOGIN_POLL_SECONDS"):
    setattr(cluster_site, name, 0.05)
main()
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """One source file per suggestion. A run reports a time that only depends on the suggestions: 1 and 2 make it
    faster, 4 slower, 5 changes nothing and 3 does not build."""
    root = tmp_path / "proj"
    dot = root / ".discopop"
    configs = dot / "project" / "configs"
    (configs / "cfg").mkdir(parents=True)
    for directory in ("profiler", "explorer", "hotspot_detection"):
        (dot / directory).mkdir()
    for suggestion in SUGGESTIONS:
        source, patched = root / (str(suggestion) + ".c"), tmp_path / "patched"
        source.write_text("0\n")
        patched.write_text("1\n")
        diff = subprocess.run(["diff", "-Naru", str(source), str(patched)], stdout=subprocess.PIPE).stdout
        (dot / "patch_generator" / str(suggestion)).mkdir(parents=True)
        (dot / "patch_generator" / str(suggestion) / (str(suggestion) + ".patch")).write_bytes(diff)
    (dot / "FileMapping.txt").write_text("".join(f"{s}\t{root / (str(s) + '.c')}\n" for s in SUGGESTIONS))
    (dot / "line_mapping.json").write_text(json.dumps({str(s): {"1": 1} for s in SUGGESTIONS}))
    (dot / "hotspot_detection" / "Hotspots.json").write_text(json.dumps(_hotspots()))
    (configs / "compile.sh").write_text(
        "sleep 0.1; grep -q 1 3.c && exit 1; cat 1.c 2.c 4.c 5.c | tr '\\n' ' ' > prog\n"
    )
    (configs / "cfg" / "execute.sh").write_text(
        f"read a b c d < prog; echo run >> {tmp_path}/log.txt; sleep 0.1\n"
        'echo "time $((100 - 40 * a - 20 * b + 10 * c))"; echo done >> ' + f"{tmp_path}/log.txt\n"
    )
    for mode in ("par", "seq", "hd"):
        (configs / (mode + "_settings.json")).write_text(json.dumps({"CC": "cc", "CXX": "c++"}))
    return root


def _hotspots() -> Dict[str, Any]:
    region = {"lineNum": 1, "typ": "LOOP", "name": "", "hotness": "YES", "ratio": 1.0}
    regions = [
        {**region, "fid": s, "csid": s, "avr": 10.0 - s, "maxVal": 10.0 - s, "minVal": 10.0 - s} for s in SUGGESTIONS
    ]
    return {"code_regions": regions}


def _start(
    project: Path, *options: str, hash_seed: int = 0, directory: Optional[Path] = None, before: str = ""
) -> "subprocess.Popen[str]":
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(path for path in sys.path if path),
        "PYTHONHASHSEED": str(hash_seed),
    }
    return subprocess.Popen(
        [sys.executable, "-c", before + _TUNER, *options],
        cwd=directory or project / ".discopop",
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def _search(*options: str) -> List[str]:
    return ["-c", "cfg", "-t", "2", "-etr", "time ([0-9.]+)", *options]


def _entries(project: Path) -> List[Dict[str, Any]]:
    path = project / ".discopop" / "auto_tuner" / "run.jsonl"
    lines = path.read_text().splitlines(keepends=True) if path.exists() else []
    return [json.loads(line) for line in lines if line.endswith("\n")]


def _results(project: Path) -> int:
    return Counter(entry["entry"] for entry in _entries(project))["result"]


def _wait_for_results(project: Path, search: "subprocess.Popen[str]", count: int) -> None:
    while _results(project) < count and search.poll() is None:
        time.sleep(0.01)


def _outcome(project: Path) -> Any:
    directory = project / ".discopop" / "auto_tuner"
    results = json.loads((directory / "results.json").read_text())
    results["cfg"].pop("tuning_time_s", None)
    measurements = json.loads((directory / "measurements.json").read_text())
    events = [json.loads(line) for line in (directory / "progress.jsonl").read_text().splitlines()]
    stages = [(e["name"], e["jobs"]) for e in events if e["event"] == "stage_started"]
    # parallel builds end in any order
    return results, sorted(measurements, key=lambda entry: str(entry["suggestions"])), stages


def _log(project: Path) -> Counter[str]:
    return Counter((project.parent / "log.txt").read_text().split())


def _reset(project: Path) -> None:
    shutil.rmtree(project / ".discopop" / "auto_tuner")
    (project.parent / "log.txt").unlink()


def test_a_random_search_goes_on_with_its_own_random_numbers(project: Path) -> None:
    """It draws a new seed each time, so there is no other search to compare it with: a replay that took another way
    would end with an error."""
    search = _start(project, *_search("-A", "3"))
    for count in (2, 5):
        _wait_for_results(project, search, count)
        os.kill(search.pid, signal.SIGTERM)
        assert search.wait(60) in (143, -signal.SIGTERM)
        search = _start(project, "--resume", hash_seed=count)
    said = search.communicate(timeout=60)[0]
    assert search.returncode == 0, said
    entries = _entries(project)
    assert [entry["entry"] for entry in entries].count("run") == 1
    results = [(entry["stage"], entry["job"]) for entry in entries if entry["entry"] == "result"]
    assert len(results) == len(set(results)) > 6


def test_a_selection_is_run_with_other_numbers_of_threads(project: Path) -> None:
    """In the same build, and without an effect on the result: here, it is faster with every other number."""
    configs = project / ".discopop" / "project" / "configs"
    with (configs / "compile.sh").open("a") as compile_script:
        compile_script.write(f"echo build >> {project.parent}/log.txt\n")
    script = configs / "cfg" / "execute.sh"
    script.write_text(script.read_text().replace("(100 ", "(100 - (OMP_NUM_THREADS - 2) ** 2 "))
    options = ["-s", "1", "--skip-removal-pass", "--skip-validation", "--no-kept-build-trees"]
    for kept in (False, True):
        search = _start(project, *_search(*options[: 4 + (not kept)], "--scaling-threads", "1,5"))
        said = search.communicate(timeout=60)[0]
        assert search.returncode == 0, said
        assert _outcome(project)[0]["cfg"]["time"] == 60
        lines = (project / ".discopop" / "auto_tuner" / "progress.jsonl").read_text().splitlines()
        events = [json.loads(line) for line in lines]
        scaling = [(e["threads"], e["runtime"], e["valid"]) for e in events if e["event"] == "scaling"]
        assert scaling == [(1, 59, True), (5, 51, True)]
        assert [e["suggestions"] for e in events if e["event"] == "measurement"] == [[], [1]]
        if kept:
            # the sequential program and the selection
            assert _log(project)["build"] == 2
        _reset(project)

    refused = _start(project, *_search("--scaling-threads", "2"))
    assert "needs a selection" in refused.communicate(timeout=60)[0] and refused.returncode == 1


@pytest.mark.parametrize("count, killed", [(2, False), (3, False), (3, True), (4, False)])
def test_a_selection_is_compared_again_if_its_copies_are_gone(project: Path, count: int, killed: bool) -> None:
    """-s reads the hotspot results of two candidates from their copies."""
    comparator = project / ".discopop" / "bin" / "hotspot_comparator"
    comparator.parent.mkdir()
    comparator.write_text("#!/bin/bash\n[ -d $2 ] && [ -d $4 ] && echo [4]\n")
    comparator.chmod(0o755)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PATH", str(comparator.parent) + os.pathsep + os.environ["PATH"])
        search = _start(project, *_search("-s", "1,4"))
        _wait_for_results(project, search, count)
        if killed:
            os.killpg(search.pid, signal.SIGKILL)
        else:
            os.kill(search.pid, signal.SIGTERM)
        search.communicate(timeout=60)
        results = [entry["result"] for entry in _entries(project) if entry["entry"] == "result"]
        gone = [r for r in results if r["job"]["keep_tree"] and not os.path.isdir(r["root_path"])]
        # leaving usually deletes them, but not if the signal arrives when the search is about to do so itself
        assert not (killed and gone)
        resumed = _start(project, "--resume")
        said = resumed.communicate(timeout=60)[0]
    assert resumed.returncode == 0, said
    assert _outcome(project)[0]["cfg"]["applied_suggestions"] == ["1"]
    # complete copies are used, not measured again
    assert ("redo" in [entry["entry"] for entry in _entries(project)]) == bool(gone)
    assert _next_to(project) == ["proj_discopop_builds"]


@pytest.mark.parametrize(
    "options",
    [
        ["-A", "0"],
        ["-A", "0", "--local-workers", "2"],
        ["-A", "0", "--no-kept-build-trees"],
        ["-A", "1"],
        ["-A", "4"],
        ["-A", "5"],
        ["-A", "6"],
        ["-A", "7", "--time-budget", "100"],
    ],
    ids=" ".join,
)
def test_a_search_killed_several_times_ends_like_one_that_was_not(project: Path, options: List[str]) -> None:
    search = _start(project, *_search(*options))
    said = search.communicate(timeout=60)[0]
    assert search.returncode == 0, said
    expected, runs = _outcome(project), _log(project)
    total = _results(project)
    assert runs["run"] == runs["done"] > 1

    _reset(project)
    kills = 0
    search = _start(project, *_search(*options), hash_seed=1)
    for count in (1, 3, total - 1):
        _wait_for_results(project, search, count)
        if search.poll() is None:
            # in the middle of the next candidate
            time.sleep(0.05 * kills)
            if kills % 2:
                os.killpg(search.pid, signal.SIGKILL)
            else:
                os.kill(search.pid, signal.SIGTERM)
            said = search.communicate(timeout=60)[0]
            # -SIGTERM: a resumed tuner that had not started yet
            assert search.returncode in ((-signal.SIGKILL,) if kills % 2 else (143, -signal.SIGTERM)), said
            assert "_discopop_builds" in " ".join(_next_to(project)) or "--no-kept-build-trees" in options
            kills += 1
            search = _start(project, "--resume", hash_seed=kills + 1)
    said = search.communicate(timeout=60)[0]
    assert search.returncode == 0, said
    assert kills == 3
    assert _outcome(project) == expected
    # only what was running when it was killed was started again
    repeated = _log(project)
    assert runs["done"] <= repeated["done"] <= runs["done"] + kills
    assert _entries(project)[-1] == {"entry": "end", "reason": "finished"}
    assert [name for name in _next_to(project) if name != "proj_discopop_builds"] == []


def _next_to(project: Path) -> List[str]:
    return sorted(p.name for p in project.parent.iterdir() if p.is_dir() and p != project)


def _left_search(project: Path, *options: str) -> None:
    search = _start(project, *_search("-A", "0", *options))
    _wait_for_results(project, search, 2)
    os.kill(search.pid, signal.SIGTERM)
    assert search.wait(60) == 143


def test_a_new_search_does_not_replace_an_unfinished_one(project: Path) -> None:
    _left_search(project, "--no-kept-build-trees")
    before = _entries(project)
    second = _start(project, *_search("-A", "0"))
    assert "--discard-unfinished" in second.communicate(timeout=60)[0]
    assert second.returncode == 1
    assert _entries(project) == before

    # a leftover of a tuner that could not clean up
    copy_id = max(entry["id"] for entry in before if entry["entry"] == "copy")
    (project.parent / ("cfg_par_settings.json_proj_" + str(copy_id))).mkdir()
    assert _start(project, "--discard-unfinished").wait(60) == 0
    assert _next_to(project) == []
    assert "no unfinished search" in _start(project, "--resume").communicate(timeout=60)[0]
    assert _start(project, *_search("-A", "0")).wait(60) == 0


@pytest.mark.parametrize(
    "path, name",
    [
        ("5.c", "the source files"),
        (".discopop/patch_generator/5/5.patch", "the patches"),
        (".discopop/project/configs/cfg/execute.sh", "execute.sh"),
        (".discopop/hotspot_detection/Hotspots.json", "the hotspot detection"),
    ],
)
def test_a_changed_input_is_named(project: Path, path: str, name: str) -> None:
    _left_search(project)
    (project / path).write_text((project / path).read_text() + "\n")
    before = _entries(project)
    search = _start(project, "--resume")
    assert name in search.communicate(timeout=60)[0]
    assert search.returncode == 1
    assert _entries(project) == before


def test_a_running_search_cannot_be_resumed(project: Path) -> None:
    first = _start(project, *_search("-A", "0"))
    _wait_for_results(project, first, 1)
    assert "is running" in _start(project, "--resume").communicate(timeout=60)[0]
    assert first.wait(60) == 0


def test_a_stopped_search_keeps_its_way_to_the_result(project: Path) -> None:
    """Stopped by the user, then left while the best combination is measured."""
    execute = project / ".discopop" / "project" / "configs" / "cfg" / "execute.sh"
    execute.write_text(execute.read_text().replace("sleep 0.1", "sleep 0.5"))
    search = _start(project, *_search("-A", "0"))
    _wait_for_results(project, search, 3)
    os.killpg(search.pid, signal.SIGINT)
    while not any(entry.get("name") == "Best combination" for entry in _entries(project)):
        assert search.poll() is None
        time.sleep(0.01)
    os.kill(search.pid, signal.SIGTERM)
    assert search.wait(60) == 143
    assert "interrupt" in [entry["entry"] for entry in _entries(project)]

    resumed = _start(project, "--resume")
    said = resumed.communicate(timeout=60)[0]
    assert resumed.returncode == 0, said
    assert _results(project) == 4
    assert _outcome(project)[0]["cfg"]["applied_suggestions"] == ["1"]


def test_a_line_cut_off_by_a_crash_is_ignored(project: Path) -> None:
    _left_search(project)
    path = project / ".discopop" / "auto_tuner" / "run.jsonl"
    before = path.read_bytes()
    path.write_bytes(before + b'{"entry": "result", "sta')
    resumed = _start(project, "--resume")
    said = resumed.communicate(timeout=60)[0]
    assert resumed.returncode == 0, said
    assert path.read_bytes().startswith(before + b"{")


@pytest.mark.parametrize("name", ["results.json", "measurements.json"])
def test_a_tuner_killed_while_it_writes_a_result_file_can_be_resumed(project: Path, name: str) -> None:
    killed = f"""
import os, signal
replace = os.replace
def killing(source, target):
    if os.path.basename(target) == "{name}":
        os.kill(os.getpid(), signal.SIGKILL)
    replace(source, target)
os.replace = killing
"""
    path = project / ".discopop" / "auto_tuner" / name
    path.parent.mkdir(exist_ok=True)
    earlier = {"other": {"speedup": 2.0}}
    path.write_text(json.dumps(earlier))
    search = _start(project, *_search("-A", "0"), before=killed)
    said = search.communicate(timeout=60)[0]
    assert search.returncode == -signal.SIGKILL, said
    assert json.loads(path.read_text()) == earlier
    resumed = _start(project, "--resume")
    said = resumed.communicate(timeout=60)[0]
    assert resumed.returncode == 0, said
    results = _outcome(project)[0]
    assert results["cfg"]["applied_suggestions"] == ["1"]
    assert name != "results.json" or results["other"] == earlier["other"]


def test_an_unfinished_search_does_not_disturb_a_check_of_patches(project: Path) -> None:
    _left_search(project)
    before = _entries(project)
    assert _start(project, "-c", "cfg", "-t", "2", "--compile-only").wait(60) == 0
    assert _entries(project) == before


@pytest.mark.parametrize("number, unfinished", [(signal.SIGTERM, True), (signal.SIGINT, False)])
def test_a_closed_gui_leaves_or_ends_the_search_as_chosen(project: Path, number: int, unfinished: bool) -> None:
    """Every print fails soon after the signal."""
    search = _start(project, *_search("-A", "0"))
    _wait_for_results(project, search, 2)
    if number == signal.SIGINT:
        os.killpg(search.pid, number)
    else:
        os.kill(search.pid, number)
    assert search.stdout is not None
    search.stdout.close()
    search.wait(60)
    assert (_entries(project)[-1]["entry"] != "end") == unfinished
    if unfinished:
        resumed = _start(project, "--resume")
        said = resumed.communicate(timeout=60)[0]
        assert resumed.returncode == 0, said


# a Ctrl-C while a result is recorded, or between two stages, where it is held back, and then every print fails
_STOPPED = """
import os, signal
from discopop_library.EmpiricalAutotuning.run_file import RunFile
def stop():
    reader, writer = os.pipe()
    os.close(reader)
    os.dup2(writer, 1)
    os.kill(os.getpid(), signal.SIGINT)
result, enter_stage = RunFile.result, RunFile.enter_stage
def stopping_result(self, *arguments):
    result(self, *arguments)
    if self.result_count == 2:
        stop()
def stopping_enter_stage(self, number, *arguments):
    if number == 2:
        stop()
    return enter_stage(self, number, *arguments)
"""
_STOPPED_IN_RESULT = _STOPPED + "RunFile.result = stopping_result\n"
_STOPPED_BETWEEN_STAGES = _STOPPED + "RunFile.enter_stage = stopping_enter_stage\n"


@pytest.mark.parametrize("before", [_STOPPED_IN_RESULT, _STOPPED_BETWEEN_STAGES], ids=["result", "between"])
def test_a_stop_that_was_held_back_counts_if_the_gui_is_gone(project: Path, before: str) -> None:
    search = _start(project, *_search("-A", "0"), before=before)
    search.wait(60)
    assert _entries(project)[-1] == {"entry": "end", "reason": "finished"}


@pytest.mark.parametrize("options", [["-A", "0"], ["-A", "3"], ["-A", "4"], ["-A", "5"]], ids=" ".join)
def test_a_stopped_search_measures_nothing_more_without_a_gui(project: Path, options: List[str]) -> None:
    """Its result is the best of what it measured."""
    search = _start(project, *_search(*options), before=_STOPPED_IN_RESULT.replace("== 2", "== 4"))
    search.wait(60)
    assert _entries(project)[-1] == {"entry": "end", "reason": "finished"}
    measured = [entry["result"] for entry in _entries(project) if entry["entry"] == "result"]
    assert len(measured) == 4
    best = min(
        (r["execution"]["runtime"], r["job"]["suggestions"])
        for r in measured
        if r["job"]["suggestions"] and r["execution"]["result_valid"]
    )
    result = _outcome(project)[0]["cfg"]
    assert (result["time"], result["applied_suggestions"]) == (best[0], [str(s) for s in best[1]])


@pytest.mark.parametrize("options", [["-A", "0"], ["-A", "3"], ["-A", "4"]], ids=" ".join)
def test_a_stop_during_the_replay_keeps_what_is_recorded(project: Path, options: List[str]) -> None:
    search = _start(project, *_search(*options))
    _wait_for_results(project, search, 4)
    os.kill(search.pid, signal.SIGTERM)
    assert search.wait(60) == 143
    recorded = _results(project)
    resumed = _start(project, "--resume")
    assert resumed.stdout is not None
    said = ""
    while '"event": "stage_started"' not in said:  # the replay of the first stage
        said = resumed.stdout.readline()
    os.killpg(resumed.pid, signal.SIGINT)
    said = resumed.communicate(timeout=60)[0]
    assert resumed.returncode == 0, said
    results, measurements, _ = _outcome(project)
    if options != ["-A", "3"]:  # which lists only its result there
        # and the best combination, if it was not stopped as well
        assert recorded <= len(measurements) <= recorded + 1
    assert "1" in results["cfg"]["applied_suggestions"]


def test_directories_that_are_not_of_the_search_are_kept(project: Path) -> None:
    """E.g. the copies of an earlier one with --skip-cleanup, whose ids start at 1 as well."""
    foreign = [project.parent / f"cfg_par_settings.json_proj_{number}" for number in range(1, 12)]
    for directory in foreign:
        directory.mkdir()
    _left_search(project, "--local-workers", "2")
    assert _start(project, "--resume").wait(60) == 0
    _reset(project)
    _left_search(project, "--local-workers", "2")
    assert _start(project, "--discard-unfinished").wait(60) == 0
    assert all(directory.is_dir() for directory in foreign)


def test_the_current_directory_can_be_the_project(project: Path) -> None:
    """What the tuner writes there must not count as a changed source."""
    options = [*_search("-A", "0"), "--dot-dp-path", str(project / ".discopop")]
    search = _start(project, *options, directory=project)
    _wait_for_results(project, search, 2)
    os.kill(search.pid, signal.SIGTERM)
    assert search.wait(60) == 143
    resumed = _start(project, "--resume", *options[-2:], directory=project)
    said = resumed.communicate(timeout=60)[0]
    assert resumed.returncode == 0, said


# ── Slurm jobs ────────────────────────────────────────────────────────────────


@pytest.fixture(params=["slurm", "cluster"])
def place(request: pytest.FixtureRequest, tmp_path: Path, fake_ssh: Path, fake_slurm: Path) -> List[str]:  # noqa: F811
    """The options for a search with Slurm jobs, submitted here or on a login node."""
    if request.param == "slurm":
        return ["--executor", "slurm", "--max-packages", "2"]
    save_cluster(Cluster("lab", "me@login", str(tmp_path / "base"), python="cluster_python", setup="export SETUP=1"))
    return ["--executor", "cluster", "--confirm-transfer", "--max-packages", "2"]


def _submitted(project: Path) -> int:
    return Counter(entry["entry"] for entry in _entries(project))["submitted"]


def _all_ended(fake_slurm: Path) -> bool:
    queues = [job / "queue" for job in fake_slurm.glob("job_*")]
    return all(queue.exists() and not queue.read_text() for queue in queues)


def _nothing_left(project: Path) -> bool:
    exchanged = [*project.glob(".discopop/project/builds/slurm/*"), *project.parent.glob("base/*/exchange/*")]
    copies = [name for name in _next_to(project) if name.startswith("cfg_")]
    return exchanged == [] and copies == [] and list(project.parent.glob("base/*/cfg_*")) == []


@pytest.mark.parametrize("options", [["-A", "0"], ["-A", "0", "--no-shared-builds"], ["-A", "5"]], ids=" ".join)
def test_slurm_jobs_are_picked_up(project: Path, place: List[str], fake_slurm: Path, options: List[str]) -> None:
    """The tuner is killed again and again, whatever it is doing. Nothing is built or run twice."""
    if place[1] == "cluster" and options == ["-A", "5"]:
        pytest.skip("its many small stages take more than a minute with the login node")
    command = _search(*options, *place)
    search = _start(project, *command)
    said = search.communicate(timeout=100)[0]
    assert search.returncode == 0, said
    expected, runs, jobs = _outcome(project), _log(project), len(list(fake_slurm.glob("job_*")))
    assert _nothing_left(project)

    _reset(project)
    kills = 0
    # to log in and to look at the working copy takes a while each time
    step = 5 if "cluster" in place else 2
    search = _start(project, *command)
    while search.poll() is None:
        # some entries later, but in most cases not when one was just written
        seen = len(_entries(project))
        while len(_entries(project)) < max(seen, 4) + step + kills % 3 and search.poll() is None:
            time.sleep(0.01)
        time.sleep(0.07 * (kills % 4))
        # a tuner killed during sbatch does not know the job (on a cluster, the login node notes it)
        entries = Counter(entry["entry"] for entry in _entries(project))
        submitting = place[1] == "slurm" and entries["phase"] > entries["submitted"]
        if search.poll() is None:
            os.kill(search.pid, signal.SIGKILL if kills % 2 and not submitting else signal.SIGTERM)
            said = search.communicate(timeout=60)[0]
            if _entries(project)[-1]["entry"] == "end":
                break  # it had finished
            assert search.returncode in (143, -signal.SIGTERM, -signal.SIGKILL), said
            kills += 1
            said = ""
            search = _start(project, "--resume", hash_seed=kills)
    assert _entries(project)[-1] == {"entry": "end", "reason": "finished"}, said or search.communicate()[0]
    assert kills > 2
    assert _outcome(project) == expected
    assert _log(project) == runs
    assert len(list(fake_slurm.glob("job_*"))) == 2 * jobs
    assert _nothing_left(project)


def test_what_was_submitted_goes_on_without_the_tuner(project: Path, place: List[str], fake_slurm: Path) -> None:
    search = _start(project, *_search("-A", "0", *place))
    while _submitted(project) < 4:  # the reference and the candidates, builds and runs each
        assert search.poll() is None
        time.sleep(0.01)
    os.kill(search.pid, signal.SIGTERM)
    assert search.wait(60) == 143
    assert not list(fake_slurm.glob("job_*/cancelled"))
    deadline = time.time() + 30
    while _log(project)["done"] < 5 and time.time() < deadline:
        time.sleep(0.05)
    assert _log(project)["done"] == 5  # suggestion 3 does not build


def test_slurm_jobs_are_cancelled_by_a_stop_that_was_held_back(
    project: Path, place: List[str], fake_slurm: Path
) -> None:
    """The GUI is gone, so nobody else would cancel them."""
    search = _start(project, *_search("-A", "0", *place), before=_STOPPED_IN_RESULT)
    search.wait(60)
    assert _entries(project)[-1] == {"entry": "end", "reason": "finished"}
    assert _submitted(project) == 4  # nothing for the best combination
    assert _all_ended(fake_slurm) and list(fake_slurm.glob("job_*/cancelled"))
    assert _nothing_left(project)


def test_a_stopped_search_does_not_wait_in_the_queue_without_a_gui(
    project: Path, place: List[str], fake_slurm: Path
) -> None:
    """The GUI goes when the best combination was submitted already."""
    closed_later = _STOPPED + """
def stopping_result(self, *arguments):
    result(self, *arguments)
    if self.result_count == 4:  # one of them does not build
        os.kill(os.getpid(), signal.SIGINT)
was_submitted = RunFile.was_submitted
def closing(self, phase):
    was_submitted(self, phase)
    if phase == "stage_3_run":
        reader, writer = os.pipe()
        os.close(reader)
        os.dup2(writer, 1)
submitting = RunFile.submitting
def pending(self, number, phase):
    submitting(self, number, phase)
    if number == 3:
        open(os.environ["FAKE_SLURM"] + "/pending", "w").close()
RunFile.result, RunFile.was_submitted, RunFile.submitting = stopping_result, closing, pending
"""
    search = _start(project, *_search("-A", "0", *place, "--max-packages", "1"), before=closed_later)
    search.wait(60)
    assert _entries(project)[-1] == {"entry": "end", "reason": "finished"}
    assert _submitted(project) == 6 and _all_ended(fake_slurm)
    assert _outcome(project)[0]["cfg"]["applied_suggestions"] == ["1"]
    assert _nothing_left(project)


def test_slurm_jobs_of_a_discarded_search_are_cancelled(project: Path, place: List[str], fake_slurm: Path) -> None:
    (fake_slurm / "pending").touch()
    search = _start(project, *_search("-A", "0", *place))
    while _submitted(project) < 2:
        assert search.poll() is None
        time.sleep(0.01)
    os.kill(search.pid, signal.SIGTERM)
    assert search.wait(60) == 143
    # without a result, but the jobs wait in the queue already
    assert "unfinished search" in _start(project, *_search("-A", "0", *place)).communicate(timeout=60)[0]
    discard = _start(project, "--discard-unfinished")
    said = discard.communicate(timeout=60)[0]
    assert discard.returncode == 0, said
    assert len(list(fake_slurm.glob("job_*/cancelled"))) == 2
    assert _nothing_left(project)


def test_candidates_are_submitted_again_if_the_exchanged_files_are_gone(
    project: Path, place: List[str], fake_slurm: Path
) -> None:
    """Clusters delete old files from their scratch directories."""
    search = _start(project, *_search("-A", "0", *place))
    while _submitted(project) < 4:
        assert search.poll() is None
        time.sleep(0.01)
    os.kill(search.pid, signal.SIGTERM)
    assert search.wait(60) == 143
    before = _results(project)
    while not _all_ended(fake_slurm):
        time.sleep(0.05)
    for directory in [*project.glob(".discopop/project/builds/slurm/*"), *project.parent.glob("base/*")]:
        shutil.rmtree(directory)
    resumed = _start(project, "--resume")
    said = resumed.communicate(timeout=100)[0]
    assert resumed.returncode == 0, said
    assert _results(project) == 7 and before < 6
    assert _outcome(project)[0]["cfg"]["applied_suggestions"] == ["1"]


def test_a_refused_job_can_be_corrected_and_resumed(project: Path, place: List[str], fake_slurm: Path) -> None:
    search = _start(project, *_search("-A", "4", *place))
    _wait_for_results(project, search, 2)
    (fake_slurm / "refuse").touch()
    said = search.communicate(timeout=100)[0]
    assert search.returncode == 1 and "--resume" in said, said
    before = _results(project)
    (fake_slurm / "refuse").unlink()
    resumed = _start(project, "--resume")
    said = resumed.communicate(timeout=100)[0]
    assert resumed.returncode == 0, said
    assert _results(project) > before


def test_missing_candidates_that_were_submitted_again_are_picked_up(
    project: Path, place: List[str], fake_slurm: Path
) -> None:
    """The second submission has only some of the jobs of the stage, none of them at its place in the stage."""
    search = _start(project, *_search("-A", "0", *place))
    expected = search.communicate(timeout=100)[0] and _outcome(project)
    # as if only the results 0 and 2 (does not build) of the second stage had arrived, and its files were gone
    path = project / ".discopop" / "auto_tuner" / "run.jsonl"
    entries = [entry for entry in _entries(project) if entry.get("stage") != 3 and entry["entry"] != "end"]
    names = {name for entry in entries if entry.get("stage") == 2 and (name := entry.get("name", "")).startswith("st")}
    kept = [
        entry
        for entry in entries
        if not (entry["entry"] == "result" and entry["stage"] == 2 and entry["job"] not in (0, 2))
        and not (entry["entry"] == "stored" and entry["name"] in names)
    ]
    path.write_text("".join(json.dumps(entry) + "\n" for entry in kept))
    (project.parent / "log.txt").write_text("")

    submitted = _submitted(project)
    resumed = _start(project, "--resume")
    while _submitted(project) < submitted + 2:
        assert resumed.poll() is None
        time.sleep(0.01)
    os.kill(resumed.pid, signal.SIGTERM)
    assert resumed.wait(60) == 143
    assert not any(entry["entry"] == "result" for entry in _entries(project)[len(kept) :])

    resumed = _start(project, "--resume")
    said = resumed.communicate(timeout=100)[0]
    assert resumed.returncode == 0, said
    assert _outcome(project) == expected
    # suggestions 2, 4 and 5, and the best combination
    assert _log(project)["run"] == 4
    assert _nothing_left(project)


def test_a_job_with_an_unknown_fate_does_not_disturb_its_successor(
    project: Path, place: List[str], fake_slurm: Path
) -> None:
    """sbatch submits the job but reports a timeout."""
    (fake_slurm / "lose_answer").touch()
    (fake_slurm / "pending").touch()
    search = _start(project, *_search("-A", "0", *place))
    said = search.communicate(timeout=60)[0]
    assert search.returncode == 1 and "not known whether" in said, said
    resumed = _start(project, "--resume")
    while _submitted(project) < 1:
        assert resumed.poll() is None
        time.sleep(0.01)
    (fake_slurm / "pending").unlink()
    said = resumed.communicate(timeout=100)[0]
    assert resumed.returncode == 0, said
    # reference, five candidates, of which one does not build, and the best combination
    assert _log(project)["run"] == 6
    assert len(_outcome(project)[1]) == 6
