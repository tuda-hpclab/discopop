# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services import apply_suggestions as service
from discopop_library.ProjectManager.services.patches import applied_suggestions
from discopop_library.ProjectManager.services.apply_transaction import (
    interrupted_operation,
    recover_interrupted,
    running_operation,
)
from discopop_library.ProjectManager.services.patches import applied_state
from discopop_library.ProjectManager.services.source_changes import (
    changed_after,
    last_source_change,
    record_source_change,
)

SOURCE = "int a() {\n  int x = 0;\n  return x;\n}\n\nint b() {\n  int y = 0;\n  return y;\n}\n"
SECOND = "int c() {\n  int z = 0;\n  return z;\n}\n"
EDITS = {"1": ("  int x = 0;", "  int x = 1;"), "2": ("  int y = 0;", "  int y = 2;")}


def _write_patch(dot_dp: Path, suggestion: str, file_id: int, target: Path, before: str, after: str) -> None:
    modified = target.parent / (target.name + ".modified")
    modified.write_text(target.read_text().replace(before, after))
    diff = subprocess.run(["diff", "-Naru", str(target), str(modified)], stdout=subprocess.PIPE).stdout
    modified.unlink()
    directory = dot_dp / "patch_generator" / suggestion
    directory.mkdir(parents=True, exist_ok=True)
    (directory / (str(file_id) + ".patch")).write_bytes(diff)


def make_patch_project(tmp_path: Path, *, with_outside: bool = False) -> ProjectManagerArguments:
    """A project with main.c and two suggestions (1: ``x = 1``, 2: ``y = 2``) that patch different functions; with
    ``with_outside`` a third suggestion patches a file outside of the project."""
    root = tmp_path / "project"
    root.mkdir()
    arguments = make_arguments(root)
    source = root / "main.c"
    source.write_text(SOURCE)
    dot_dp = root / ".discopop"
    mapping = f"1\t{source}\n"
    for suggestion, (before, after) in EDITS.items():
        _write_patch(dot_dp, suggestion, 1, source, before, after)
    if with_outside:
        outside = tmp_path / "outside" / "other.c"
        outside.parent.mkdir()
        outside.write_text(SECOND)
        mapping += f"2\t{outside}\n"
        _write_patch(dot_dp, "3", 2, outside, "  int z = 0;", "  int z = 3;")
    (dot_dp / "FileMapping.txt").write_text(mapping)
    (dot_dp / "line_mapping.json").write_text(json.dumps({"1": {str(i): i for i in range(1, 12)}, "2": {"1": 1}}))
    return arguments


@pytest.fixture
def project(tmp_path: Path) -> ProjectManagerArguments:
    return make_patch_project(tmp_path)


def source_of(arguments: ProjectManagerArguments) -> str:
    return (Path(arguments.project_root) / "main.c").read_text()


def test_the_suggestions_with_a_patch_are_applicable(project: ProjectManagerArguments) -> None:
    assert service.applicable_ids(project.dot_dp) == ["1", "2"]
    assert applied_suggestions(project.dot_dp) == []


def test_the_preview_is_the_combined_diff_and_writes_nothing(project: ProjectManagerArguments) -> None:
    before = source_of(project)
    result = service.preview(project, ["2", "1"])
    assert result.files == ("main.c",)
    assert "-  int x = 0;\n+  int x = 1;\n" in result.diff
    assert "-  int y = 0;\n+  int y = 2;\n" in result.diff
    assert result.diff.startswith("--- a/main.c\n+++ b/main.c\n")
    assert not result.failed and not result.outside and not result.problems()
    assert source_of(project) == before
    assert applied_suggestions(project.dot_dp) == []
    assert not os.path.exists(os.path.join(project.dot_dp, "project", "source_changes.json"))


def test_the_preview_reports_a_patch_the_sources_reject(project: ProjectManagerArguments) -> None:
    (Path(project.project_root) / "main.c").write_text("int main() { return 42; }\n")
    result = service.preview(project, ["1"])
    assert result.failed == ("1",) and result.diff == ""
    assert "1" in result.problems()


def test_apply_writes_the_sources_and_undo_restores_them(project: ProjectManagerArguments) -> None:
    original = source_of(project)
    outcome = service.apply_selection(project, ["2", "1"])
    assert outcome.ok and outcome.applied == ["1", "2"]
    assert "int x = 1;" in source_of(project) and "int y = 2;" in source_of(project)
    assert applied_suggestions(project.dot_dp) == ["1", "2"]
    assert service.applicable_ids(project.dot_dp) == []
    assert last_source_change(project.dot_dp) is not None

    undone = service.undo_applied(project)
    assert undone.ok and set(undone.undone) == {"1", "2"}
    assert source_of(project) == original
    assert applied_suggestions(project.dot_dp) == []


