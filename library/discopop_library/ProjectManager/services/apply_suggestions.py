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
(``building.apply_in_scratch``), so overlapping patches are shown as they would end up.

Applying and undoing are transactions: every file a suggestion patches (with its ``.orig`` / ``.rej`` neighbours)
and the applicator's records are saved first and put back if anything fails, so a patch with one rejected hunk never
leaves a half-patched file behind; the backup files ``patch`` writes are removed again unless they existed
before. Nothing here changes the working directory, so it can run on a worker thread. No GUI toolkit is imported.
"""

import contextlib
import difflib
import io
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from discopop_library.PatchApplicator.PatchApplicationResult import PatchApplicationResult
from discopop_library.PatchApplicator.PatchApplicatorArguments import PatchApplicatorArguments
from discopop_library.PatchApplicator.outside_project import (
    is_outside_project,
    patch_target_paths,
    read_file_mapping_paths,
)
from discopop_library.PatchApplicator.patch_applicator import run_with_result
from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.configurations.builds import BuildKey
from discopop_library.ProjectManager.configurations.building import apply_in_scratch
from discopop_library.ProjectManager.services.autotuner_results import read_autotuner_applied_suggestions
from discopop_library.ProjectManager.services.outside_patches import outside_project_suggestions
from discopop_library.ProjectManager.services.patches import (
    applied_state,
    applied_suggestions,
    discover_suggestion_ids,
    sort_suggestion_ids,
)
from discopop_library.ProjectManager.services.source_changes import record_source_change
from discopop_library.ProjectManager.services.suggestions import SuggestionInfo

NOTHING_TO_APPLY = "Nothing selected that can still be applied."
# the preview of a selection nothing of which applies
NOTHING_TO_SHOW = "No changes to show."

__all__ = ["applied_suggestions"]  # re-exported: the names of this module are what the panels use

# the applicator reports by printing; the output is redirected for the call (the redirect is process wide)
_STDOUT_LOCK = threading.Lock()


@contextlib.contextmanager
def _captured() -> Iterator["io.StringIO"]:
    output = io.StringIO()
    with _STDOUT_LOCK, contextlib.redirect_stdout(output):
        yield output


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


def suggestion_target_files(dot_dp: str, suggestion_ids: Sequence[str]) -> List[str]:
    """The files the patches of ``suggestion_ids`` modify (absolute paths, inside the project or not)."""
    mapping = read_file_mapping_paths(dot_dp)
    return sorted({path for sid in suggestion_ids for path in patch_target_paths(dot_dp, sid, mapping)})


def uncommitted_changes_warning(project_root: str, files: Sequence[str] = ()) -> Optional[str]:
    """A warning if the project is a git repository with uncommitted changes of tracked files, else None (also without
    git or outside a repository). With ``files`` (those to be patched) only they are looked at, else the whole project
    directory. Untracked files are not at risk and not counted. Runs ``git``: call it off the GUI thread."""
    inside = [f for f in files if not is_outside_project(f, project_root)]
    if files and not inside:
        return None
    try:
        completed = subprocess.run(
            ["git", "-C", project_root, "status", "--porcelain", "--untracked-files=no", "--", *(inside or ["."])],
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
    what = f"{len(changed)} of the files to be patched have" if inside else f"The project has {len(changed)}"
    return (
        f"{what} uncommitted change(s). Commit them first, so that the applied suggestions can be told apart from "
        "your own edits and reverted with git."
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
        with _captured():
            patched, result = apply_in_scratch(arguments, BuildKey("", "seq", wanted), os.path.join(scratch, "tree"))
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


# ---- transactions ----


@dataclass(frozen=True)
class _FileState:
    content: Optional[bytes]  # None: the file did not exist
    mode: int = 0
    mtime_ns: int = 0


def _snapshot(paths: Sequence[str]) -> Dict[str, _FileState]:
    states: Dict[str, _FileState] = {}
    for path in paths:
        try:
            info = os.stat(path)
            with open(path, "rb") as f:
                states[path] = _FileState(f.read(), info.st_mode, info.st_mtime_ns)
        except OSError:
            states[path] = _FileState(None)
    return states


def _restore(states: Dict[str, _FileState]) -> List[str]:
    """Put the files back as they were (also their modification times, content and permissions); the paths that
    could not be restored."""
    problems: List[str] = []
    for path, state in states.items():
        try:
            if state.content is None:
                if os.path.lexists(path):
                    os.remove(path)
                continue
            try:
                with open(path, "rb") as f:
                    unchanged = f.read() == state.content
            except OSError:
                unchanged = False
            if not unchanged:
                with open(path, "wb") as f:
                    f.write(state.content)
            os.chmod(path, state.mode)
            os.utime(path, ns=(state.mtime_ns, state.mtime_ns))
        except OSError:
            problems.append(path)
    return problems


class _Transaction:
    """The files an application / undo of ``suggestion_ids`` can change, saved before it starts."""

    def __init__(self, dot_dp: str, suggestion_ids: Sequence[str]) -> None:
        targets = suggestion_target_files(dot_dp, suggestion_ids)
        side = [t + suffix for t in targets for suffix in (".orig", ".rej")]
        applicator = os.path.join(dot_dp, "patch_applicator")
        records = [
            os.path.join(dot_dp, "line_mapping.json"),
            os.path.join(applicator, "applied_suggestions.json"),
            os.path.join(applicator, "applied_suggestions.json.save"),
            os.path.join(applicator, "application_result.json"),
        ]
        self._sources = _snapshot(targets)
        self._side = _snapshot(side)
        self._records = _snapshot(records)

    def finish(self, keep: bool) -> List[str]:
        """End the transaction: ``keep`` the changes (only the backup files of ``patch`` are removed, or put back if
        they were there before), else restore everything. The paths that could not be restored."""
        if keep:
            return _restore(self._side)
        return _restore({**self._sources, **self._side, **self._records})


def _run(
    arguments: ProjectManagerArguments, applicator_arguments: PatchApplicatorArguments
) -> Tuple[Optional[PatchApplicationResult], str, str]:
    """Run the patch applicator on the project's ``.discopop``; (result, output, error)."""
    try:
        with _captured() as output:
            _retval, result = run_with_result(applicator_arguments, arguments.dot_dp)
    except FileNotFoundError as error:
        return None, "", "Cannot apply: " + str(error).splitlines()[0]
    except Exception as error:  # the transaction restores the files; the reason is shown
        return None, "", "Cannot apply: " + (str(error) or type(error).__name__)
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


