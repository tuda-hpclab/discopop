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
from typing import Optional

import pytest

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.services import apply_suggestions as service
from discopop_library.ProjectManager.services.source_changes import changed_after, last_source_change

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
    assert service.applied_suggestions(project.dot_dp) == []


def test_the_preview_is_the_combined_diff_and_writes_nothing(project: ProjectManagerArguments) -> None:
    before = source_of(project)
    result = service.preview(project, ["2", "1"])
    assert result.files == ("main.c",)
    assert "-  int x = 0;\n+  int x = 1;\n" in result.diff
    assert "-  int y = 0;\n+  int y = 2;\n" in result.diff
    assert result.diff.startswith("--- a/main.c\n+++ b/main.c\n")
    assert not result.failed and not result.outside and not result.problems()
    assert source_of(project) == before
    assert service.applied_suggestions(project.dot_dp) == []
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
    assert service.applied_suggestions(project.dot_dp) == ["1", "2"]
    assert service.applicable_ids(project.dot_dp) == []
    assert last_source_change(project.dot_dp) is not None

    undone = service.undo_applied(project)
    assert undone.ok and set(undone.undone) == {"1", "2"}
    assert source_of(project) == original
    assert service.applied_suggestions(project.dot_dp) == []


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
    assert not outcome.ok and outcome.remaining == ("1",)
    assert "1" in outcome.message()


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


def test_changed_after_compares_with_the_time_something_was_made(project: ProjectManagerArguments) -> None:
    assert not changed_after(project.dot_dp, 100.0)
    from discopop_library.ProjectManager.services.source_changes import record_source_change

    record_source_change(project.dot_dp, "apply", ["1"], when=200.0)
    assert changed_after(project.dot_dp, 100.0)
    assert not changed_after(project.dot_dp, 300.0)
    assert not changed_after(project.dot_dp, None)


def test_no_backup_files_of_patch_are_left_in_the_sources(project: ProjectManagerArguments) -> None:
    source = Path(project.project_root) / "main.c"
    # shifted lines: patch applies the hunks with an offset and keeps a main.c.orig
    source.write_text("// comment\n// comment\n" + SOURCE)
    assert service.apply_selection(project, ["1"]).ok
    assert sorted(p.name for p in source.parent.iterdir() if p.is_file()) == ["main.c"]
    assert service.undo_applied(project).ok
    assert sorted(p.name for p in source.parent.iterdir() if p.is_file()) == ["main.c"]
    assert source.read_text() == "// comment\n// comment\n" + SOURCE