def test_applying_an_applied_suggestion_again_does_nothing(project: ProjectManagerArguments) -> None:
    service.apply_selection(project, ["1"])
    applied_text = source_of(project)
    again = service.apply_selection(project, ["1"])
    assert again.result is None and again.message() == service.NOTHING_TO_APPLY
    assert source_of(project) == applied_text
    # the preview leaves it out as well
    assert service.preview(project, ["1"]).already_applied == ("1",)


def test_a_rejected_patch_is_a_failure_and_leaves_the_sources(project: ProjectManagerArguments) -> None:
    (Path(project.project_root) / "main.c").write_text("int main() { return 42; }\n")
    outcome = service.apply_selection(project, ["1"])
    assert not outcome.ok and outcome.result is not None and outcome.result.failed == ["1"]
    # no claim the code is unmodified without checking: it was put back, and the message says so
    assert outcome.message().startswith("Nothing was changed.") and "UNMODIFIED" not in outcome.message()
    assert "int main() { return 42; }" in source_of(project)
    assert last_source_change(project.dot_dp) is None


def test_undo_without_applied_suggestions_does_nothing(project: ProjectManagerArguments) -> None:
    outcome = service.undo_applied(project)
    assert outcome.ok and outcome.undone == () and outcome.message() == "Nothing was applied."
    assert last_source_change(project.dot_dp) is None


def test_undo_reports_what_cannot_be_reverted(project: ProjectManagerArguments) -> None:
    service.apply_selection(project, ["1"])
    (Path(project.project_root) / "main.c").write_text("int main() { return 42; }\n")
    outcome = service.undo_applied(project)
    assert not outcome.ok and outcome.remaining == ("1",) and outcome.failed == ("1",)
    assert "Nothing was changed" in outcome.message() and "1" in outcome.message()
    assert applied_suggestions(project.dot_dp) == ["1"]


def test_patches_outside_the_project_need_a_confirmation(tmp_path: Path) -> None:
    arguments = make_patch_project(tmp_path, with_outside=True)
    outside_file = tmp_path / "outside" / "other.c"
    preview = service.preview(arguments, ["1", "3"])
    assert list(preview.outside) == ["3"] and str(outside_file) in preview.outside["3"]
    assert "outside the project" in preview.problems()

    refused = service.apply_selection(arguments, ["3"])
    assert not refused.ok and refused.result is not None and refused.result.refused == ["3"]
    assert outside_file.read_text() == SECOND

    allowed = service.apply_selection(arguments, ["3"], allow_outside_project=True)
    assert allowed.ok and "int z = 3;" in outside_file.read_text()
    assert service.undo_applied(arguments).ok
    assert outside_file.read_text() == SECOND


def test_the_autotuners_best_combination_leaves_out_what_cannot_be_applied(project: ProjectManagerArguments) -> None:
    results = Path(project.dot_dp) / "auto_tuner" / "results.json"
    results.parent.mkdir()
    results.write_text(json.dumps({"cfg": {"applied_suggestions": ["2", "1", "99"]}}))
    assert service.autotuner_best(project.dot_dp, "cfg") == ["1", "2"]
    assert service.autotuner_best(project.dot_dp, "other") == []
    assert service.autotuner_best(project.dot_dp, None) == []
    service.apply_selection(project, ["1"])
    assert service.autotuner_best(project.dot_dp, "cfg") == ["2"]


# ---- the warning about uncommitted changes ----


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-C", str(root), *args],
        check=True,
        capture_output=True,
    )


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def test_no_warning_outside_a_git_repository(tmp_path: Path) -> None:
    assert service.uncommitted_changes_warning(str(tmp_path)) is None


@needs_git
def test_the_warning_names_uncommitted_changes_only(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "main.c").write_text("int a;\n")
    _git(tmp_path, "add", "main.c")
    _git(tmp_path, "commit", "-q", "-m", "init")
    assert service.uncommitted_changes_warning(str(tmp_path)) is None
    # untracked files (.discopop, builds) are not at risk
    (tmp_path / "untracked.txt").write_text("x")
    assert service.uncommitted_changes_warning(str(tmp_path)) is None
    (tmp_path / "main.c").write_text("int b;\n")
    warning: Optional[str] = service.uncommitted_changes_warning(str(tmp_path))
    assert warning is not None and "1 uncommitted change" in warning


