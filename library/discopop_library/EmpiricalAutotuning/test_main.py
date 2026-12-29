# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from typing import Any
from unittest import mock

import pytest

from discopop_library.EmpiricalAutotuning import __main__ as autotuner_main


@pytest.mark.usefixtures("no_signal_handlers")
def test_an_interrupt_ends_the_autotuner_without_a_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    def interrupted(_arguments: Any, _resume: bool) -> None:
        raise KeyboardInterrupt

    with (
        mock.patch.object(autotuner_main, "parse_args"),
        mock.patch.object(autotuner_main, "setup_logger"),
        mock.patch.object(autotuner_main, "run", interrupted),
    ):
        with pytest.raises(SystemExit) as exit_info:
            autotuner_main.main()
    assert exit_info.value.code == autotuner_main.INTERRUPTED_EXIT_CODE
    assert capsys.readouterr().err == "Autotuning interrupted.\n"


def test_ceiling_search_options_reach_the_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: Any = {}

    def fake_arguments(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return kwargs

    monkeypatch.setattr(autotuner_main, "AutotunerArguments", fake_arguments)
    monkeypatch.setattr(
        "sys.argv",
        [
            "discopop_autotuner",
            "-A",
            "7",
            "--time-budget",
            "90.5",
            "--correctness-config",
            "tiny",
            "--gain-warning-share",
            "0.3",
        ],
    )
    autotuner_main.parse_args()
    assert captured["algorithm"] == 7
    assert captured["time_budget"] == 90.5
    assert captured["correctness_config"] == "tiny"
    assert captured["gain_warning_share"] == 0.3


def test_ceiling_search_options_default_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: Any = {}
    monkeypatch.setattr(autotuner_main, "AutotunerArguments", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr("sys.argv", ["discopop_autotuner"])
    autotuner_main.parse_args()
    assert captured["time_budget"] == 0.0 and captured["correctness_config"] is None
    assert captured["gain_warning_share"] == 0.5
    assert captured["iteration_cap"] is True


def test_no_iteration_cap_reaches_the_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: Any = {}
    monkeypatch.setattr(autotuner_main, "AutotunerArguments", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr("sys.argv", ["discopop_autotuner", "--no-iteration-cap"])
    autotuner_main.parse_args()
    assert captured["iteration_cap"] is False


def test_negative_time_budget_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["discopop_autotuner", "--time-budget", "-5"])
    with pytest.raises(SystemExit):
        autotuner_main.parse_args()


def test_search_time_limit_reaches_the_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: Any = {}
    monkeypatch.setattr(autotuner_main, "AutotunerArguments", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr("sys.argv", ["discopop_autotuner"])
    autotuner_main.parse_args()
    assert captured["search_time_limit"] is None
    monkeypatch.setattr("sys.argv", ["discopop_autotuner", "--search-time-limit", "0"])
    autotuner_main.parse_args()
    assert captured["search_time_limit"] == 0


def test_negative_search_time_limit_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["discopop_autotuner", "--search-time-limit", "-1"])
    with pytest.raises(SystemExit):
        autotuner_main.parse_args()
