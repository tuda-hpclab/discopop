# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""Several suggestions repaired at the same time: only the agents overlap, never the builds, and what is in
patch_generator/ afterwards is what results.json says. Agent and autotuner are replaced; the gates are real."""

import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Tuple

import pytest

from discopop_library.PatchGenerator import diffs
from discopop_library.PatchRepair import compilation, llm_backends
from discopop_library.PatchRepair import loop as repair_loop
from discopop_library.PatchRepair import repair
from discopop_library.PatchRepair.PatchRepairArguments import PatchRepairArguments
from discopop_library.PatchRepair.candidates import Candidate
from discopop_library.PatchRepair.compilation import CompileOutcome, CompileReport
from discopop_library.PatchRepair.patching import canonicalize, canonicalize_delta
from discopop_library.PatchRepair.patchset import PatchEntry, PatchSet
from discopop_library.PatchRepair.results import STATUS_REPAIRED, ProgressReporter, ResultsWriter

WAIT = 20


class _Module:
    NAME = "claude"

    @staticmethod
    def new_session_id() -> str:
        return "s"


class _Project:
    """Suggestions 1..n, each with a patch of its own file that does not build."""

    def __init__(self, path: Path, count: int, monkeypatch: pytest.MonkeyPatch, **settings: Any) -> None:
        self.path = path
        self.ids = list(range(1, count + 1))
        for sid in self.ids:
            (path / f"x{sid}.cpp").write_text("int a;\nint b;\nint c;\n")
            directory = path / "patch_generator" / str(sid)
            directory.mkdir(parents=True)
            (directory / f"{sid}.patch").write_text(self.diff(sid, "broken(i)"))
        (path / "FileMapping.txt").write_text("".join(f"{sid}\t{path}/x{sid}.cpp\n" for sid in self.ids))
        self.arguments = PatchRepairArguments.__new__(PatchRepairArguments)
        values: Dict[str, Any] = dict(
            dot_dp_path=str(path),
            patch_generator_path=str(path / "patch_generator"),
            patch_repair_path=str(path / "patch_repair"),
            prompts=1,
            retries=0,
            max_attempts=6,
            max_repairs=0,
            agent_error_retries=0,
            agent_jobs=4,
            agent_timeout=WAIT,
            prompt_dir=None,
            context_lines=60,
            max_error_chars=8000,
            max_prompt_chars=60000,
            dry_run=False,
            configuration="tiny",
            thread_count=1,
            log_level="WARNING",
        )
        for name, value in {**values, **settings}.items():
            setattr(self.arguments, name, value)
        self.original = self.patches()
        (path / "patch_repair").mkdir()
        self.results = ResultsWriter(str(path / "patch_repair" / "results.json"))
        self.asked: List[int] = []
        self.building = 0
        self.overlapped = False
        self.agent: Callable[[int, Any], None] = lambda sid, cancel: None
        self.build: Callable[[int], bool] = lambda sid: True
        monkeypatch.setattr(llm_backends, "for_profile", lambda profile: _Module)
        monkeypatch.setattr(llm_backends, "run_agent", self._run_agent)
        monkeypatch.setattr(repair_loop, "run_compile_check", self._check)

    @staticmethod
    def diff(sid: int, clause: str) -> str:
        name = f"x{sid}.cpp"
        added = f"+#pragma omp parallel for {clause}\n"
        return f"--- a/{name}\n+++ b/{name}\n@@ -1,3 +1,4 @@\n int a;\n{added} int b;\n int c;\n"

    def patches(self) -> Dict[int, str]:
        return {s: (self.path / "patch_generator" / str(s) / f"{s}.patch").read_text() for s in self.ids}

    def _run_agent(self, module: Any, profile: Any, prompt: str, **kwargs: Any) -> llm_backends.Invocation:
        sid = next(s for s in self.ids if f"x{s}.cpp" in prompt)
        self.asked.append(sid)
        self.agent(sid, kwargs["cancel"])
        text = f"===BEGIN PATCH {sid}===\n{self.diff(sid, 'private(i)')}===END PATCH {sid}===\n"
        return llm_backends.Invocation(returncode=0, text=text)

    def _check(self, arguments: Any, ids: List[int], cancel: Any = None) -> CompileReport:
        self.building += 1
        self.overlapped |= self.building > 1
        try:
            assert "private(i)" in self.patches()[ids[0]]
            time.sleep(0.02)
            built = self.build(ids[0])
        finally:
            self.building -= 1
        return CompileReport(True, {ids[0]: CompileOutcome(ids[0], built)})

    def run(self) -> Tuple[int, int, int]:
        report = CompileReport(True, {s: CompileOutcome(s, False, stderr="x.cpp:2: error: e") for s in self.ids})
        candidates = [Candidate(s, "yes") for s in self.ids]
        return repair._repair_all(self.arguments, candidates, report, ProgressReporter(), self.results, {})

    def check_consistent(self) -> List[int]:
        """The repaired ids; every other patch is as it was."""
        path = Path(self.results.path)
        recorded = json.loads(path.read_text())["suggestions"] if path.exists() else {}
        repaired = sorted(int(s) for s, record in recorded.items() if record["status"] == STATUS_REPAIRED)
        assert sorted(s for s, text in self.patches().items() if text != self.original[s]) == repaired
        return repaired


def test_agents_overlap_and_builds_do_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _Project(tmp_path, 4, monkeypatch)
    # passes only if four agents wait here together
    barrier = threading.Barrier(4)

    def agent(sid: int, cancel: threading.Event) -> None:
        barrier.wait(WAIT)

    project.agent = agent
    project.build = lambda sid: sid != 2
    assert project.run() == (3, 1, 0)
    assert not project.overlapped
    assert project.check_consistent() == [1, 3, 4]


@pytest.mark.parametrize("delta", [False, True])
def test_patches_of_the_same_file_do_not_mix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delta: bool) -> None:
    """The diffs are derived at the same time, outside of the build lock: each from its own code, and without a
    temporary file in the project, which the build of another suggestion would copy."""
    source = tmp_path / "x.cpp"
    source.write_text("".join(f"int v{line};\n" for line in range(1, 41)))

    def patch_set(position: int, clause: str) -> PatchSet:
        context = [f" int v{line};\n" for line in range(position - 2, position + 4)]
        hunk = f"@@ -{position - 2},6 +{position - 2},7 @@\n"
        text = "--- a/x.cpp\n+++ b/x.cpp\n" + hunk + "".join(context[:3])
        text += f"+#pragma omp parallel for {clause}\n" + "".join(context[3:])
        return PatchSet(position, {1: PatchEntry(1, text, source)})

    # every modified file is written before the first diff reads one
    barrier = threading.Barrier(4)
    in_project: List[str] = []

    def run(*args: Any, **kwargs: Any) -> Any:
        barrier.wait(WAIT)
        in_project.extend(p.name for p in tmp_path.iterdir() if p != source)
        barrier.wait(WAIT)
        return subprocess.run(*args, **kwargs)

    monkeypatch.setattr(diffs, "subprocess", SimpleNamespace(run=run, PIPE=subprocess.PIPE))

    def derive(position: int) -> str:
        fixed = patch_set(position, f"private(p{position})")
        if not delta:
            return canonicalize(fixed).entries[1].text
        change = (
            f"--- a/x.cpp\n+++ b/x.cpp\n@@ -{position},3 +{position},3 @@\n int v{position};\n"
            f"-#pragma omp parallel for broken\n+#pragma omp parallel for private(p{position})\n int v{position + 1};\n"
        )
        result = canonicalize_delta(patch_set(position, "broken"), {1: change})
        assert result is not None
        return result.entries[1].text

    positions = [5, 14, 23, 32]
    with ThreadPoolExecutor(4) as pool:
        texts = list(pool.map(derive, positions))
    for position, text in zip(positions, texts):
        added = [line for line in text.splitlines() if line.startswith("+#")]
        assert added == [f"+#pragma omp parallel for private(p{position})"]
        assert f"@@ -{position - 2},6 " in text
        assert "+++ " + str(source) + ".discopop_patch_generator.temp\t" in text
    assert in_project == []


@pytest.mark.parametrize("jobs", [0, 1, 4])
def test_max_repairs_holds_exactly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: int) -> None:
    project = _Project(tmp_path, 6, monkeypatch, agent_jobs=jobs, max_repairs=2)
    assert project.run()[0] == 2
    assert len(project.check_consistent()) == 2


def test_a_repair_finished_while_the_run_stops_is_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopped after the first record, while a second repair is accepted and a third agent still works."""
    project = _Project(tmp_path, 3, monkeypatch, agent_jobs=3)
    first_recorded = threading.Event()
    accepted = threading.Event()

    def agent(sid: int, cancel: threading.Event) -> None:
        if sid == 2:
            assert first_recorded.wait(WAIT)
        if sid == 3:
            assert cancel.wait(WAIT)
            raise llm_backends.Cancelled()

    def build(sid: int) -> bool:
        if sid == 2:
            accepted.set()
        return True

    record = project.results.record

    def interrupt_after_the_first(entry: Any) -> None:
        record(entry)
        if entry.suggestion_id == 1:
            first_recorded.set()
            assert accepted.wait(WAIT)
            raise KeyboardInterrupt

    project.agent, project.build = agent, build
    monkeypatch.setattr(project.results, "record", interrupt_after_the_first)
    with pytest.raises(KeyboardInterrupt):
        project.run()
    assert project.check_consistent() == [1, 2]


