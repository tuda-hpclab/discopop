# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Tests for the deadline of a configuration run (the time budget of -A 7): which step it limits, and when a stopped
step is told apart from one that failed on its own."""

import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes import CodeConfiguration as code_configuration_module
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import CodeConfiguration
from discopop_library.ProjectManager.configurations.deadline import limited_timeout


class _Clock:
    now = 1000.0

    @classmethod
    def time(cls) -> float:
        return cls.now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    _Clock.now = 1000.0
    monkeypatch.setattr(time, "time", _Clock.time)


def test_without_a_deadline_the_timeout_is_unchanged() -> None:
    assert limited_timeout(None, None) == (None, False)
    assert limited_timeout(5.0, None) == (5.0, False)


def test_the_deadline_limits_a_step_without_a_timeout_of_its_own() -> None:
    assert limited_timeout(None, 1030.0) == (30.0, True)


def test_the_smaller_of_the_two_limits_wins_and_is_reported() -> None:
    assert limited_timeout(10.0, 1030.0) == (10.0, False)  # the step's own timeout is what limits it
    assert limited_timeout(60.0, 1030.0) == (30.0, True)  # the budget is


def test_repetitions_share_what_is_left() -> None:
    assert limited_timeout(None, 1030.0, 3) == (10.0, True)


def test_a_deadline_that_has_passed_still_stops_the_step() -> None:
    timeout, limited = limited_timeout(None, 900.0)
    assert limited and timeout is not None and 0 < timeout < 0.01


class _Call:
    def __init__(self, script_path: str, timeout: Optional[float]) -> None:
        self.script_name = script_path.rsplit("/", 1)[-1]
        self.timeout = timeout


class _Validation:
    applicable = False
    compile_required = False
    compile_successful = True
    validate_result = None
    deadline_expired = False

    def verdict(self, current: bool) -> bool:
        return current


@pytest.fixture
def arguments(tmp_path: Any) -> AutotunerArguments:
    (tmp_path / ".discopop").mkdir()
    args = AutotunerArguments.__new__(AutotunerArguments)
    args.log_level = "WARNING"
    args.write_log = False
    args.dot_dp_path = str(tmp_path / ".discopop")
    args.project_path = str(tmp_path)
    args.configuration = "tiny"
    args.skip_cleanup = True
    args.sanitize = False
    args.suggestions = None
    args.search_space = None
    args.allow_plots = False
    args.thread_count = 2
    args.hotspot_types = "yes"
    args.algorithm = 7
    args.compile_only = False
    args.execution_time_regex = None
    args.execution_repetitions = 1
    return args


class _Scripts:
    """Fakes execute_configuration: the return code per script, and what timeout each got."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.codes: Dict[str, int] = {"compile.sh": 0, "execute.sh": 0}
        self.calls: List[_Call] = []
        self.validation = _Validation()
        monkeypatch.setattr(code_configuration_module, "execute_configuration", self._execute)
        monkeypatch.setattr(code_configuration_module, "resolve_compile_script_path", lambda *_: "/p/compile.sh")
        monkeypatch.setattr(code_configuration_module, "run_validation_phase", lambda *a, **k: self.validation)

    def _execute(
        self,
        _a: Any,
        _root: str,
        _config: str,
        _settings: str,
        script: str,
        _threads: int,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> Tuple[int, float, str, str]:
        call = _Call(script, timeout)
        self.calls.append(call)
        if kwargs.get("measurement") is not None:
            kwargs["measurement"].update({"wall_clock_time": 1.0})
        return (self.codes[call.script_name], 1.0, "", "")


@pytest.fixture
def scripts(monkeypatch: pytest.MonkeyPatch) -> _Scripts:
    return _Scripts(monkeypatch)


def _configuration(tmp_path: Any) -> CodeConfiguration:
    return CodeConfiguration(str(tmp_path), str(tmp_path / ".discopop"), "par_settings.json")


def test_every_step_of_a_run_gets_the_time_left(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=100.0, thread_count=2, deadline=1030.0)
    assert [(c.script_name, c.timeout) for c in scripts.calls] == [("compile.sh", 30.0), ("execute.sh", 30.0)]
    assert not configuration.budget_exhausted


def test_the_runs_own_timeout_is_kept_when_it_is_the_smaller_limit(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    _configuration(tmp_path).execute(arguments, timeout=5.0, thread_count=2, deadline=1030.0)
    assert [c.timeout for c in scripts.calls if c.script_name == "execute.sh"] == [5.0]


def test_without_a_deadline_a_run_is_limited_as_before(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    _configuration(tmp_path).execute(arguments, timeout=5.0, thread_count=2)
    assert [(c.script_name, c.timeout) for c in scripts.calls] == [("compile.sh", None), ("execute.sh", 5.0)]


def test_a_build_stopped_by_the_deadline_is_marked(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.codes["compile.sh"] = 124
    configuration = _configuration(tmp_path)
    assert configuration.compile_only(arguments, 2, compile_timeout=30.0) is False
    assert configuration.budget_exhausted
    # without a cap the same return code is just a failed build
    other = _configuration(tmp_path)
    assert other.compile_only(arguments, 2) is False
    assert not other.budget_exhausted


def test_a_run_stopped_by_the_deadline_is_marked_but_one_stopped_by_its_own_timeout_is_not(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.codes["execute.sh"] = 124
    capped = _configuration(tmp_path)
    capped.execute(arguments, timeout=100.0, thread_count=2, deadline=1030.0)
    assert capped.budget_exhausted
    own = _configuration(tmp_path)
    own.execute(arguments, timeout=5.0, thread_count=2, deadline=1030.0)
    assert not own.budget_exhausted
    assert own.execution_result is not None and own.execution_result.return_code == 124


def test_a_validation_stopped_by_the_deadline_is_marked(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.validation.deadline_expired = True
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=100.0, thread_count=2, deadline=1030.0)
    assert configuration.budget_exhausted


def test_the_mark_does_not_survive_into_the_next_run(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.codes["execute.sh"] = 124
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=100.0, thread_count=2, deadline=1030.0)
    scripts.codes["execute.sh"] = 0
    configuration.execute(arguments, timeout=100.0, thread_count=2, deadline=1030.0)
    assert not configuration.budget_exhausted


# -- the slow cap of a timed run (-A 7) ----------------------------------------------------------------------------


def _execute_timeouts(scripts: _Scripts) -> List[Optional[float]]:
    return [c.timeout for c in scripts.calls if c.script_name == "execute.sh"]


def test_the_slow_cap_bounds_the_execution_and_not_the_build(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=100.0, thread_count=2, slow_cap=12.0)
    assert [(c.script_name, c.timeout) for c in scripts.calls] == [("compile.sh", None), ("execute.sh", 12.0)]
    assert not configuration.stopped_slow and not configuration.budget_exhausted


def test_the_slow_cap_does_not_bound_the_validation(
    arguments: AutotunerArguments, scripts: _Scripts, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    seen: Dict[str, Any] = {}

    def validation(*_a: Any, **kwargs: Any) -> _Validation:
        seen.update(kwargs)
        return scripts.validation

    monkeypatch.setattr(code_configuration_module, "run_validation_phase", validation)
    _configuration(tmp_path).execute(arguments, timeout=100.0, thread_count=2, slow_cap=12.0)
    assert seen["timeout_validation"] == 100.0


def test_the_smaller_of_the_normal_timeout_and_the_slow_cap_wins(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    _configuration(tmp_path).execute(arguments, timeout=5.0, thread_count=2, slow_cap=12.0)
    assert _execute_timeouts(scripts) == [5.0]


def test_the_slow_cap_applies_to_each_repetition_and_the_deadline_is_shared(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    arguments.execution_repetitions = 3
    # the cap is handed to execute_configuration, which applies the timeout to every repetition: not 3 x, not 1/3
    _configuration(tmp_path).execute(arguments, timeout=100.0, thread_count=2, slow_cap=12.0)
    assert _execute_timeouts(scripts) == [12.0]
    scripts.calls.clear()
    # a deadline of 30 s shared by three repetitions leaves 10 s each: the budget is the binding limit
    configuration = _configuration(tmp_path)
    scripts.codes["execute.sh"] = 124
    configuration.execute(arguments, timeout=100.0, thread_count=2, deadline=1030.0, slow_cap=12.0)
    assert _execute_timeouts(scripts) == [10.0]
    assert configuration.budget_exhausted and not configuration.stopped_slow


def test_a_run_stopped_by_the_slow_cap_is_marked_and_is_no_budget_stop(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.codes["execute.sh"] = 124
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=100.0, thread_count=2, deadline=1300.0, slow_cap=12.0)
    assert configuration.stopped_slow and not configuration.budget_exhausted
    assert configuration.execution_result is not None and configuration.execution_result.return_code == 124


def test_the_budget_cap_wins_over_the_slow_cap_when_it_is_smaller(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.codes["execute.sh"] = 124
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=100.0, thread_count=2, deadline=1005.0, slow_cap=12.0)
    assert configuration.budget_exhausted and not configuration.stopped_slow


def test_a_run_stopped_by_the_smaller_normal_timeout_is_not_slow(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.codes["execute.sh"] = 124
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=5.0, thread_count=2, slow_cap=12.0)
    assert not configuration.stopped_slow and not configuration.budget_exhausted


def test_the_slow_mark_does_not_survive_into_the_next_run(
    arguments: AutotunerArguments, scripts: _Scripts, tmp_path: Any
) -> None:
    scripts.codes["execute.sh"] = 124
    configuration = _configuration(tmp_path)
    configuration.execute(arguments, timeout=100.0, thread_count=2, slow_cap=12.0)
    assert configuration.stopped_slow
    scripts.codes["execute.sh"] = 0
    configuration.execute(arguments, timeout=100.0, thread_count=2, slow_cap=12.0)
    assert not configuration.stopped_slow