def _restore_note(problems: List[str]) -> str:
    return " Could not restore: " + ", ".join(problems) + "." if problems else ""


@dataclass(frozen=True)
class ApplyOutcome:
    """What applying a selection did: everything or nothing."""

    result: Optional[PatchApplicationResult]
    # what the applicator printed
    log: str = ""
    error: str = ""
    # the sources hold the suggestions now (else they were put back as they were)
    committed: bool = False
    # files that could not be put back after a failure
    unrestored: Tuple[str, ...] = ()

    @property
    def applied(self) -> List[str]:
        return list(self.result.applied) if self.result is not None and self.committed else []

    @property
    def ok(self) -> bool:
        return self.committed

    def message(self) -> str:
        """One line for the status line, the full reason in :attr:`log`."""
        if self.result is None and not self.error:
            return NOTHING_TO_APPLY
        if self.committed:
            return "Applied suggestion(s) " + ", ".join(self.applied) + "."
        parts = [self.error] if self.error else []
        if self.result is not None:
            if self.result.failed:
                parts.append("The patch is rejected by the sources: " + ", ".join(self.result.failed) + ".")
            if self.result.unknown:
                parts.append("No patch exists for " + ", ".join(self.result.unknown) + ".")
            if self.result.refused:
                parts.append("They patch files outside the project: " + ", ".join(self.result.refused) + ".")
        if self.unrestored:
            return " ".join(parts) + _restore_note(list(self.unrestored))
        return " ".join(["Nothing was changed."] + parts)