# ---- what the stages show afterwards ----


def test_agent_approved_suggestions_are_recognised() -> None:
    from discopop_library.ProjectManager.services.suggestions import SuggestionInfo

    infos = [SuggestionInfo("1"), SuggestionInfo("2", agent_approved=True)]
    assert service.agent_approved_ids(infos, ["1", "2", "3"]) == ["2"]


BIG = "".join(f"line{i}\n" for i in range(1, 61))


def killed_transaction(dot_dp: str, action: str, ids: List[str], targets: List[str]) -> object:
    """Start a transaction that this process does not continue: its marker stays (what a kill leaves behind)."""
    from discopop_library.ProjectManager.services.apply_transaction import Transaction

    transaction = Transaction(dot_dp, action, ids, targets)
    transaction.abandon()
    return transaction


def marker_of(dot_dp: str) -> Dict[str, Any]:
    from discopop_library.ProjectManager.services.apply_transaction import MARKER_FILE

    with open(os.path.join(dot_dp, MARKER_FILE)) as f:
        return dict(json.load(f))


def write_marker(dot_dp: str, **changes: Any) -> None:
    from discopop_library.ProjectManager.services.apply_transaction import MARKER_FILE

    marker = marker_of(dot_dp)
    marker.update(changes)
    with open(os.path.join(dot_dp, MARKER_FILE), "w") as f:
        json.dump(marker, f)


def files_of(directory: Path) -> List[str]:
    return sorted(p.name for p in directory.iterdir() if p.is_file())


def make_two_hunk_project(tmp_path: Path) -> ProjectManagerArguments:
    """Suggestion 1 changes line 5 and line 55; the sources have line 55 changed already, so its second hunk is
    rejected while the first one applies."""
    root = tmp_path / "project"
    root.mkdir()
    arguments = make_arguments(root)
    source = root / "main.c"
    source.write_text(BIG)
    dot_dp = root / ".discopop"
    modified = root / "m"
    modified.write_text(BIG.replace("line5\n", "LINE5\n").replace("line55\n", "LINE55\n"))
    diff = subprocess.run(["diff", "-Naru", str(source), str(modified)], stdout=subprocess.PIPE).stdout
    modified.unlink()
    (dot_dp / "patch_generator" / "1").mkdir(parents=True)
    (dot_dp / "patch_generator" / "1" / "1.patch").write_bytes(diff)
    (dot_dp / "FileMapping.txt").write_text(f"1\t{source}\n")
    (dot_dp / "line_mapping.json").write_text(json.dumps({"1": {str(i): i for i in range(1, 70)}}))
    source.write_text(BIG.replace("line55\n", "changed55\n"))
    return arguments


def test_a_patch_with_a_rejected_hunk_leaves_the_file_as_it_was(tmp_path: Path) -> None:
    arguments = make_two_hunk_project(tmp_path)
    source = Path(arguments.project_root) / "main.c"
    before = source.read_text()
    mtime = source.stat().st_mtime_ns
    outcome = service.apply_selection(arguments, ["1"])
    assert not outcome.ok and not outcome.committed and outcome.applied == []
    assert source.read_text() == before and source.stat().st_mtime_ns == mtime
    assert files_of(source.parent) == ["main.c"]  # no .rej, no .orig
    assert applied_suggestions(arguments.dot_dp) == []
    assert last_source_change(arguments.dot_dp) is None
    assert outcome.message().startswith("Nothing was changed.") and "UNMODIFIED" not in outcome.message()
    # the preview says so before anything is written
    assert service.preview(arguments, ["1"]).failed == ("1",)
    assert files_of(source.parent) == ["main.c"]


def test_a_failing_second_file_puts_the_first_one_back(project: ProjectManagerArguments) -> None:
    root = Path(project.project_root)
    other = root / "other.c"
    other.write_text(SECOND)
    dot_dp = Path(project.dot_dp)
    (dot_dp / "FileMapping.txt").write_text(f"1\t{root / 'main.c'}\n2\t{other}\n")
    _write_patch(dot_dp, "4", 1, root / "main.c", "  int x = 0;", "  int x = 7;")
    _write_patch(dot_dp, "4", 2, other, "  int z = 0;", "  int z = 4;")
    other.write_text(SECOND.replace("int z = 0;", "int z = 99;"))
    before = (source_of(project), other.read_text())
    outcome = service.apply_selection(project, ["4"])
    assert not outcome.ok and (source_of(project), other.read_text()) == before
    assert files_of(root) == ["main.c", "other.c"]
    assert applied_suggestions(project.dot_dp) == []
    # one failing suggestion of two: none is applied
    both = service.apply_selection(project, ["1", "4"])
    assert not both.ok and source_of(project) == before[0] and applied_suggestions(project.dot_dp) == []


