# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, List

import pytest

from discopop_library.Cluster.conftest import fake_ssh  # noqa: F401
from discopop_library.Cluster.connection import Connection
from discopop_library.Cluster.project import RemoteProject
from discopop_library.Cluster.settings import DELETE_ALL, KEEP_PROJECT, Cluster, ClusterError, save_cluster
from discopop_library.EmpiricalAutotuning import cluster_site, slurm_executor
from discopop_library.EmpiricalAutotuning.__main__ import parse_args
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.cluster_site import ClusterSite
from discopop_library.EmpiricalAutotuning.executor import Job, JobKind, JobResult, Stage
from discopop_library.EmpiricalAutotuning.slurm import SlurmError
from discopop_library.EmpiricalAutotuning.slurm_executor import SlurmExecutor
from discopop_library.EmpiricalAutotuning.testing import SUGGESTIONS, intervals, jobs


@pytest.fixture
def cluster(tmp_path: Path, fake_ssh: Path, fake_slurm: Path, monkeypatch: pytest.MonkeyPatch) -> Cluster:  # noqa: F811
    """A login node with Slurm, both on this computer."""
    cluster = Cluster("lab", "me@login", str(tmp_path / "base"), python="cluster_python", setup="export SETUP=1")
    save_cluster(cluster)
    for name in ("FIRST_POLL_SECONDS", "RUNNING_POLL_SECONDS", "WAITING_POLL_SECONDS", "LOGIN_POLL_SECONDS"):
        monkeypatch.setattr(cluster_site, name, 0.05)
    monkeypatch.setattr(cluster_site, "_PAUSE_SECONDS", 0.05)
    monkeypatch.setattr("builtins.input", lambda _question: "y")
    return cluster


def _executor(project: Path, cluster: Cluster, **overrides: Any) -> SlurmExecutor:
    values = dict(
        log_level="WARNING",
        write_log=False,
        dot_dp_path=str(project / ".discopop"),
        skip_cleanup=False,
        sanitize=False,
        configuration="cfg",
        suggestions=None,
        allow_plots=False,
        thread_count=1,
        executor="cluster",
        cluster="lab",
        max_packages=2,
    )
    arguments = AutotunerArguments(**{**values, **overrides})
    ids = iter(range(1, 100))
    return SlurmExecutor(arguments, lambda: next(ids), ClusterSite(arguments, cluster))


def _run(executor: SlurmExecutor) -> List[JobResult]:
    try:
        return executor.run(Stage("s", jobs(JobKind.MEASURE)))
    finally:
        executor.close()


def _remote(project: Path, cluster: Cluster) -> RemoteProject:
    return RemoteProject(Connection(cluster), str(project))


def _submissions(fake_slurm: Path) -> int:
    return len(list(fake_slurm.glob("job_*")))


def _when(condition: Callable[[], bool], action: Callable[[], None]) -> threading.Thread:
    def wait() -> None:
        deadline = time.time() + 20
        while not condition() and time.time() < deadline:
            time.sleep(0.01)
        action()

    thread = threading.Thread(target=wait)
    thread.start()
    return thread


@pytest.mark.parametrize("shared_builds", [True, False])
def test_candidates_are_built_and_run_on_the_cluster(project: Path, cluster: Cluster, shared_builds: bool) -> None:
    results = _run(_executor(project, cluster, shared_builds=shared_builds))
    assert [result.job.suggestions for result in results] == [(suggestion,) for suggestion in SUGGESTIONS]
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]

    # the times are kept apart from those of this computer
    settings = project / ".discopop" / "project"
    stored = json.loads((settings / "clusters" / "lab" / "execution_results.json").read_text())["cfg"]
    assert len(stored["execute.sh"]["par_settings.json"]) == 4
    assert not (settings / "execution_results.json").exists()

    # nothing was built here, and only the working copy and its builds are left there
    assert {path.name for path in project.parent.iterdir() if path.name.startswith("proj")} == {"proj"}
    root = Path(_remote(project, cluster).root)
    kept = {"owner.json", "project"} | (set() if shared_builds else {"project_discopop_builds"})
    assert {path.name for path in root.iterdir()} - {"exchange"} == kept
    assert not (root / "exchange").exists() or not list((root / "exchange").iterdir())