def apply_selection(
    arguments: ProjectManagerArguments, suggestion_ids: Sequence[str], *, allow_outside_project: bool = False
) -> ApplyOutcome:
    """Apply ``suggestion_ids`` to the project's sources, all or none: if one cannot be applied (or any error occurs)
    every file is put back as it was. Suggestions that patch files outside the project are refused unless
    ``allow_outside_project`` (the caller asks for a confirmation first, see ``services/outside_patches.py``). A
    success is journaled for the stale marks of the stages."""
    dot_dp = arguments.dot_dp
    wanted = [sid for sid in sort_suggestion_ids(suggestion_ids) if sid not in set(applied_suggestions(dot_dp))]
    if not wanted:
        return ApplyOutcome(None)
    transaction = _Transaction(dot_dp, wanted)
    state_before = applied_state(dot_dp)
    result, log, error = _run(
        arguments, _arguments(arguments, apply=wanted, allow_outside_project=allow_outside_project)
    )
    committed = not error and result is not None and result.complete and bool(result.applied)
    unrestored = transaction.finish(committed)
    if committed:
        record_source_change(dot_dp, "apply", result.applied if result is not None else [], state_before)
    return ApplyOutcome(result, log, error, committed, tuple(unrestored))


@dataclass(frozen=True)
class UndoOutcome:
    undone: Tuple[str, ...] = ()
    # still applied after the undo
    remaining: Tuple[str, ...] = ()
    # of those to undo, the ones whose patch could not be reverted (the code changed since); then nothing was changed
    failed: Tuple[str, ...] = ()
    log: str = ""
    error: str = ""
    unrestored: Tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.error and not self.failed and not self.unrestored

    def message(self) -> str:
        if self.unrestored:
            return "Could not undo, and could not restore: " + ", ".join(self.unrestored) + "."
        if self.error:
            return "Nothing was changed. " + self.error
        if self.failed:
            return (
                "Nothing was changed. Cannot undo suggestion(s) "
                + ", ".join(self.failed)
                + ": the code around them changed since they were applied."
            )
        if self.undone:
            return "Undone suggestion(s) " + ", ".join(self.undone) + "."
        return "Nothing was applied."


def undo_applied(arguments: ProjectManagerArguments, suggestion_ids: Optional[Sequence[str]] = None) -> UndoOutcome:
    """Take applied suggestions out of the sources again: all of them (the patch applicator's ``clear``) or the given
    ones, in reverse order of their application. All or none, like :func:`apply_selection`."""
    dot_dp = arguments.dot_dp
    before = applied_suggestions(dot_dp)
    chosen = before if suggestion_ids is None else [sid for sid in before if sid in set(suggestion_ids)]
    if not chosen:
        return UndoOutcome()
    transaction = _Transaction(dot_dp, chosen)
    state_before = applied_state(dot_dp)
    if suggestion_ids is None:
        applicator_arguments = _arguments(arguments, clear=True)
    else:
        applicator_arguments = _arguments(arguments, rollback=list(reversed(chosen)))
    _result, log, error = _run(arguments, applicator_arguments)
    after = applied_suggestions(dot_dp)
    failed = tuple(sid for sid in chosen if sid in after)
    committed = not error and not failed
    unrestored = transaction.finish(committed)
    if not committed:
        return UndoOutcome((), tuple(applied_suggestions(dot_dp)), failed, log, error, tuple(unrestored))
    record_source_change(dot_dp, "undo", chosen, state_before)
    return UndoOutcome(tuple(chosen), tuple(after), (), log, "", tuple(unrestored))