def test_backup_files_the_user_had_are_kept_and_new_ones_removed(project: ProjectManagerArguments) -> None:
    source = Path(project.project_root) / "main.c"
    # shifted lines: patch applies the hunks with an offset and writes main.c.orig
    source.write_text("// comment\n// comment\n" + SOURCE)
    (source.parent / "main.c.orig").write_text("USER BACKUP\n")
    (source.parent / "main.c.rej").write_text("USER REJECTS\n")
    assert service.apply_selection(project, ["1"]).ok
    assert files_of(source.parent) == ["main.c", "main.c.orig", "main.c.rej"]
    assert (source.parent / "main.c.orig").read_text() == "USER BACKUP\n"
    assert (source.parent / "main.c.rej").read_text() == "USER REJECTS\n"
    assert service.undo_applied(project).ok
    assert (source.parent / "main.c.orig").read_text() == "USER BACKUP\n"
    assert source.read_text() == "// comment\n// comment\n" + SOURCE


def test_no_backup_files_are_left_without_a_user_backup(project: ProjectManagerArguments) -> None:
    source = Path(project.project_root) / "main.c"
    source.write_text("// comment\n// comment\n" + SOURCE)
    assert service.apply_selection(project, ["1"]).ok
    assert files_of(source.parent) == ["main.c"]
    assert service.undo_applied(project).ok
    assert files_of(source.parent) == ["main.c"]


def test_single_suggestions_can_be_undone(project: ProjectManagerArguments) -> None:
    service.apply_selection(project, ["1", "2"])
    outcome = service.undo_applied(project, ["2"])
    assert outcome.ok and outcome.undone == ("2",) and outcome.remaining == ("1",)
    assert "int x = 1;" in source_of(project) and "int y = 0;" in source_of(project)


def test_a_failed_undo_changes_nothing_and_leaves_no_rejects(project: ProjectManagerArguments) -> None:
    service.apply_selection(project, ["1", "2"])
    source = Path(project.project_root) / "main.c"
    source.write_text(source.read_text().replace("int y = 2;", "int y = 5;"))
    before = source.read_text()
    outcome = service.undo_applied(project)
    assert not outcome.ok and outcome.failed == ("2",)
    assert source.read_text() == before and files_of(source.parent) == ["main.c"]
    assert applied_suggestions(project.dot_dp) == ["1", "2"]


def test_the_working_directory_is_not_changed(project: ProjectManagerArguments, tmp_path: Path) -> None:
    here = os.getcwd()
    service.preview(project, ["1"])
    service.apply_selection(project, ["1"])
    service.undo_applied(project)
    assert os.getcwd() == here


# ---- what the stages show afterwards ----


def _set_applied(dot_dp: str, ids: List[str]) -> None:
    path = Path(dot_dp, "patch_applicator", "applied_suggestions.json")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"applied": ids}))


def test_apply_then_undo_leaves_nothing_stale(project: ProjectManagerArguments) -> None:
    dot_dp = project.dot_dp
    before_all = 1.0  # something made before the first change
    service.apply_selection(project, ["1"])
    assert changed_after(dot_dp, before_all)  # made without it: stale now
    service.undo_applied(project)
    # made before the apply: the sources are the same again
    assert not changed_after(dot_dp, before_all)
    assert not changed_after(dot_dp, None)


def test_something_made_while_suggestions_were_applied_is_stale_after_the_undo(
    project: ProjectManagerArguments,
) -> None:
    dot_dp = project.dot_dp
    service.apply_selection(project, ["1"])
    applied_at = last_source_change(dot_dp)
    assert applied_at is not None
    assert not changed_after(dot_dp, applied_at + 1e-3)  # a build made after the apply
    service.undo_applied(project)
    undone_at = last_source_change(dot_dp)
    assert undone_at is not None and undone_at > applied_at
    assert changed_after(dot_dp, (applied_at + undone_at) / 2)