@pytest.mark.parametrize("event", ["drop", "lose_answer"])
def test_a_search_goes_on_after_a_new_login(
    project: Path, cluster: Cluster, fake_ssh: Path, fake_slurm: Path, event: str, capsys: Any  # noqa: F811
) -> None:
    """``lose_answer``: the request to submit was carried out, but its answer did not arrive."""
    executor = _executor(project, cluster)
    if event == "lose_answer":
        (fake_ssh / event).touch()
        losing = None
    else:
        losing = _when(lambda: _submissions(fake_slurm) == 1, (fake_ssh / event).touch)
    login = _when(lambda: not (fake_ssh / "connected").exists(), Connection(cluster).login)
    results = _run(executor)
    login.join()
    if losing is not None:
        losing.join()
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]
    # one array builds, one runs
    assert _submissions(fake_slurm) == 2
    printed = capsys.readouterr().out
    assert "discopop_cluster login lab" in printed and "Connected to lab again" in printed


def test_the_build_trees_serve_the_next_search(project: Path, cluster: Cluster) -> None:
    def search() -> int:
        executor = _executor(project, cluster, shared_builds=False, max_packages=1)
        try:
            assert executor.run(Stage("s", [Job((5,), JobKind.MEASURE)]))[0].state == "valid"
        finally:
            executor.close()
        return [step for step, _, _ in intervals(project)].count("build")

    assert (search(), search()) == (1, 1)


