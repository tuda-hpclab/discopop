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

Applying and undoing are transactions (``services/apply_transaction.py``): every file a suggestion patches (with its
``.orig`` / ``.rej`` neighbours) and the applicator's records are saved first, in memory and on disk, and put back if
anything fails or, after a crash, on request; the backup files ``patch`` writes are removed again unless they existed
before. One lock serializes them. Nothing here changes the working directory, so it can run on a worker thread. The
applicator's output goes to the process's stdout (nothing is redirected: that would be process wide); the reason a
patch was rejected comes with its result. No GUI toolkit is imported.
"""

import difflib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from discopop_library.PatchApplicator.PatchApplicationResult import PatchApplicationResult
from discopop_library.PatchApplicator.PatchApplicatorArguments import PatchApplicatorArguments
from discopop_library.PatchApplicator.outside_project import (
    is_outside_project,
    patch_target_paths,
    read_file_mapping_paths,
)
from discopop_library.PatchApplicator.patch_applicator import run_with_result
from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.configurations.building import apply_in_scratch
from discopop_library.ProjectManager.configurations.builds import BuildKey
from discopop_library.ProjectManager.services.applied_patches import (
    applied_patch_problems,
    problem_text,
    remember_patches,
)
from discopop_library.ProjectManager.services.apply_transaction import (
    WRITE_LOCK,
    Transaction,
    interrupted_operation,
    running_operation,
    write_json_atomically,
)
from discopop_library.ProjectManager.services.autotuner_results import read_autotuner_applied_suggestions
from discopop_library.ProjectManager.services.outside_patches import outside_project_suggestions
from discopop_library.ProjectManager.services.patches import (
    APPLIED_FILE,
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
INTERRUPTED = "An earlier apply or undo was interrupted: restore the files or discard its backup first."

_WRITE_LOCK = WRITE_LOCK
ELSEWHERE = "An apply or undo is running in another window or process: wait for it."
FORGET_REFUSED = "An apply or undo did not finish: restore the files or discard its backup first."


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


def changed_applied_patches(dot_dp: str) -> Dict[str, str]:
    """The applied suggestions whose patch was regenerated or removed since (id -> why): they cannot be undone, and
    an id that now belongs to another suggestion is not "already applied"."""
    return applied_patch_problems(dot_dp, applied_suggestions(dot_dp))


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


def reason_of(detail: str) -> str:
    """The line of the output of ``patch`` that says why it refused (empty without output)."""
    lines = [line.strip() for line in detail.splitlines() if line.strip()]
    for line in lines:
        if any(word in line for word in ("refusing", "FAILED", "can't find file", "Permission denied", "read-only")):
            return line[:200]
    return lines[0][:200] if lines else ""


def _with_reasons(ids: Sequence[str], details: Dict[str, str]) -> str:
    parts = []
    for sid in ids:
        reason = reason_of(details.get(sid, ""))
        parts.append(f"{sid} ({reason})" if reason else sid)
    return ", ".join(parts)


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
    # why (what patch said), by id
    reasons: Dict[str, str] = field(default_factory=dict)
    # selected, applied before, and their patch changed or no longer exists since: another suggestion with that id
    changed: Dict[str, str] = field(default_factory=dict)
    # selected suggestions that patch files outside the project, with these files (no diff: they need a confirmation)
    outside: Dict[str, List[str]] = field(default_factory=dict)

    @property
    def blocking(self) -> bool:
        """Whether the selection cannot be applied as it is."""
        return bool(self.failed or self.changed)

    def problems(self) -> str:
        parts = []
        if self.failed:
            parts.append("Cannot be applied to the current sources: " + _with_reasons(self.failed, self.reasons) + ".")
        if self.changed:
            parts.append(problem_text(self.changed) + "; forget it first (the menu next to Apply).")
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
    changed = {
        sid: why
        for sid, why in applied_patch_problems(arguments.dot_dp, [s for s in suggestion_ids if s in applied]).items()
    }
    already = tuple(sid for sid in suggestion_ids if sid in applied and sid not in changed)
    wanted = tuple(sid for sid in sort_suggestion_ids(suggestion_ids) if sid not in applied)
    if not wanted:
        return Preview(already_applied=already, changed=changed)
    outside = outside_project_suggestions(arguments.dot_dp, wanted)
    # patch refuses a link (the preview patches copies, which are no links): say so here
    linked = {
        sid: "File " + path + " is a symbolic link -- patch refuses to patch it"
        for sid in wanted
        for path in suggestion_target_files(arguments.dot_dp, [sid])
        if os.path.islink(path)
    }
    wanted = tuple(sid for sid in wanted if sid not in linked)
    if not wanted:
        return Preview(already_applied=already, failed=tuple(linked), reasons=linked, changed=changed, outside=outside)
    scratch = tempfile.mkdtemp(prefix="dp_apply_preview_")
    try:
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
    reasons = {sid: reason_of(text) for sid, text in result.details.items()} if result is not None else {}
    return Preview(
        "".join(chunks), tuple(files), already, tuple(linked) + failed, {**linked, **reasons}, changed, outside
    )


def _run(
    arguments: ProjectManagerArguments, applicator_arguments: PatchApplicatorArguments
) -> Tuple[Optional[PatchApplicationResult], str]:
    """Run the patch applicator on the project's ``.discopop``; (result, error)."""
    try:
        _retval, result = run_with_result(applicator_arguments, arguments.dot_dp)
    except FileNotFoundError as error:
        return None, "Cannot apply: " + str(error).splitlines()[0]
    except Exception as error:  # the transaction restores the files; the reason is shown
        return None, "Cannot apply: " + (str(error) or type(error).__name__)
    return result, ""


