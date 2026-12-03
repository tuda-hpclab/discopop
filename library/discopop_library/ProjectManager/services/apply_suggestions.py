# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Writing suggestions into the project's sources (the Apply Suggestions stage), and taking them out again.

Everything is done by the patch applicator, in the project's own ``.discopop``: the applied suggestions are recorded
in ``patch_applicator/applied_suggestions.json``, so what is applied can be listed and undone (``clear``). The preview
is the combined diff of a selection, computed on copies of the files in a temporary directory
(``building._apply_in_scratch``), so overlapping patches are shown as they would end up. No GUI toolkit is imported.
"""

import contextlib
import difflib
import io
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from discopop_library.PatchApplicator.PatchApplicationResult import PatchApplicationResult
from discopop_library.PatchApplicator.PatchApplicatorArguments import PatchApplicatorArguments
from discopop_library.PatchApplicator.outside_project import patch_target_paths, read_file_mapping_paths
from discopop_library.PatchApplicator.patch_applicator import run_with_result
from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.configurations.builds import BuildKey
from discopop_library.ProjectManager.configurations.building import _apply_in_scratch
from discopop_library.ProjectManager.services.autotuner_results import read_autotuner_applied_suggestions
from discopop_library.ProjectManager.services.outside_patches import outside_project_suggestions
from discopop_library.ProjectManager.services.patches import discover_suggestion_ids, sort_suggestion_ids
from discopop_library.ProjectManager.services.source_changes import record_source_change
from discopop_library.ProjectManager.services.suggestions import SuggestionInfo

APPLIED_FILE = os.path.join("patch_applicator", "applied_suggestions.json")
NOTHING_TO_APPLY = "Nothing selected that can still be applied."
# the preview of a selection nothing of which applies
NOTHING_TO_SHOW = "No changes to show."


def applied_suggestions(dot_dp: str) -> List[str]:
    """The ids of the suggestions that are applied to the project's sources, in the order they were applied."""
    try:
        with open(os.path.join(dot_dp, APPLIED_FILE), "r") as f:
            return [str(s) for s in json.load(f)["applied"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def applicable_ids(dot_dp: str) -> List[str]:
    """The suggestions that can still be applied: with a patch, not applied yet."""
    applied = set(applied_suggestions(dot_dp))
    return [sid for sid in discover_suggestion_ids(dot_dp) if sid not in applied]


def autotuner_best(dot_dp: str, configuration: Optional[str]) -> List[str]:
    """The combination the autotuner found best for ``configuration``, without what is applied already or has no patch;
    empty without results."""
    if not configuration:
        return []
    available = set(applicable_ids(dot_dp))
    return sort_suggestion_ids(s for s in read_autotuner_applied_suggestions(dot_dp, configuration) if s in available)


def agent_approved_ids(infos: Sequence[SuggestionInfo], ids: Sequence[str]) -> List[str]:
    """Those of ``ids`` an LLM agent approved (they rest on its assumptions, not on DiscoPoP's analysis)."""
    approved = {info.id for info in infos if info.agent_approved}
    return [sid for sid in ids if sid in approved]


def uncommitted_changes_warning(project_root: str) -> Optional[str]:
    """A warning if the project is a git repository with uncommitted changes of tracked files, else None (also without
    git or outside a repository). Untracked files are not at risk and not counted."""
    try:
        completed = subprocess.run(
            ["git", "-C", project_root, "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    changed = [line for line in completed.stdout.splitlines() if line.strip()]
    if not changed:
        return None
    return (
        f"The project has {len(changed)} uncommitted change(s). Commit them first, so that the applied suggestions "
        "can be told apart from your own edits and reverted with git."
    )


@dataclass(frozen=True)
class Preview:
    """The combined diff of a selection."""

    diff: str = ""
    # the files (relative to the project) the diff changes
    files: Tuple[str, ...] = ()
    # selected, but already applied: left out
    already_applied: Tuple[str, ...] = ()
    # selected, but not applicable: the patch is rejected by the current sources, or none exists
    failed: Tuple[str, ...] = ()
    # selected suggestions that patch files outside the project, with these files (no diff: they need a confirmation)
    outside: Dict[str, List[str]] = field(default_factory=dict)

    def problems(self) -> str:
        parts = []
        if self.failed:
            parts.append("Cannot be applied to the current sources: " + ", ".join(self.failed) + ".")
        if self.outside:
            parts.append("Patch files outside the project: " + ", ".join(sorted(self.outside)) + ".")
        return " ".join(parts)


def _read_lines(path: str) -> List[str]:
    try:
        with open(path, "r", errors="replace", newline="") as f:
            return f.read().splitlines(keepends=True)
    except OSError:
        return []


def preview(arguments: ProjectManagerArguments, suggestion_ids: Sequence[str]) -> Preview:
    """The diff the sources would get if ``suggestion_ids`` were applied; nothing is written to the project."""
    applied = set(applied_suggestions(arguments.dot_dp))
    already = tuple(sid for sid in suggestion_ids if sid in applied)
    wanted = tuple(sid for sid in sort_suggestion_ids(suggestion_ids) if sid not in applied)
    if not wanted:
        return Preview(already_applied=already)
    outside = outside_project_suggestions(arguments.dot_dp, wanted)
    scratch = tempfile.mkdtemp(prefix="dp_apply_preview_")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            patched, result = _apply_in_scratch(arguments, BuildKey("", "seq", wanted), os.path.join(scratch, "tree"))
        root = os.path.abspath(arguments.project_root)
        chunks: List[str] = []
        files: List[str] = []
        for relative in sorted(patched):
            before = _read_lines(os.path.join(root, relative))
            after = _read_lines(patched[relative])
            diff = list(difflib.unified_diff(before, after, "a/" + relative, "b/" + relative))
            if diff:
                files.append(relative)
                chunks.append(
                    "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff)
                )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    failed = tuple(result.failed + result.unknown) if result is not None else ()
    return Preview("".join(chunks), tuple(files), already, failed, outside)


@dataclass(frozen=True)
class ApplyOutcome:
    """What applying a selection did."""

    result: Optional[PatchApplicationResult]
    # what the applicator printed, or why it could not run
    log: str = ""
    error: str = ""

    @property
    def applied(self) -> List[str]:
        return list(self.result.applied) if self.result is not None else []

    @property
    def ok(self) -> bool:
        return not self.error and self.result is not None and self.result.complete

    def message(self) -> str:
        """One line for the status line, the full reason in :attr:`log`."""
        if self.error:
            return self.error
        if self.result is None:
            return NOTHING_TO_APPLY
        if self.result.complete:
            return (
                "Applied suggestion(s) " + ", ".join(self.result.applied) + "."
                if self.result.applied
                else NOTHING_TO_APPLY
            )
        return self.result.summary()


@contextlib.contextmanager
def _without_backup_files(dot_dp: str, suggestion_ids: Sequence[str]) -> Iterator[None]:
    """Remove the ``<file>.orig`` backups ``patch`` leaves next to a file it patched with an offset or fuzz, unless they
    existed before: the project's source directories must hold nothing but the sources."""
    mapping = read_file_mapping_paths(dot_dp)
    targets = {path for sid in suggestion_ids for path in patch_target_paths(dot_dp, sid, mapping)}
    existing = {path for path in targets if os.path.exists(path + ".orig")}
    try:
        yield
    finally:
        for path in targets - existing:
            with contextlib.suppress(OSError):
                os.remove(path + ".orig")


def _run(
    arguments: ProjectManagerArguments, applicator_arguments: PatchApplicatorArguments
) -> Tuple[Optional[PatchApplicationResult], str, str]:
    """Run the patch applicator in the project's ``.discopop`` (its working directory); (result, output, error)."""
    output = io.StringIO()
    home = os.getcwd()
    os.chdir(arguments.dot_dp)
    try:
        with contextlib.redirect_stdout(output):
            _retval, result = run_with_result(applicator_arguments)
    except FileNotFoundError as error:
        return None, output.getvalue(), "Cannot apply: " + str(error).splitlines()[0]
    finally:
        os.chdir(home)
    return result, output.getvalue(), ""


def _arguments(arguments: ProjectManagerArguments, **kwargs: object) -> PatchApplicatorArguments:
    values: Dict[str, object] = dict(apply=[], rollback=[], clear=False, load=False, list=False)
    values.update(kwargs)
    return PatchApplicatorArguments(
        verbose=False,
        log_level=arguments.log_level,
        write_log=False,
        **values,  # type: ignore[arg-type]
    )


def apply_selection(
    arguments: ProjectManagerArguments, suggestion_ids: Sequence[str], *, allow_outside_project: bool = False
) -> ApplyOutcome:
    """Apply ``suggestion_ids`` to the project's sources. Suggestions that patch files outside the project are refused
    unless ``allow_outside_project`` (the caller asks for a confirmation first, see ``services/outside_patches.py``).
    The change is recorded for the stale marks of the stages."""
    wanted = [
        sid for sid in sort_suggestion_ids(suggestion_ids) if sid not in set(applied_suggestions(arguments.dot_dp))
    ]
    if not wanted:
        return ApplyOutcome(None)
    with _without_backup_files(arguments.dot_dp, wanted):
        result, log, error = _run(
            arguments, _arguments(arguments, apply=wanted, allow_outside_project=allow_outside_project)
        )
    if result is not None and result.applied:
        record_source_change(arguments.dot_dp, "apply", result.applied)
    return ApplyOutcome(result, log, error)


@dataclass(frozen=True)
class UndoOutcome:
    undone: Tuple[str, ...] = ()
    # still applied after the undo: its patch could not be reverted (the code changed since)
    remaining: Tuple[str, ...] = ()
    log: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.remaining

    def message(self) -> str:
        if self.error:
            return self.error
        if self.remaining:
            return (
                "Could not undo suggestion(s) "
                + ", ".join(self.remaining)
                + ": the code changed since they were applied."
            )
        if self.undone:
            return "Undone suggestion(s) " + ", ".join(self.undone) + "."
        return "Nothing was applied."


def undo_applied(arguments: ProjectManagerArguments) -> UndoOutcome:
    """Take every applied suggestion out of the sources again (the patch applicator's ``clear``: in reverse order)."""
    before = applied_suggestions(arguments.dot_dp)
    if not before:
        return UndoOutcome()
    with _without_backup_files(arguments.dot_dp, before):
        _result, log, error = _run(arguments, _arguments(arguments, clear=True))
    remaining = applied_suggestions(arguments.dot_dp)
    undone = tuple(sid for sid in before if sid not in remaining)
    if undone:
        record_source_change(arguments.dot_dp, "undo", undone)
    return UndoOutcome(undone, tuple(remaining), log, error)