def test_nothing_is_lost_if_a_copy_cannot_be_deleted(
    project: Path, cluster: Cluster, fake_ssh: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The copy of the candidate that does not build is deleted while the others are still worked on."""
    delete_copy = ClusterSite.delete_copy
    logins = []

    def losing(site: ClusterSite, *arguments: Any) -> None:
        (fake_ssh / "connected").unlink()
        delete_copy(site, *arguments)
        logins.append(_when(lambda: True, Connection(cluster).login))

    monkeypatch.setattr(ClusterSite, "delete_copy", losing)
    results = _run(_executor(project, cluster))
    assert [result.state for result in results].count("valid") == 4 and len(logins) == 1
    results_file = project / ".discopop" / "project" / "clusters" / "lab" / "execution_results.json"
    assert len(json.loads(results_file.read_text())["cfg"]["execute.sh"]["par_settings.json"]) == 4
    assert not [path for path in Path(_remote(project, cluster).root).iterdir() if path.name.startswith("cfg")]


def test_the_logs_of_lost_jobs_are_fetched(project: Path, cluster: Cluster, monkeypatch: pytest.MonkeyPatch) -> None:
    # too little memory, for example
    header = "echo 'the reason'; exit 1"
    executor = _executor(project, cluster, slurm_header=header)
    monkeypatch.setattr(slurm_executor, "GRACE_SECONDS", 0.5)
    assert all(result.lost for result in _run(executor))
    (logs,) = (project / ".discopop" / "project" / "builds" / "slurm").iterdir()
    assert all("the reason" in path.read_text() for path in logs.iterdir())


def test_the_preparation_goes_on_after_a_new_login(
    project: Path, cluster: Cluster, fake_ssh: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    sync = RemoteProject.sync
    (fake_ssh / "drop_later").touch()

    def losing(remote: RemoteProject) -> None:
        if (fake_ssh / "drop_later").exists():
            (fake_ssh / "drop_later").rename(fake_ssh / "drop")
        sync(remote)

    monkeypatch.setattr(RemoteProject, "sync", losing)
    login = _when(
        lambda: not (fake_ssh / "drop_later").exists() and not (fake_ssh / "connected").exists(),
        Connection(cluster).login,
    )
    executor = _executor(project, cluster)
    login.join()
    assert (fake_ssh / "log").read_text().count("login") == 2
    assert [result.state for result in _run(executor)].count("valid") == 4


def test_what_an_abandoned_search_left_is_removed_by_the_next(
    project: Path, cluster: Cluster, fake_ssh: Path, fake_slurm: Path, capsys: Any  # noqa: F811
) -> None:
    (fake_slurm / "pending").touch()
    executor = _executor(project, cluster)

    def interrupted() -> None:
        raise KeyboardInterrupt

    def pause(_phase: object) -> None:
        # no connection when the user presses Ctrl-C
        (fake_ssh / "connected").unlink()
        interrupted()

    executor._site.poll = pause  # type: ignore[assignment, method-assign]
    with pytest.raises(KeyboardInterrupt):
        _run(executor)
    root = Path(_remote(project, cluster).root)
    # nor does it wait for a login to measure the best combination
    with pytest.raises(KeyboardInterrupt):
        executor.run(Stage("Best combination", [Job((1,), JobKind.MEASURE)]))
    assert list((root / "exchange").glob("*/*/submitted")) and not list(fake_slurm.glob("job_*/cancelled"))

    executor = _executor(project, cluster)
    (fake_slurm / "pending").unlink()
    printed = capsys.readouterr().out
    assert "Cancelled the Slurm job 101 of an earlier search" in printed
    # the runs before the builds they wait for
    assert (fake_slurm / "cancels").read_text().split() == ["101", "100"]
    assert not (root / "exchange").exists()
    assert len(_run(executor)) == len(SUGGESTIONS)


def test_stop_cancels_the_runs_and_then_the_builds(project: Path, cluster: Cluster, fake_slurm: Path) -> None:
    (fake_slurm / "pending").touch()
    interrupt = _when(lambda: _submissions(fake_slurm) == 2, lambda: os.kill(os.getpid(), signal.SIGINT))
    with pytest.raises(KeyboardInterrupt):
        _run(_executor(project, cluster))
    interrupt.join()
    assert (fake_slurm / "cancels").read_text().split() == ["101", "100"]


def test_a_cluster_that_takes_no_dependent_job_gets_the_runs_later(
    project: Path, cluster: Cluster, fake_slurm: Path
) -> None:
    (fake_slurm / "refuse_dependency").touch()
    results = _run(_executor(project, cluster))
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]
    assert _submissions(fake_slurm) == 2


def test_a_refused_job_is_an_error_at_once(project: Path, cluster: Cluster, fake_slurm: Path) -> None:
    (fake_slurm / "refuse").touch()
    started = time.time()
    with pytest.raises(SlurmError, match="(?s)Invalid partition.*clusters/lab/header.sh"):
        _run(_executor(project, cluster))
    assert time.time() - started < 30


@pytest.mark.parametrize("cleanup", [KEEP_PROJECT, DELETE_ALL])
def test_the_clean_up_after_a_search(project: Path, cluster: Cluster, cleanup: str) -> None:
    _run(_executor(project, replace(cluster, cleanup=cleanup), shared_builds=False))
    remote = _remote(project, cluster)
    assert Path(remote.project).exists() == (cleanup == KEEP_PROJECT)
    assert not Path(remote.project + "_discopop_builds").exists()


def test_a_project_is_used_by_one_search_at_a_time(project: Path, cluster: Cluster) -> None:
    executor = _executor(project, cluster)
    with pytest.raises(ClusterError, match="Another search"):
        _executor(project, cluster)
    executor.close()
    _executor(project, cluster).close()


def _parse(monkeypatch: pytest.MonkeyPatch, project: Path, *options: str) -> AutotunerArguments:
    command = ["tuner", "-c", "cfg", "--dot-dp-path", str(project / ".discopop"), "--executor", "cluster", *options]
    monkeypatch.setattr(sys, "argv", command)
    return parse_args()


def test_the_command_line(project: Path, cluster: Cluster, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    header = Path.home() / ".discopop_config" / "clusters" / "lab" / "header.sh"
    header.write_text("#SBATCH -A p001\n#SBATCH -o ~/logs/%A_%a.txt\n")
    arguments = _parse(monkeypatch, project, "-t", "8", "-s", "1", "--cluster-cleanup", "all")
    assert arguments.cluster == "lab" and arguments.skip_removal_pass and arguments.cluster_cleanup == "all"

    for options, problem in (
        ([], "-t"),
        (["-t", "8", "--cluster", "other"], "no cluster other"),
        (["-t", "8", "--time-budget", "5"], "--time-budget"),
        (["-t", "8", "--skip-cleanup"], "--skip-cleanup"),
    ):
        with pytest.raises(SystemExit) as ended:
            _parse(monkeypatch, project, *options)
        assert ended.value.code == 1 and problem in capsys.readouterr().out

    # without a connection; the home directory is that of the cluster
    with pytest.raises(SystemExit) as ended:
        _parse(monkeypatch, project, "-t", "8", "--print-slurm-job")
    printed = capsys.readouterr().out
    assert ended.value.code == 0 and "#SBATCH --account=p001" in printed and "export SETUP=1" in printed
    assert "=~/logs/%A_%a.txt" in printed