def test_a_change_made_by_the_command_line_counts(project: ProjectManagerArguments) -> None:
    dot_dp = project.dot_dp
    assert not changed_after(dot_dp, 100.0)
    _set_applied(dot_dp, ["1"])
    os.utime(Path(dot_dp, "patch_applicator", "applied_suggestions.json"), (500.0, 500.0))
    assert changed_after(dot_dp, 100.0)  # made before the command line applied it
    assert not changed_after(dot_dp, 600.0)  # made after it


def test_the_journal_keeps_the_state_before_the_first_change(project: ProjectManagerArguments) -> None:
    dot_dp = project.dot_dp
    first = applied_state(dot_dp)
    _set_applied(dot_dp, ["2"])
    record_source_change(dot_dp, "apply", ["2"], first, when=200.0)
    assert changed_after(dot_dp, 100.0) and not changed_after(dot_dp, 300.0)
    _set_applied(dot_dp, [])
    record_source_change(dot_dp, "undo", ["2"], applied_state(dot_dp), when=400.0)
    assert not changed_after(dot_dp, 100.0) and changed_after(dot_dp, 300.0)


# ---- changes the stage did not make ----


def _cli(arguments: ProjectManagerArguments, **kwargs: object) -> None:
    from discopop_library.PatchApplicator.PatchApplicatorArguments import PatchApplicatorArguments
    from discopop_library.PatchApplicator.patch_applicator import run_with_result

    values: Dict[str, Any] = dict(apply=[], rollback=[], clear=False, load=False, list=False)
    values.update(kwargs)
    run_with_result(
        PatchApplicatorArguments(verbose=False, log_level="WARNING", write_log=False, **values), arguments.dot_dp
    )


def test_a_change_of_the_command_line_between_two_of_the_stage_is_journaled(project: ProjectManagerArguments) -> None:
    import time

    dot_dp = project.dot_dp
    service.apply_selection(project, ["1"])
    time.sleep(0.05)
    _cli(project, apply=["2"])
    time.sleep(0.05)
    made_with_both = time.time()
    time.sleep(0.05)
    assert service.undo_applied(project, ["2"]).ok
    assert applied_suggestions(dot_dp) == ["1"]
    # something made while 1 and 2 were applied is stale now
    assert changed_after(dot_dp, made_with_both)