def _arguments(arguments: ProjectManagerArguments, **kwargs: object) -> PatchApplicatorArguments:
    values: Dict[str, object] = dict(apply=[], rollback=[], clear=False, load=False, list=False)
    values.update(kwargs)
    return PatchApplicatorArguments(
        verbose=False,
        log_level=arguments.log_level,
        write_log=False,
        **values,  # type: ignore[arg-type]
    )


def _applied_mtime(dot_dp: str) -> Optional[float]:
    try:
        return os.path.getmtime(os.path.join(dot_dp, APPLIED_FILE))
    except OSError:
        return None


def _journal(
    dot_dp: str,
    action: str,
    ids: Sequence[str],
    state_before: str,
    changed_before: Optional[float],
    *,
    remember: Sequence[str] = (),
    forget: Sequence[str] = (),
) -> str:
    """Journal a change of the sources and the hashes of the applied patches; "" or a warning if that failed (the
    change itself is done and stays)."""
    try:
        remember_patches(dot_dp, remember, forget)
        record_source_change(dot_dp, action, ids, state_before, previous_changed_at=changed_before)
    except OSError as error:
        return (
            "The change was made, but could not be recorded (" + (error.strerror or str(error)) + "): the stages "
            "built from the old sources may not show as stale. The operation stays open: restore or discard it."
        )
    return ""


def _close(transaction: Transaction, unrestored: Sequence[str], warning: str) -> None:
    """End the transaction (marker and backup removed) unless files could not be restored or the result could not be
    recorded: the next start then offers to restore."""
    if not unrestored and not warning:
        transaction.close()
    else:
        transaction.abandon()


def _restore_note(problems: Sequence[str]) -> str:
    return " Could not restore: " + ", ".join(problems) + ". Restore them from the backup (see the stage)."