def test_a_build_ended_by_the_stop_says_nothing_about_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _Project(tmp_path, 1, monkeypatch)
    shared = repair_loop.SharedRun()

    def build(sid: int) -> bool:
        shared.cancel.set()
        return False

    project.build = build
    monkeypatch.setattr(repair_loop, "SharedRun", lambda **_kwargs: shared)
    with pytest.raises(llm_backends.Cancelled):
        project.run()
    assert project.check_consistent() == [] and not project.results.records


def test_transcripts_of_an_earlier_run_are_gone_before_the_first_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build copies .discopop: nothing may be deleted there while others work."""
    project = _Project(tmp_path, 2, monkeypatch, agent_jobs=1)
    old = [tmp_path / "patch_repair" / "attempts" / str(sid) / "7" for sid in project.ids]
    for path in old:
        path.mkdir(parents=True)
    project.agent = lambda sid, cancel: pytest.fail("too late") if any(p.exists() for p in old) else None
    assert project.run()[0] == 2


@pytest.mark.parametrize("ends_by_itself", [True, False])
def test_a_cancelled_autotuner_is_interrupted(tmp_path: Path, ends_by_itself: bool) -> None:
    marker = tmp_path / "marker"
    code = (
        "import signal, sys, time\n"
        "def stop(*_): open(sys.argv[1] + '.interrupted', 'w').close(); sys.exit(0)\n"
        "signal.signal(signal.SIGINT, stop)\n"
        "open(sys.argv[1], 'w').close()\n"
        f"time.sleep({0.5 if ends_by_itself else 600})\n"
    )
    cancel = threading.Event()

    def cancel_once_started() -> None:
        while not marker.exists():
            time.sleep(0.01)
        cancel.set()

    threading.Thread(target=cancel_once_started).start()
    with pytest.raises(llm_backends.Cancelled):
        compilation._run_autotuner([sys.executable, "-c", code, str(marker)], str(tmp_path), None, cancel)
    assert Path(str(marker) + ".interrupted").exists() is not ends_by_itself


def test_an_autotuner_that_can_be_cancelled_returns_its_output(tmp_path: Path) -> None:
    code = "import sys; print('out', flush=True); print('err', file=sys.stderr); sys.exit(3)"
    done = compilation._run_autotuner([sys.executable, "-c", code], str(tmp_path), None, threading.Event())
    assert (done.returncode, done.stdout.split()) == (3, ["out", "err"])
