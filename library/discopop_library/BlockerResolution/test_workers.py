# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Several suggestions checked at the same time, and how such a run ends early."""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, List, Optional, Tuple

import pytest

from discopop_library.BlockerResolution import run as run_module
from discopop_library.BlockerResolution.BlockerResolutionArguments import BlockerResolutionArguments
from discopop_library.BlockerResolution.check import AgentReply, CheckCancelled
from discopop_library.BlockerResolution.conftest import APPROVED_SOURCE, Project, json_answer
from discopop_library.BlockerResolution.results import Results
from discopop_library.BlockerResolution.test_run import _arguments, _dot_discopop
from discopop_library.BlockerResolution.workers import run_jobs
from discopop_library.PatchRepair import llm_backends
from discopop_library.PatchRepair.llm_backends import base

REJECTION = json_answer(verdict="rejected", reason="no")
WAIT = 20


def _project_with_loops(project: Project, ids: List[int]) -> Path:
    """a .discopop directory with one unsure suggestion per id, which differ in what the agent is shown"""
    dot = _dot_discopop(project, ids)
    path = dot / "explorer" / "unsure_suggestions.json"
    data = json.loads(path.read_text())
    for entry in data["suggestions"]:
        entry["pragma"] += " private(p" + str(entry["pattern_id"]) + ")"
    path.write_text(json.dumps(data))
    return dot


def _events(dot: Path) -> List[Tuple[str, Optional[int]]]:
    lines = (dot / "blocker_resolution" / "progress.jsonl").read_text().splitlines()
    return [(e["event"], e.get("pattern_id")) for e in map(json.loads, lines)]


def test_suggestions_are_checked_at_the_same_time(project: Project) -> None:
    dot = _project_with_loops(project, [5, 6, 7])
    # passes only if three agents wait here together
    barrier = threading.Barrier(3)

    def agent(prompt: str, session: Optional[str], workdir: str) -> AgentReply:
        barrier.wait(WAIT)
        return AgentReply(REJECTION, True)

    assert run_module.run(_arguments(dot, agent_jobs=3), lambda mode: agent) == 0
    results = json.loads((dot / "blocker_resolution" / "results.json").read_text())
    assert [(s["pattern_id"], s["state"]) for s in results["suggestions"]] == [(i, "rejected") for i in (5, 6, 7)]
    assert results["agent_jobs"] == 3
    events = _events(dot)
    assert events[0][0] == "start" and events[-1][0] == "end"
    assert sorted(events[1:4]) == [("check", 5), ("check", 6), ("check", 7)]
    assert sorted(events[4:-1]) == [("done", 5), ("done", 6), ("done", 7)]
    for i in (5, 6, 7):
        prompt = (dot / "blocker_resolution" / "transcripts" / str(i) / "check_1_0_prompt.txt").read_text()
        assert "private(p" + str(i) + ")" in prompt


@pytest.mark.parametrize("jobs, most", [(1, 1), (2, 2)])
def test_no_more_agents_than_allowed(project: Project, jobs: int, most: int) -> None:
    dot = _project_with_loops(project, [5, 6, 7, 8])
    lock = threading.Lock()
    running: List[int] = [0, 0]

    def agent(prompt: str, session: Optional[str], workdir: str) -> AgentReply:
        with lock:
            running[0] += 1
            running[1] = max(running)
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return AgentReply(REJECTION, True)

    assert run_module.run(_arguments(dot, agent_jobs=jobs), lambda mode: agent) == 0
    assert running[0] == 0 and running[1] <= most
    if jobs == 1:
        assert [e for e in _events(dot) if e[1] is not None] == [
            (kind, i) for i in (5, 6, 7, 8) for kind in ("check", "done")
        ]


def test_a_changed_project_ends_the_other_checks(project: Project) -> None:
    dot = _project_with_loops(project, [5, 6, 7])
    both = threading.Barrier(2)
    asked: List[str] = []

    def agent(prompt: str, session: Optional[str], workdir: str) -> AgentReply:
        asked.append(prompt)
        both.wait(WAIT)
        if "private(p5)" in prompt:
            (project.root / "code.cpp").write_text(APPROVED_SOURCE)
        return AgentReply(REJECTION, True)

    assert run_module.run(_arguments(dot, agent_jobs=2, review=False), lambda mode: agent) == 2
    assert _events(dot)[-1][0] == "aborted"
    # the third check never started: with one agent waiting for it, the barrier would break
    assert len(asked) == 2


