# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Stages executed by Slurm jobs (slurm_executor.py), with stand-ins for its commands (fake_slurm.py)."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from discopop_library.EmpiricalAutotuning import slurm, slurm_site
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.executor import Job, JobKind, JobResult, Stage, configuration_of
from discopop_library.EmpiricalAutotuning.__main__ import parse_args
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.package import NodeResult, Package, Work
from discopop_library.EmpiricalAutotuning.slurm_executor import SlurmExecutor, division_of
from discopop_library.EmpiricalAutotuning.slurm_header import SlurmHeader, project_header_directory, save_header
from discopop_library.EmpiricalAutotuning.slurm_site import LocalSite, Phase
from discopop_library.EmpiricalAutotuning.testing import SUGGESTIONS, intervals, jobs, left_over, overlaps


@pytest.fixture(autouse=True)
def cluster(fake_slurm: Path) -> Path:
    return fake_slurm


def _executor(project: Path, **overrides: Any) -> SlurmExecutor:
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
        executor="slurm",
        max_packages=2,
        slurm_options="-p main",
    )
    values.update(overrides)
    ids = iter(range(1, 100))
    return SlurmExecutor(AutotunerArguments(**values), lambda: next(ids))


def _run(executor: SlurmExecutor, stage: Stage) -> List[JobResult]:
    try:
        return executor.run(stage)
    finally:
        executor.close()


def _calls(cluster: Path) -> List[List[str]]:
    return [json.loads(line) for line in (cluster / "calls.jsonl").read_text().splitlines()]


def _nothing_left(project: Path) -> bool:
    exchange = project / ".discopop" / "project" / "builds" / "slurm"
    return not left_over(project) and not (exchange.is_dir() and list(exchange.iterdir()))


def test_the_two_ways_to_divide_a_stage(project: Path) -> None:
    arguments = _executor(project, max_packages=4)._arguments
    assert division_of(arguments, 6) == ([[0], [1, 2], [3], [4, 5]], 4)
    arguments.jobs_per_package = 2
    packages, parallel = division_of(arguments, 11)
    assert max(len(package) for package in packages) == 2 and len(packages) == 6 and parallel == 4
    arguments.max_parallel = 0
    assert division_of(arguments, 11)[1] == 6


@pytest.mark.parametrize("shared_builds", [True, False])
def test_candidates_are_built_and_run_by_slurm(project: Path, events: Path, cluster: Path, shared_builds: bool) -> None:
    results = _run(_executor(project, shared_builds=shared_builds), Stage("s", jobs(JobKind.MEASURE)))
    assert [result.job.suggestions for result in results] == [(suggestion,) for suggestion in SUGGESTIONS]
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]
    assert results[2].execution.compilation_failed and results[0].host

    calls = _calls(cluster)
    assert all(
        "--nodes=1" in call and "--no-requeue" in call and call[call.index("-p") + 1] == "main" for call in calls
    )
    if shared_builds:
        # only the runs reserve the nodes, and only for what was built
        assert ["--exclusive" in call for call in calls] == [False, True]
        assert not any("--cpus-per-task" in option for option in calls[0]) and "--mem=0" not in calls[0]
        assert "--mem=0" in calls[1]
        assert [option for call in calls for option in call if option.startswith("--dependency")][-1:] == [
            "--dependency=afterany:100"
        ]
        steps = intervals(project)
        assert max(end for step, _, end in steps if step == "build") <= min(s for step, s, _ in steps if step == "run")
    else:
        assert ["--exclusive" in call for call in calls] == [True]

    seen = [json.loads(line) for line in events.read_text().splitlines()]
    states = [event["state"] for event in seen if event["event"] == "job_state" and event["job"] == 0]
    assert states[-1] == "valid" and ("waiting" in states) == shared_builds
    phases = {event["phase"] for event in seen if event["event"] == "packages"}
    assert phases == ({"build", "run"} if shared_builds else {"run"})

    stored = json.loads((project / ".discopop" / "project" / "execution_results.json").read_text())["cfg"]
    assert len(stored["execute.sh"]["par_settings.json"]) == 4
    assert _nothing_left(project)