def test_an_exception_of_the_applicator_leaves_nothing_behind(
    project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    import discopop_library.PatchApplicator.apply as applicator_apply

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(applicator_apply, "apply_line_mapping_modifications_from_files", boom)
    outcome = service.apply_selection(project, ["1"])
    assert not outcome.ok and "boom" in outcome.message()
    root = Path(project.project_root)
    assert files_of(root) == ["main.c"] and source_of(project) == SOURCE
    assert applied_suggestions(project.dot_dp) == []
    assert interrupted_operation(project.dot_dp) is None


def test_the_journal_failing_is_a_warning_not_a_failure(
    project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(service, "record_source_change", broken)
    outcome = service.apply_selection(project, ["1"])
    assert outcome.ok and "could not be recorded" in outcome.message() and "No space left" in outcome.warning
    assert "int x = 1;" in source_of(project)


def test_a_symlinked_source_says_why_the_patch_failed(project: ProjectManagerArguments) -> None:
    source = Path(project.project_root) / "main.c"
    real = source.parent / "real.c"
    source.rename(real)
    source.symlink_to(real)
    outcome = service.apply_selection(project, ["1", "2"])
    assert not outcome.ok and "not a regular file" in outcome.message()
    assert real.read_text() == SOURCE and source.is_symlink() and files_of(source.parent) == ["main.c", "real.c"]
    assert "symbolic link" in service.preview(project, ["1"]).problems()


def test_the_whole_apply_holds_the_write_lock(project: ProjectManagerArguments) -> None:
    import threading

    outcomes: List[object] = []
    with service._WRITE_LOCK:
        thread = threading.Thread(target=lambda: outcomes.append(service.apply_selection(project, ["1"])))
        thread.start()
        thread.join(0.3)
        assert thread.is_alive() and source_of(project) == SOURCE
    thread.join(10)
    assert len(outcomes) == 1 and "int x = 1;" in source_of(project)


# ---- an apply that was killed ----


def test_a_killed_apply_leaves_a_marker_and_a_restorable_backup(project: ProjectManagerArguments) -> None:
    dot_dp = project.dot_dp
    source = Path(project.project_root) / "main.c"
    transaction = killed_transaction(dot_dp, "apply", ["1"], [str(source)])
    # the work of the killed process: a half-patched file and a leftover next to it
    source.write_text("HALF PATCHED\n")
    (source.parent / "main.c.rej").write_text("rejects\n")
    interrupted = interrupted_operation(dot_dp)
    assert interrupted is not None and interrupted.action == "apply" and interrupted.suggestions == ["1"]
    assert transaction is not None
    # nothing else is applied or undone before the user decides
    assert "interrupted" in service.apply_selection(project, ["2"]).message()
    assert "interrupted" in service.undo_applied(project).message()
    assert recover_interrupted(dot_dp, True) == []
    assert source.read_text() == SOURCE and files_of(source.parent) == ["main.c"]
    assert interrupted_operation(dot_dp) is None
    assert not os.path.exists(os.path.join(dot_dp, "project", "apply_backup"))
    assert service.apply_selection(project, ["2"]).ok


def test_a_killed_apply_can_be_discarded(project: ProjectManagerArguments) -> None:
    source = Path(project.project_root) / "main.c"
    killed_transaction(project.dot_dp, "undo", ["1"], [str(source)])
    source.write_text("KEPT\n")
    assert recover_interrupted(project.dot_dp, False) == []
    assert source.read_text() == "KEPT\n" and interrupted_operation(project.dot_dp) is None


def test_a_finished_apply_leaves_no_marker_and_no_backup(project: ProjectManagerArguments) -> None:
    assert service.apply_selection(project, ["1"]).ok
    assert interrupted_operation(project.dot_dp) is None
    assert not os.path.exists(os.path.join(project.dot_dp, "project", "apply_backup"))
    failing = service.apply_selection(project, ["99"])
    assert not failing.ok and interrupted_operation(project.dot_dp) is None


# ---- patches that were regenerated ----


def _regenerate(project: ProjectManagerArguments, suggestion: str, before: str, after: str) -> None:
    shutil.rmtree(Path(project.dot_dp) / "patch_generator" / suggestion)
    _write_patch(Path(project.dot_dp), suggestion, 1, Path(project.project_root) / "main.c", before, after)


def test_an_applied_suggestion_whose_patch_was_removed_cannot_be_undone_but_forgotten(
    project: ProjectManagerArguments,
) -> None:
    service.apply_selection(project, ["1"])
    shutil.rmtree(Path(project.dot_dp) / "patch_generator" / "1")
    assert list(service.changed_applied_patches(project.dot_dp)) == ["1"]
    outcome = service.undo_applied(project)
    assert not outcome.ok and outcome.lost and "no longer exists" in outcome.message()
    assert applied_suggestions(project.dot_dp) == ["1"] and "int x = 1;" in source_of(project)
    message = service.forget_applied(project, ["1"])
    assert "Forgot suggestion(s) 1" in message
    assert applied_suggestions(project.dot_dp) == [] and "int x = 1;" in source_of(project)
    assert service.changed_applied_patches(project.dot_dp) == {}


def test_a_reused_id_is_not_taken_for_the_applied_suggestion(project: ProjectManagerArguments) -> None:
    service.apply_selection(project, ["1"])
    # the detection ran again: id 1 is another suggestion (it changes y now)
    _regenerate(project, "1", "  int y = 0;", "  int y = 5;")
    assert service.changed_applied_patches(project.dot_dp) == {"1": "its patch changed"}
    shown = service.preview(project, ["1"])
    assert shown.already_applied == () and shown.changed == {"1": "its patch changed"} and shown.blocking
    assert "changed" in shown.problems()
    applied_text = source_of(project)
    outcome = service.apply_selection(project, ["1"])
    assert not outcome.ok and "changed" in outcome.message() and source_of(project) == applied_text
    assert not service.undo_applied(project).ok and source_of(project) == applied_text


def test_suggestions_applied_by_the_command_line_are_checked_for_their_patch_only(
    project: ProjectManagerArguments,
) -> None:
    _cli(project, apply=["1"])
    assert service.changed_applied_patches(project.dot_dp) == {}
    _regenerate(project, "1", "  int y = 0;", "  int y = 5;")
    assert service.changed_applied_patches(project.dot_dp) == {}  # no hash: nothing to compare with
    shutil.rmtree(Path(project.dot_dp) / "patch_generator" / "1")
    assert list(service.changed_applied_patches(project.dot_dp)) == ["1"]


# ---- recovery that does not lose edits, ownership of the marker, timeouts ----


def test_a_restore_saves_the_files_edited_since_the_crash(project: ProjectManagerArguments) -> None:
    from discopop_library.ProjectManager.services.apply_transaction import PRE_RESTORE_DIRECTORY, changed_since_backup

    dot_dp = project.dot_dp
    source = Path(project.project_root) / "main.c"
    killed_transaction(dot_dp, "apply", ["1"], [str(source)])
    source.write_text("EDITED BY THE USER\n")
    assert changed_since_backup(dot_dp) == [str(source)]
    assert recover_interrupted(dot_dp, True) == []
    assert source.read_text() == SOURCE
    saved = os.path.join(dot_dp, PRE_RESTORE_DIRECTORY)
    contents = [Path(saved, name).read_text() for name in os.listdir(saved) if name != "index.json"]
    assert contents == ["EDITED BY THE USER\n"]


def test_a_restore_of_unchanged_files_saves_nothing(project: ProjectManagerArguments) -> None:
    from discopop_library.ProjectManager.services.apply_transaction import PRE_RESTORE_DIRECTORY, changed_since_backup

    source = Path(project.project_root) / "main.c"
    killed_transaction(project.dot_dp, "apply", ["1"], [str(source)])
    assert changed_since_backup(project.dot_dp) == []
    assert recover_interrupted(project.dot_dp, True) == []
    assert not os.path.exists(os.path.join(project.dot_dp, PRE_RESTORE_DIRECTORY))


def test_a_failing_journal_keeps_the_marker(project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(service, "record_source_change", broken)
    outcome = service.apply_selection(project, ["1"])
    assert outcome.committed and "could not be recorded" in outcome.warning
    monkeypatch.undo()
    assert interrupted_operation(project.dot_dp) is not None
    # the user can put the files back from the marker's backup
    assert recover_interrupted(project.dot_dp, True) == []
    assert source_of_project(project) == SOURCE and applied_suggestions(project.dot_dp) == []


def source_of_project(project: ProjectManagerArguments) -> str:
    return (Path(project.project_root) / "main.c").read_text()


def test_the_marker_of_a_live_process_is_not_an_interruption(project: ProjectManagerArguments) -> None:
    from discopop_library.ProjectManager.services.apply_transaction import Transaction

    source = Path(project.project_root) / "main.c"
    transaction = Transaction(project.dot_dp, "apply", ["1"], [str(source)])  # this process is alive
    assert interrupted_operation(project.dot_dp) is None and running_operation(project.dot_dp) is not None
    assert service.apply_selection(project, ["2"]).error == service.ELSEWHERE
    assert service.undo_applied(project).error == service.ELSEWHERE
    assert recover_interrupted(project.dot_dp, True) != []
    assert (Path(project.dot_dp) / "project" / "apply_backup").is_dir()
    transaction.close()


def test_nothing_is_forgotten_while_an_operation_is_open(project: ProjectManagerArguments) -> None:
    assert service.apply_selection(project, ["1"]).ok
    source = Path(project.project_root) / "main.c"
    killed_transaction(project.dot_dp, "undo", ["1"], [str(source)])
    assert service.forget_applied(project, ["1"]) == service.FORGET_REFUSED
    assert applied_suggestions(project.dot_dp) == ["1"]


def test_an_unreadable_marker_with_a_backup_counts_as_interrupted(project: ProjectManagerArguments) -> None:
    from discopop_library.ProjectManager.services.apply_transaction import BACKUP_DIRECTORY, MARKER_FILE

    source = Path(project.project_root) / "main.c"
    killed_transaction(project.dot_dp, "apply", ["1"], [str(source)])
    Path(project.dot_dp, MARKER_FILE).write_text("{not json")
    interrupted = interrupted_operation(project.dot_dp)
    assert interrupted is not None and interrupted.unknown
    assert service.apply_selection(project, ["2"]).error == service.INTERRUPTED
    assert os.path.isdir(os.path.join(project.dot_dp, BACKUP_DIRECTORY))
    assert recover_interrupted(project.dot_dp, True) == []
    assert source_of_project(project) == SOURCE


def test_a_hanging_patch_fails_the_transaction_and_restores(
    project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = subprocess.run

    def hanging(command: List[str], *args: Any, **kwargs: Any) -> Any:
        if command[0] == "patch":
            assert kwargs.get("timeout")  # the call is bounded
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", hanging)
    outcome = service.apply_selection(project, ["1"])
    assert not outcome.committed and "timed out" in outcome.message()
    assert source_of_project(project) == SOURCE and interrupted_operation(project.dot_dp) is None
    assert not service._WRITE_LOCK.locked()


class _Kill(BaseException):
    """What a kill of the process looks like to the code running in it: nothing after it runs."""


def test_a_kill_between_two_patches_is_recoverable(
    project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = subprocess.run
    patches = {"n": 0}

    def run(command: List[str], *args: Any, **kwargs: Any) -> Any:
        if command[0] == "patch":
            patches["n"] += 1
            if patches["n"] == 2:
                raise _Kill()
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(_Kill):
        service.apply_selection(project, ["1", "2"])
    monkeypatch.undo()
    assert interrupted_operation(project.dot_dp) is not None and source_of_project(project) != SOURCE
    assert recover_interrupted(project.dot_dp, True) == []
    assert source_of_project(project) == SOURCE and applied_suggestions(project.dot_dp) == []


def test_a_marker_this_process_left_behind_is_interrupted(
    project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A journal failure leaves the marker of this very process: it must be recoverable without a restart."""

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(service, "record_source_change", broken)
    assert service.apply_selection(project, ["1"]).committed
    monkeypatch.undo()
    assert running_operation(project.dot_dp) is None
    assert interrupted_operation(project.dot_dp) is not None
    assert service.apply_selection(project, ["2"]).error == service.INTERRUPTED
    assert recover_interrupted(project.dot_dp, True) == []
    assert source_of_project(project) == SOURCE and interrupted_operation(project.dot_dp) is None
    assert service.apply_selection(project, ["1"]).ok


def test_a_live_process_with_another_start_time_is_no_owner_of_the_marker(project: ProjectManagerArguments) -> None:
    from discopop_library.ProjectManager.services.apply_transaction import process_start_time

    source = Path(project.project_root) / "main.c"
    killed_transaction(project.dot_dp, "apply", ["1"], [str(source)])
    parent = os.getppid()  # alive, and not this process
    start = process_start_time(parent)
    write_marker(project.dot_dp, pid=parent, start_time=start)
    if start:  # Linux: the same pid and start time is a live owner
        assert running_operation(project.dot_dp) is not None
    write_marker(project.dot_dp, pid=parent, start_time="1")  # the pid was reused by another process
    if start:
        assert running_operation(project.dot_dp) is None and interrupted_operation(project.dot_dp) is not None
    write_marker(project.dot_dp, pid=parent, start_time=start, boot_id="another-boot")
    if os.path.exists("/proc/sys/kernel/random/boot_id"):
        assert running_operation(project.dot_dp) is None and interrupted_operation(project.dot_dp) is not None


def test_a_marker_of_a_gone_process_is_interrupted(project: ProjectManagerArguments) -> None:
    source = Path(project.project_root) / "main.c"
    killed_transaction(project.dot_dp, "apply", ["1"], [str(source)])
    gone = subprocess.Popen(["true"])
    gone.wait()
    write_marker(project.dot_dp, pid=gone.pid, start_time="")
    assert interrupted_operation(project.dot_dp) is not None and running_operation(project.dot_dp) is None


def test_a_kill_in_the_middle_of_an_undo_is_recoverable(
    project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert service.apply_selection(project, ["1", "2"]).ok
    applied_source = source_of_project(project)
    real = subprocess.run
    seen = {"n": 0}

    def run(command: List[str], *args: Any, **kwargs: Any) -> Any:
        if command[0] == "patch":
            seen["n"] += 1
            if seen["n"] == 2:
                raise _Kill()
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(_Kill):
        service.undo_applied(project)
    monkeypatch.undo()
    assert interrupted_operation(project.dot_dp) is not None
    assert recover_interrupted(project.dot_dp, True) == []
    assert source_of_project(project) == applied_source and applied_suggestions(project.dot_dp) == ["1", "2"]


def test_a_discarded_interruption_keeps_the_files_and_frees_the_stage(
    project: ProjectManagerArguments, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = subprocess.run
    seen = {"n": 0}

    def run(command: List[str], *args: Any, **kwargs: Any) -> Any:
        if command[0] == "patch":
            seen["n"] += 1
            if seen["n"] == 2:
                raise _Kill()
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(_Kill):
        service.apply_selection(project, ["1", "2"])
    monkeypatch.undo()
    half = source_of_project(project)
    assert recover_interrupted(project.dot_dp, False) == []
    assert source_of_project(project) == half and interrupted_operation(project.dot_dp) is None