@dataclass(frozen=True)
class ApplyOutcome:
    """What applying a selection did: everything or nothing."""

    result: Optional[PatchApplicationResult]
    error: str = ""
    # the sources hold the suggestions now (else they were put back as they were)
    committed: bool = False
    # files that could not be put back after a failure
    unrestored: Tuple[str, ...] = ()
    # the change is made, but something around it failed (the journal)
    warning: str = ""

    @property
    def applied(self) -> List[str]:
        return list(self.result.applied) if self.result is not None and self.committed else []

    @property
    def ok(self) -> bool:
        return self.committed

    @property
    def log(self) -> str:
        """What ``patch`` said about the rejected suggestions."""
        if self.result is None:
            return ""
        return "\n\n".join(f"Suggestion {sid}:\n{text}" for sid, text in self.result.details.items() if text)

    def message(self) -> str:
        """One line for the status line, the full reason in :attr:`log`."""
        if self.result is None and not self.error:
            return NOTHING_TO_APPLY
        if self.committed:
            return " ".join(["Applied suggestion(s) " + ", ".join(self.applied) + ".", self.warning]).strip()
        parts = [self.error] if self.error else []
        if self.result is not None:
            if self.result.failed:
                parts.append(
                    "The patch is rejected by the sources: "
                    + _with_reasons(self.result.failed, self.result.details)
                    + "."
                )
            if self.result.unknown:
                parts.append("No patch exists for " + ", ".join(self.result.unknown) + ".")
            if self.result.refused:
                parts.append("They patch files outside the project: " + ", ".join(self.result.refused) + ".")
        if self.unrestored:
            return " ".join(parts) + _restore_note(self.unrestored)
        return " ".join(["Nothing was changed."] + parts)


def apply_selection(
    arguments: ProjectManagerArguments, suggestion_ids: Sequence[str], *, allow_outside_project: bool = False
) -> ApplyOutcome:
    """Apply ``suggestion_ids`` to the project's sources, all or none: if one cannot be applied (or any error occurs)
    every file is put back as it was. Suggestions that patch files outside the project are refused unless
    ``allow_outside_project`` (the caller asks for a confirmation first, see ``services/outside_patches.py``). A
    success is journaled for the stale marks of the stages."""
    dot_dp = arguments.dot_dp
    with _WRITE_LOCK:
        if running_operation(dot_dp) is not None:
            return ApplyOutcome(None, error=ELSEWHERE)
        if interrupted_operation(dot_dp) is not None:
            return ApplyOutcome(None, error=INTERRUPTED)
        applied = applied_suggestions(dot_dp)
        problems = applied_patch_problems(dot_dp, [sid for sid in suggestion_ids if sid in applied])
        if problems:
            return ApplyOutcome(None, error=problem_text(problems) + " since it was applied: forget it first.")
        wanted = [sid for sid in sort_suggestion_ids(suggestion_ids) if sid not in set(applied)]
        if not wanted:
            return ApplyOutcome(None)
        try:
            transaction = Transaction(dot_dp, "apply", wanted, suggestion_target_files(dot_dp, wanted))
        except OSError as error:
            return ApplyOutcome(None, error="Cannot save a backup of the sources: " + (error.strerror or str(error)))
        state_before, changed_before = applied_state(dot_dp), _applied_mtime(dot_dp)
        try:
            result, run_error = _run(
                arguments, _arguments(arguments, apply=wanted, allow_outside_project=allow_outside_project)
            )
            committed = not run_error and result is not None and result.complete and bool(result.applied)
            unrestored = transaction.finish(committed)
        except BaseException:  # cut off (the process is ending): marker and backup stay for the next start
            transaction.abandon()
            raise
        warning = ""
        if committed and result is not None:
            warning = _journal(dot_dp, "apply", result.applied, state_before, changed_before, remember=result.applied)
        _close(transaction, unrestored, warning)
        return ApplyOutcome(result, run_error, committed, tuple(unrestored), warning)


@dataclass(frozen=True)
class UndoOutcome:
    undone: Tuple[str, ...] = ()
    # still applied after the undo
    remaining: Tuple[str, ...] = ()
    # of those to undo, the ones whose patch could not be reverted (the code changed since); then nothing was changed
    failed: Tuple[str, ...] = ()
    # of those to undo, the ones whose patch changed or no longer exists, with why: nothing was changed
    lost: Dict[str, str] = field(default_factory=dict)
    error: str = ""
    unrestored: Tuple[str, ...] = ()
    warning: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.failed and not self.lost and not self.unrestored

    @property
    def log(self) -> str:
        return ""

    def message(self) -> str:
        if self.unrestored:
            return "Could not undo, and could not restore: " + ", ".join(self.unrestored) + "."
        if self.error:
            return "Nothing was changed. " + self.error
        if self.lost:
            return (
                "Nothing was changed. "
                + problem_text(self.lost)
                + ", so it cannot be undone. Forget it (the sources keep its changes) or restore the patch."
            )
        if self.failed:
            return (
                "Nothing was changed. Cannot undo suggestion(s) "
                + ", ".join(self.failed)
                + ": the code around them changed since they were applied."
            )
        if self.undone:
            return " ".join(["Undone suggestion(s) " + ", ".join(self.undone) + ".", self.warning]).strip()
        return "Nothing was applied."