def test_a_package_does_one_thing_at_a_time(project: Path) -> None:
    _run(_executor(project, shared_builds=False), Stage("s", jobs(JobKind.MEASURE)))
    steps = sorted(intervals(project), key=lambda step: step[1])
    pairs = [(a, b) for i, a in enumerate(steps) for b in steps[i + 1 :] if overlaps(a, b)]
    assert pairs, "the packages did not run at the same time"
    # two packages: never three scripts at once
    assert not any(overlaps(a, c) and overlaps(b, c) for a, b in pairs for c in steps if c not in (a, b) and c > b)


def test_no_more_packages_at_a_time_than_allowed(project: Path, cluster: Path) -> None:
    executor = _executor(project, max_packages=4, jobs_per_package=1, max_parallel=1, shared_builds=False)
    _run(executor, Stage("s", jobs(JobKind.MEASURE)))
    assert "--array=0-4%1" in _calls(cluster)[0]
    steps = intervals(project)
    assert not any(overlaps(a, b) for i, a in enumerate(steps) for b in steps[i + 1 :])
    assert _nothing_left(project)


def test_jobs_that_only_build_never_reserve_a_node(project: Path, cluster: Path) -> None:
    results = _run(_executor(project, compile_only=True), Stage("s", jobs(JobKind.COMPILE)))
    assert [result.state for result in results] == ["built", "built", "failed", "built", "built"]
    assert ["--exclusive" in call for call in _calls(cluster)] == [False]
    assert _nothing_left(project)


def test_the_tree_of_a_result_is_named(project: Path) -> None:
    executor = _executor(project, shared_builds=False)
    result = _run(executor, Stage("s", [Job((1,), JobKind.MEASURE)]))[0]
    key = configuration_of(executor._arguments, result).kept_key
    assert result.slot == 1 and key is not None and key.slot == 1


@pytest.mark.parametrize("shared_builds", [True, False])
def test_a_copy_is_left_to_a_caller_who_asked_for_it(project: Path, shared_builds: bool) -> None:
    executor = _executor(project, shared_builds=shared_builds, kept_build_trees=False)
    result = _run(executor, Stage("s", [Job((1,), JobKind.MEASURE, keep_tree=True)]))[0]
    assert (Path(result.root_path) / "main.c").read_text() == "main 1\n"
    # also if it cannot be built
    failed = _run(executor, Stage("s", [Job((3,), JobKind.MEASURE, keep_tree=True)]))[0]
    assert failed.state == "failed" and Path(failed.root_path).is_dir()


@pytest.mark.parametrize("shared_builds, phase", [(True, "build"), (True, "run"), (False, "run")])
def test_what_a_killed_package_did_not_do_is_submitted_again(
    project: Path, cluster: Path, shared_builds: bool, phase: str
) -> None:
    (cluster / "kill").write_text("_" + phase + "/")
    results = _run(_executor(project, shared_builds=shared_builds), Stage("s", jobs(JobKind.MEASURE)))
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]
    # lost builds are submitted again along with their runs
    assert len(_calls(cluster)) == {("build", True): 4, ("run", True): 3, ("run", False): 2}[phase, shared_builds]
    assert _nothing_left(project)


def test_lost_builds_and_lost_runs_are_each_submitted_once_more(project: Path, cluster: Path) -> None:
    (cluster / "kill_build").write_text("_build/")
    (cluster / "kill_run").write_text("_run_rebuilt/")
    # one package, so that both kills leave candidates behind
    results = _run(_executor(project, max_packages=1), Stage("s", jobs(JobKind.MEASURE)))
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]
    assert len(_calls(cluster)) == 5
    stored = json.loads((project / ".discopop" / "project" / "execution_results.json").read_text())["cfg"]
    assert len(stored["execute.sh"]["par_settings.json"]) == 4
    assert _nothing_left(project)


