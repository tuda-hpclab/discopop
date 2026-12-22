# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Stages, jobs and the local executor (executor.py)."""

import json
import os
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from discopop_library.EmpiricalAutotuning import executor as executor_module
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes import CodeConfiguration as code_configuration_module
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import CodeConfiguration
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.EmpiricalAutotuning.executor import (
    Job,
    JobKind,
    JobResult,
    LocalExecutor,
    Stage,
    candidate_job,
    configuration_of,
    run_job,
)
from discopop_library.EmpiricalAutotuning.output.progress import ProgressReporter, set_active_reporter
from discopop_library.PatchApplicator.PatchApplicationResult import PatchApplicationResult
from discopop_library.ProjectManager.plots.autotuning_chart import ProgressModel

VALID = ExecutionResult(1.0, 0, True, True)
NOT_BUILT = ExecutionResult(0.1, 1, False, False, compilation_failed=True)


@pytest.fixture
def arguments(tmp_path: Any) -> AutotunerArguments:
    """The arguments for a project in which nothing is ever built: the scripts are replaced or never reached."""
    project = tmp_path / "project"
    dot_discopop = project / ".discopop"
    configs = dot_discopop / "project" / "configs"
    (configs / "tiny").mkdir(parents=True)
    for directory in ("profiler", "explorer", "patch_generator"):
        (dot_discopop / directory).mkdir()
    for file in ("FileMapping.txt", "line_mapping.json"):
        (dot_discopop / file).write_text("")
    for file in ("seq_settings.json", "par_settings.json"):
        (configs / file).write_text("{}")
    (configs / "compile.sh").write_text("")
    (configs / "tiny" / "execute.sh").write_text("")
    return AutotunerArguments(
        log_level="WARNING",
        write_log=False,
        dot_dp_path=str(dot_discopop),
        skip_cleanup=False,
        sanitize=False,
        configuration="tiny",
        suggestions=None,
        allow_plots=False,
        thread_count=2,
        kept_build_trees=False,
    )


@pytest.fixture
def events(tmp_path: Any) -> Iterator[Any]:
    """The progress events of the test: call the fixture's value to read them."""
    path = tmp_path / "progress.jsonl"
    reporter = ProgressReporter("tiny", str(path))
    reporter.reference_runtime = 2.0
    set_active_reporter(reporter)
    yield lambda: [json.loads(line) for line in path.read_text().splitlines()]
    set_active_reporter(None)
    reporter.close()


def _local_executor(monkeypatch: pytest.MonkeyPatch, outcomes: Dict[Tuple[int, ...], Any]) -> LocalExecutor:
    """A local executor whose jobs end with the given outcomes; an exception is raised."""

    def fake_run_job(_arguments: Any, job: Job, _get_id: Any, on_state: Any) -> JobResult:
        on_state("building")
        outcome = outcomes[job.suggestions]
        if isinstance(outcome, BaseException):
            raise outcome
        return JobResult(job, outcome, "copy")

    monkeypatch.setattr(executor_module, "run_job", fake_run_job)
    return LocalExecutor(None, lambda: 0)  # type: ignore[arg-type]


def _stage(*suggestions: int) -> Stage:
    return Stage("Test", [Job((s,), JobKind.MEASURE) for s in suggestions])


@pytest.mark.parametrize(
    "execution, state, valid",
    [
        (VALID, "valid", True),
        (ExecutionResult(0.0, 0, True, True, compiled_only=True), "built", True),
        (ExecutionResult(1.0, 0, False, True), "invalid", False),
        (ExecutionResult(1.0, 0, True, False), "invalid", False),
        (ExecutionResult(1.0, 124, False, True), "failed", False),
        (NOT_BUILT, "failed", False),
        # has return code 0, although nothing was run
        (ExecutionResult(0.0, 0, False, False, application_failed=True, failed_suggestions=[1]), "not_applied", False),
    ],
)
def test_the_state_names_the_outcome(execution: ExecutionResult, state: str, valid: bool) -> None:
    result = JobResult(Job((1,), JobKind.MEASURE), execution, "copy")
    assert (result.state, result.valid) == (state, valid)


def test_the_results_are_in_the_order_of_the_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    executor = _local_executor(monkeypatch, {(1,): VALID, (2,): NOT_BUILT})
    ended: List[JobResult] = []
    results = executor.run(_stage(2, 1), on_result=ended.append)
    assert [result.job.suggestions for result in results] == [(2,), (1,)]
    assert ended == results


def test_a_stage_reports_the_states_of_its_jobs(monkeypatch: pytest.MonkeyPatch, events: Any) -> None:
    executor = _local_executor(monkeypatch, {(1,): VALID, (2,): NOT_BUILT})
    executor.run(_stage(1, 2))
    executor.run(_stage(1))

    seen = events()
    assert [event["stage"] for event in seen if event["event"] == "stage_started"] == [1, 2]
    first = [event for event in seen if event["stage"] == 1]
    assert first[0]["name"] == "Test"
    assert first[0]["jobs"] == [
        {"kind": "measure", "suggestions": [1]},
        {"kind": "measure", "suggestions": [2]},
    ]
    states = [(event["job"], event["state"]) for event in first if event["event"] == "job_state"]
    assert states == [(0, "building"), (0, "valid"), (1, "building"), (1, "failed")]
    ended = [event for event in first if "return_code" in event]
    assert [(event["speedup"], event["compilation_failed"]) for event in ended] == [(2.0, False), (None, True)]
    assert first[-1]["event"] == "stage_finished" and not first[-1]["cancelled"]
    # the live plot of the GUIs, which do not know these events, skips them
    assert ProgressModel.from_events(seen) == ProgressModel()