def test_an_interrupted_run_stops_its_agents(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop while two agents work: both processes end, nothing is asked again, finished checks keep their result"""
    dot = _project_with_loops(project, [5, 6, 7])
    asked: List[str] = []
    working = threading.Barrier(2)

    class Sleeper:
        NAME = "claude"

        @staticmethod
        def new_session_id() -> None:
            return None

        @staticmethod
        def build_argv(profile: Any, prompt: str, *args: Any, **kwargs: Any) -> List[str]:
            asked.append(prompt)
            if "private(p5)" in prompt:
                return [sys.executable, "-c", "print('x')"]
            working.wait(WAIT)
            return [sys.executable, "-c", "import time; time.sleep(600)"]

        @staticmethod
        def parse_events(raw: str) -> Any:
            return {**base.empty_parse(), "text": REJECTION}

    monkeypatch.setattr(llm_backends, "for_profile", lambda profile: Sleeper)
    record = Results.record

    def interrupt_after_the_first(self: Any, *args: Any, **kwargs: Any) -> None:
        record(self, *args, **kwargs)
        while len(asked) < 3:
            time.sleep(0.01)
        raise KeyboardInterrupt

    monkeypatch.setattr(Results, "record", interrupt_after_the_first)
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run_module.run(_arguments(dot, agent_jobs=3, backend="claude", discopop_tools=False))
    assert time.monotonic() - started < WAIT
    assert len(asked) == 3
    results = json.loads((dot / "blocker_resolution" / "results.json").read_text())
    assert [s["pattern_id"] for s in results["suggestions"]] == [5]


def test_a_call_without_an_answer_is_repeated_after_a_delay(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_module, "AGENT_ERROR_DELAY", 0.1)
    dot = _project_with_loops(project, [5])
    times: List[float] = []

    def agent(prompt: str, session: Optional[str], workdir: str) -> AgentReply:
        times.append(time.monotonic())
        return AgentReply("", False, "overloaded")

    assert run_module.run(_arguments(dot), lambda mode: agent) == 1
    first, second = times[1] - times[0], times[2] - times[1]
    assert first >= 0.1 and second >= 0.2


def test_an_error_of_a_worker_is_raised_after_the_others_ended() -> None:
    cancel = threading.Event()
    ended: List[int] = []

    def work(item: int, emit: Any) -> int:
        if item == 0:
            raise ValueError("broken")
        cancel.wait(WAIT)
        ended.append(item)
        raise CheckCancelled()

    with pytest.raises(ValueError, match="broken"):
        list(run_jobs([0, 1], work, 2, lambda event, **fields: None, cancel))
    assert cancel.is_set() and ended in ([1], [])


def test_closing_the_generator_drops_what_has_not_started() -> None:
    cancel = threading.Event()
    started: List[int] = []

    def work(item: int, emit: Any) -> int:
        started.append(item)
        if item:
            cancel.wait(WAIT)
        return item

    with contextlib.closing(run_jobs(range(10), work, 2, lambda event, **fields: None, cancel)) as finished:
        assert next(iter(finished)) == (0, 0)
    assert len(started) <= 3


@pytest.mark.parametrize("helper", [False, True])
def test_the_timeout_holds_for_a_call_that_can_be_cancelled(tmp_path: Path, helper: bool) -> None:
    """also if a process the agent started outlives it and holds its output open"""
    code = "import subprocess, sys, time; print('partial', flush=True); "
    if helper:
        code += f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep({WAIT})']); "
    code += "time.sleep(600)"

    class Module:
        NAME = "x"

        @staticmethod
        def build_argv(*args: Any, **kwargs: Any) -> List[str]:
            return [sys.executable, "-c", code]

        @staticmethod
        def parse_events(raw: str) -> Any:
            return {**base.empty_parse(), "text": raw}

    started = time.monotonic()
    reply = llm_backends.run_agent(Module, {}, "p", str(tmp_path), timeout=1.5, cancel=threading.Event())
    assert time.monotonic() - started < WAIT / 2
    assert reply.timed_out and not reply.ok and reply.raw.strip() == "partial"


def test_a_negative_number_of_agents_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="agent-jobs"):
        BlockerResolutionArguments(log_level="WARNING", write_log=False, dot_dp_path=str(tmp_path), agent_jobs=-1)