def test_jobs_that_get_lost_twice_have_a_result(
    project: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(slurm_site.sys, "executable", "/bin/false")  # type: ignore[attr-defined]
    results = _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert {result.state for result in results} == {"lost"} and not any(result.valid for result in results)
    assert "without a result, see the logs in" in caplog.text
    # a build without a verdict must not look like one that failed
    with pytest.raises(slurm.SlurmError):
        _run(_executor(project, compile_only=True), Stage("s", jobs(JobKind.COMPILE)))


def test_the_copies_of_built_candidates_that_never_ran_are_deleted(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = _executor(project)
    submit = slurm.submit_array

    def submit_only_builds(script: str, *arguments: Any) -> slurm.JobArray:
        if "_run" in script:
            Path(script).write_text(Path(script).read_text().replace("exec ", "exit 1 # "))
        return submit(script, *arguments)

    monkeypatch.setattr(slurm_site, "submit_array", submit_only_builds)
    results = _run(executor, Stage("s", jobs(JobKind.MEASURE)))
    assert [result.state for result in results] == ["lost", "lost", "failed", "lost", "lost"]
    assert left_over(project) == []


def test_an_unanswered_question_is_no_answer(project: Path, cluster: Path) -> None:
    (cluster / "mute").touch()
    results = _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]


def test_a_refused_job_is_an_error(project: Path, cluster: Path) -> None:
    (cluster / "refuse").touch()
    with pytest.raises(slurm.SlurmError, match="Invalid partition"):
        _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert _nothing_left(project)


def _started(step: str) -> Callable[[Path, Path], bool]:
    return lambda project, _cluster: (" start " + step) in (project.parent / "log.txt").read_text()


@pytest.mark.parametrize("shared_builds", [True, False])
@pytest.mark.parametrize("moment", ["submitting", "pending", "build", "run"])
def test_an_interrupt_cancels_the_jobs_and_leaves_nothing(
    project: Path, cluster: Path, moment: str, shared_builds: bool
) -> None:
    if moment in ("submitting", "pending"):
        (cluster / "pending").touch()
    if moment == "submitting":
        (cluster / "slow_submit").touch()
    reached: Callable[[Path, Path], bool] = _started(moment)
    if moment == "submitting":
        reached = lambda _project, cluster: (cluster / "calls.jsonl").exists()  # noqa: E731
    elif moment == "pending":
        reached = lambda _project, cluster: any(cluster.glob("job_*/queue"))  # noqa: E731

    def interrupt() -> None:
        while not reached(project, cluster):
            time.sleep(0.02)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=interrupt, daemon=True).start()
    with pytest.raises(KeyboardInterrupt):
        _run(_executor(project, shared_builds=shared_builds), Stage("s", jobs(JobKind.MEASURE)))
    submitted = sorted(cluster.glob("job_*"))
    # nothing is left in the queue
    assert submitted and all((job / "cancelled").exists() or not (job / "queue").read_text() for job in submitted)
    assert (submitted[-1] / "cancelled").exists()
    if shared_builds and moment != "run" and len(submitted) == 2:
        # the runs first: they would start as soon as the builds are cancelled
        assert (cluster / "cancels").read_text().split() == ["101", "100"]
    intervals(project)  # no script is running
    assert _nothing_left(project)


def _interrupt_when(condition: Callable[[], bool]) -> None:
    def interrupt() -> None:
        while not condition():
            time.sleep(0.02)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=interrupt, daemon=True).start()


def test_an_interrupt_during_the_second_submission_cancels_both(project: Path, cluster: Path) -> None:
    (cluster / "pending").touch()
    (cluster / "slow_submit").touch()
    _interrupt_when(lambda: (cluster / "job_101").exists())
    with pytest.raises(KeyboardInterrupt):
        _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert (cluster / "cancels").read_text().split() == ["101", "100"]
    assert _nothing_left(project)