def undo_applied(arguments: ProjectManagerArguments, suggestion_ids: Optional[Sequence[str]] = None) -> UndoOutcome:
    """Take applied suggestions out of the sources again: all of them (the patch applicator's ``clear``) or the given
    ones, in reverse order of their application. All or none, like :func:`apply_selection`; refused for suggestions
    whose patch changed or no longer exists (:func:`forget_applied` drops them from the record)."""
    dot_dp = arguments.dot_dp
    with _WRITE_LOCK:
        if running_operation(dot_dp) is not None:
            return UndoOutcome(error=ELSEWHERE)
        if interrupted_operation(dot_dp) is not None:
            return UndoOutcome(error=INTERRUPTED)
        before = applied_suggestions(dot_dp)
        chosen = before if suggestion_ids is None else [sid for sid in before if sid in set(suggestion_ids)]
        if not chosen:
            return UndoOutcome()
        lost = applied_patch_problems(dot_dp, chosen)
        if lost:
            return UndoOutcome(remaining=tuple(before), lost=lost)
        try:
            transaction = Transaction(dot_dp, "undo", chosen, suggestion_target_files(dot_dp, chosen))
        except OSError as error:
            return UndoOutcome(error="Cannot save a backup of the sources: " + (error.strerror or str(error)))
        state_before, changed_before = applied_state(dot_dp), _applied_mtime(dot_dp)
        if suggestion_ids is None:
            applicator_arguments = _arguments(arguments, clear=True)
        else:
            applicator_arguments = _arguments(arguments, rollback=list(reversed(chosen)))
        try:
            _result, run_error = _run(arguments, applicator_arguments)
            after = applied_suggestions(dot_dp)
            failed = tuple(sid for sid in chosen if sid in after)
            committed = not run_error and not failed
            unrestored = transaction.finish(committed)
        except BaseException:  # cut off (the process is ending): marker and backup stay for the next start
            transaction.abandon()
            raise
        if not committed:
            _close(transaction, unrestored, "")
            return UndoOutcome((), tuple(applied_suggestions(dot_dp)), failed, {}, run_error, tuple(unrestored))
        warning = _journal(dot_dp, "undo", chosen, state_before, changed_before, forget=chosen)
        _close(transaction, unrestored, warning)
        return UndoOutcome(tuple(chosen), tuple(after), (), {}, "", tuple(unrestored), warning)


def forget_applied(arguments: ProjectManagerArguments, suggestion_ids: Sequence[str]) -> str:
    """Drop suggestions from the record of the applied ones, without touching the sources (for those whose patch is
    gone, so they cannot be undone); the message to show."""
    dot_dp = arguments.dot_dp
    with _WRITE_LOCK:
        if running_operation(dot_dp) is not None:
            return ELSEWHERE
        if interrupted_operation(dot_dp) is not None:
            return FORGET_REFUSED
        path = os.path.join(dot_dp, APPLIED_FILE)
        ids = [sid for sid in suggestion_ids if sid in set(applied_suggestions(dot_dp))]
        if not ids:
            return "Nothing to forget."
        state_before, changed_before = applied_state(dot_dp), _applied_mtime(dot_dp)
        try:
            with open(path, "r") as f:
                record = json.load(f)
            record["applied"] = [sid for sid in record["applied"] if str(sid) not in set(ids)]
            write_json_atomically(path, record)
        except (OSError, ValueError, KeyError, TypeError) as error:
            return "Cannot change the record of the applied suggestions: " + str(error)
        warning = _journal(dot_dp, "forget", ids, state_before, changed_before, forget=ids)
        return " ".join(
            ["Forgot suggestion(s) " + ", ".join(ids) + "; the sources keep their changes.", warning]
        ).strip()