def test_an_interrupt_ends_the_stage_and_keeps_the_results_so_far(
    monkeypatch: pytest.MonkeyPatch, events: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    executor = _local_executor(monkeypatch, {(1,): VALID, (2,): KeyboardInterrupt(), (3,): VALID})
    ended: List[JobResult] = []
    with pytest.raises(KeyboardInterrupt):
        executor.run(_stage(1, 2, 3), on_result=ended.append)
    assert [result.job.suggestions for result in ended] == [(1,)]
    assert events()[-1]["event"] == "stage_finished" and events()[-1]["cancelled"]
    assert "Stage 1 stopped: 1 valid (" in capsys.readouterr().out


def test_a_stage_without_jobs_is_not_entered(
    monkeypatch: pytest.MonkeyPatch, events: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _local_executor(monkeypatch, {}).run(_stage()) == []
    assert events() == [] and capsys.readouterr().out == ""


def test_the_console_lists_the_jobs_of_a_stage(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _local_executor(monkeypatch, {(1,): VALID, (2,): NOT_BUILT}).run(_stage(1, 2))
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == ["Stage 1: Test (2 jobs)", "  [1/2] 1: valid, 1.0 s", "  [2/2] 2: failed to build"]
    assert lines[3].startswith("Stage 1 finished: 1 valid, 1 failed (")


def _fake_scripts(monkeypatch: pytest.MonkeyPatch) -> List[Tuple[str, Any]]:
    """Replace the execution of the scripts; the value lists (script, timeout) of the calls."""
    calls: List[Tuple[str, Any]] = []

    def fake(*args: Any, **_kwargs: Any) -> Tuple[int, float, str, str]:
        assert os.path.isdir(args[1]), "the copy exists while its scripts run"
        calls.append((os.path.basename(args[4]), args[6]))
        return 0, 1.5, "", ""

    monkeypatch.setattr(code_configuration_module, "execute_configuration", fake)
    return calls


def test_a_measurement_builds_and_runs_in_a_copy_that_is_deleted(
    arguments: AutotunerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_scripts(monkeypatch)
    states: List[str] = []
    result = run_job(arguments, candidate_job(arguments, [], 7.0), lambda: 1, states.append)
    # the timeout bounds the execution, never the build
    assert calls == [("compile.sh", None), ("execute.sh", 7.0)]
    assert states == ["preparing", "building", "running"]
    assert result.valid and result.execution.runtime == 1.5
    assert result.root_path != arguments.project_path and not os.path.exists(result.root_path)
    assert os.path.exists(arguments.project_path)


def test_a_compile_only_run_creates_jobs_that_execute_nothing(
    arguments: AutotunerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_scripts(monkeypatch)
    arguments.compile_only = True
    result = run_job(arguments, candidate_job(arguments, [], 7.0), lambda: 1)
    assert calls == [("compile.sh", None)]
    assert result.state == "built"


def test_a_candidate_whose_patches_do_not_apply_is_not_built(
    arguments: AutotunerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_scripts(monkeypatch)

    def failing(self: CodeConfiguration, _arguments: Any, suggestions: List[int]) -> None:
        self.suggestion_application = PatchApplicationResult(requested=[str(s) for s in suggestions], failed=["3"])

    monkeypatch.setattr(CodeConfiguration, "apply_suggestions", failing)
    result = run_job(arguments, candidate_job(arguments, [3], None), lambda: 1)
    assert calls == [] and result.state == "not_applied"
    assert result.stat_entry()[6] == [3]
    assert not os.path.exists(result.root_path)


def test_an_interrupted_job_leaves_no_copy(arguments: AutotunerArguments, monkeypatch: pytest.MonkeyPatch) -> None:
    copies: List[str] = []

    def interrupted(*args: Any, **_kwargs: Any) -> None:
        copies.append(args[1])
        raise KeyboardInterrupt

    monkeypatch.setattr(code_configuration_module, "execute_configuration", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_job(arguments, candidate_job(arguments, [], None), lambda: 1)
    assert len(copies) == 1 and not os.path.exists(copies[0])


def test_the_configuration_of_a_result_names_the_candidate(arguments: AutotunerArguments) -> None:
    arguments.kept_build_trees = True
    in_tree = configuration_of(arguments, JobResult(Job((1, 2), JobKind.MEASURE), VALID, "/tree", in_kept_tree=True))
    assert in_tree.label == "/tree [1, 2]" and in_tree.execution_result is VALID
    in_copy = configuration_of(arguments, JobResult(Job((1, 2), JobKind.MEASURE), VALID, "/copy"))
    assert in_copy.kept_key is None and in_copy.label == "/copy"