def test_a_second_interrupt_does_not_keep_it_from_cancelling(
    project: Path, cluster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (cluster / "pending").touch()
    cancel = slurm.JobArray.cancel

    def impatient(array: slurm.JobArray) -> bool:
        os.kill(os.getpid(), signal.SIGINT)
        return cancel(array)

    monkeypatch.setattr(slurm.JobArray, "cancel", impatient)
    _interrupt_when(lambda: (cluster / "job_101" / "queue").exists())
    with pytest.raises(KeyboardInterrupt):
        _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert (cluster / "cancels").read_text().split() == ["101", "100"]
    assert _nothing_left(project)


def test_without_a_dependency_the_runs_follow_the_builds_as_submissions_of_the_tuner(
    project: Path, cluster: Path
) -> None:
    (cluster / "refuse_dependency").touch()
    results = _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert [result.state for result in results] == ["valid", "valid", "failed", "valid", "valid"]
    build, run = _calls(cluster)
    assert "--exclusive" in run and not any(option.startswith("--dependency") for option in run)
    assert _nothing_left(project)


def test_an_unanswered_submission_of_the_runs_is_not_repeated(
    project: Path, cluster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit = slurm.submit_array

    def unanswered(script: str, *arguments: Any) -> slurm.JobArray:
        if "_run" in script:
            raise slurm.SlurmUnknown("sbatch did not answer")
        return submit(script, *arguments)

    monkeypatch.setattr(slurm_site, "submit_array", unanswered)
    with pytest.raises(slurm.SlurmUnknown):
        _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert len(_calls(cluster)) == 1
    assert _nothing_left(project)


def test_an_interrupt_is_not_lost_with_a_refused_submission(
    project: Path, cluster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (cluster / "pending").touch()
    submit = slurm.submit_array

    def refused(script: str, *arguments: Any) -> slurm.JobArray:
        if "_run" in script:
            os.kill(os.getpid(), signal.SIGINT)
            raise slurm.SlurmError("sbatch refused the job")
        return submit(script, *arguments)

    monkeypatch.setattr(slurm_site, "submit_array", refused)
    with pytest.raises(KeyboardInterrupt):
        _run(_executor(project), Stage("s", jobs(JobKind.MEASURE)))
    assert (cluster / "cancels").read_text().split() == ["100"]
    assert _nothing_left(project)


@pytest.mark.parametrize(
    "overrides",
    [
        dict(slurm_header="#SBATCH -p main\n", slurm_build_header="#SBATCH --clusters=other\n"),
        dict(slurm_build_options="-M other"),
        dict(slurm_header="#SBATCH --clusters=a,b\n"),
    ],
)
def test_no_dependency_across_clusters(project: Path, cluster: Path, overrides: Dict[str, str]) -> None:
    results = _run(_executor(project, **overrides), Stage("s", jobs(JobKind.MEASURE)[:1]))
    assert results[0].state == "valid"
    build, run = _calls(cluster)
    assert not any(option.startswith("--dependency") for option in run)


def test_the_runs_are_cancelled_if_nothing_was_built(project: Path, cluster: Path) -> None:
    results = _run(_executor(project), Stage("s", [Job((3,), JobKind.MEASURE)]))
    assert [result.state for result in results] == ["failed"]
    assert (cluster / "cancels").read_text().split() == ["101"]
    assert _nothing_left(project)


@pytest.mark.parametrize(
    "overrides",
    [
        dict(slurm_header="#SBATCH --dependency=afterany:1\n"),
        dict(slurm_header="#SBATCH -p main\n", slurm_build_header="#SBATCH -d afterany:1\n"),
        dict(slurm_options="--dependency=afterany:1"),
    ],
)
def test_a_dependency_of_the_user_applies_to_the_builds(
    project: Path, cluster: Path, overrides: Dict[str, str]
) -> None:
    _run(_executor(project, **overrides), Stage("s", jobs(JobKind.MEASURE)[:1]))
    build, run = (" ".join(call) for call in _calls(cluster))
    assert "afterany:1 " in build + " " and "afterany:100" not in build
    # the last one of the command line wins
    assert run.rindex("--dependency=afterany:100") > run.rfind("afterany:1 ")


def test_a_submitted_phase_is_picked_up_from_its_directory(project: Path, cluster: Path) -> None:
    arguments = _executor(project)._arguments
    directory = project / ".discopop" / "project" / "builds" / "slurm" / "earlier"
    jobs_ = jobs(JobKind.COMPILE)[:1]
    packages = [Package(arguments, [Work(0, replace(jobs_[0], keep_tree=True), 1)], 1, True)]
    LocalSite(arguments, print, directory).submit(Phase("p", 1), packages, False, 1)

    site = LocalSite(arguments, print, directory)
    phase = Phase("p", 1)
    deadline = time.time() + 30
    update = site.poll(phase)
    results = dict(update.results)
    while not update.ended and time.time() < deadline:
        time.sleep(0.05)
        update = site.poll(phase)
        results.update(update.results)
    assert results[0].result.valid and phase.known == {0} and phase.logs
    assert not site.poll(Phase("p", 1, {0})).results
    site.store_records(phase)
    assert site.cancel([Phase("never submitted", 1)]) == []
    site.close(set(), False)
    site.delete_copy(jobs_[0], 1)
    assert not left_over(project) and not directory.exists()


def test_the_jobs_are_cancelled_if_nobody_reads_the_output_any_more(project: Path, cluster: Path) -> None:
    """The GUI was closed: every print fails."""
    command = [sys.executable, "-m", "discopop_library.EmpiricalAutotuning", "-c", "cfg", "-A", "0", "-t", "1"]
    (cluster / "pending").touch()
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)}
    search = subprocess.Popen(
        [*command, "--executor", "slurm"],
        cwd=project / ".discopop",
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    assert search.stdout is not None
    said = b""
    while b"Slurm job" not in said:
        line = search.stdout.readline()
        assert line, said.decode()
        said += line
    search.stdout.close()
    os.kill(search.pid, signal.SIGINT)
    search.wait(60)
    assert all((job / "cancelled").exists() for job in cluster.glob("job_*"))
    assert _nothing_left(project)


def test_the_status_says_what_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert slurm.slurm_status().available
    monkeypatch.setenv("PATH", "/nowhere")
    status = slurm.slurm_status()
    assert not status.available and not status.installed and "sbatch" in status.text


def test_the_header_is_used_and_says_where_the_output_goes(
    project: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder = tmp_path_factory.mktemp("output") / "out"
    header = "#SBATCH -A p001\n#SBATCH -o " + str(folder) + "/%A_%a.txt\necho header of $SLURM_ARRAY_TASK_ID\n"
    executor = _executor(project, slurm_options="", slurm_header=header, slurm_build_header="echo only builds\n")
    results = _run(executor, Stage("s", jobs(JobKind.MEASURE)[:1]))
    assert results[0].state == "valid"
    build, run = (Path(path).read_text().splitlines() for path in sorted(folder.iterdir()))
    assert build[:2] == ["header of 0", "only builds"] and run[0] == "header of 0" and "only builds" not in run
    assert _nothing_left(project)


def test_a_folder_for_the_output_that_cannot_be_created_is_an_error(project: Path) -> None:
    with pytest.raises(slurm.SlurmError, match="folder for the output"):
        _run(_executor(project, slurm_header="#SBATCH -o /proc/no/%j\n"), Stage("s", jobs(JobKind.MEASURE)[:1]))


def test_slurm_can_be_asked_whether_it_accepts_a_job_file() -> None:
    assert slurm.check_job_file("#!/bin/bash\n") == (True, "Job 7 to start at 2026-12-22T17:00:00")
    accepted, answer = slurm.check_job_file("#SBATCH -A wrong\n")
    assert not accepted and "Invalid account" in answer


def test_the_job_files_can_be_printed(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(project.parent))
    save_header(project_header_directory(str(project / ".discopop" / "project")), SlurmHeader("#SBATCH -A p001\n"))
    command = [
        "tuner",
        "-c",
        "cfg",
        "--dot-dp-path",
        str(project / ".discopop"),
        "--executor",
        "slurm",
        "--print-slurm-job",
    ]
    monkeypatch.setattr(sys, "argv", command)
    with pytest.raises(SystemExit) as ended:
        parse_args()
    assert ended.value.code == 0 and capsys.readouterr().out.count("#SBATCH --account=p001\n") == 2

    (project.parent / "other.sh").write_text("#SBATCH --array=1-2\n")
    monkeypatch.setattr(sys, "argv", [*command, "--slurm-header", str(project.parent / "other.sh")])
    with pytest.raises(SystemExit) as ended:
        parse_args()
    assert ended.value.code == 1 and "--array cannot be used" in capsys.readouterr().out


def test_what_is_exchanged_with_a_package_survives_the_transfer(project: Path) -> None:
    arguments = _executor(project)._arguments
    job = Job((1, 2), JobKind.CHECK, timeout=1.5, configuration="cfg")
    package = Package(arguments, [Work(3, job, 7, "/copy")], 2, True)
    assert Package.from_json(package.to_json()) == package

    execution = ExecutionResult(1.0, 0, True, True, failed_suggestions=[4], repetition_runtimes=[1.0, 2.0])
    result = NodeResult(JobResult(job, execution, "/copy", slot=2), "n1", "cpu", 8)
    read = NodeResult.from_json(result.to_json())
    assert vars(read.result.execution) == vars(execution)
    assert replace(read, result=replace(read.result, execution=execution)) == result
