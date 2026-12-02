# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""How far the results of an approval may differ from the sequential program (design/blocker_resolution.md, §5.5).

An approval declares the kinds of differences its parallel loop may cause; a mode is the set of kinds a check accepts.
The declared kinds also decide the mode an approval belongs to, which marks it in the results, the GUI and the
auto-tuner. Without heavy imports: the GUI and the auto-tuner read it, too.
"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

# the kinds of result differences an approval can declare
ROUNDING = "rounding"
RANDOM = "random"
ORDER = "order"
TIES = "ties"
DIFFERENCE_KINDS: Tuple[str, ...] = (ROUNDING, RANDOM, ORDER, TIES)
# what an approval declares if the results are identical
NO_DIFFERENCES = "none"

DIFFERENCE_DESCRIPTIONS: Dict[str, str] = {
    ROUNDING: "rounding differences from floating-point operations in another order",
    RANDOM: (
        "other random numbers drawn from the same distributions, e.g. from one generator per iteration or per thread "
        "instead of one shared generator"
    ),
    ORDER: (
        "another order of elements in a container or of output, where the program's results do not depend on that "
        "order and the same elements are produced"
    ),
    TIES: "another choice among candidates the program's own comparison treats as equal",
}

ACCURATE = "accurate"
ROUNDING_MODE = "rounding"
RELAXED = "relaxed"
OPTIMISTIC = "optimistic"
# from strict to wide; each accepts what the one before accepts
MODES: Tuple[str, ...] = (ACCURATE, ROUNDING_MODE, RELAXED, OPTIMISTIC)
# the mode of a single check without a run around it (CheckOptions, the prompts)
DEFAULT_MODE = ROUNDING_MODE
# the modes a run checks in by default (--modes, the GUI): optimistic is opt-in, as its approvals rest on assumptions
# the code does not prove
DEFAULT_MODES: Tuple[str, ...] = (ACCURATE, ROUNDING_MODE, RELAXED)
ALLOWED: Dict[str, FrozenSet[str]] = {
    ACCURATE: frozenset(),
    ROUNDING_MODE: frozenset({ROUNDING}),
    RELAXED: frozenset(DIFFERENCE_KINDS),
    OPTIMISTIC: frozenset(DIFFERENCE_KINDS),
}
MODE_DESCRIPTIONS: Dict[str, str] = {
    ACCURATE: "identical results",
    ROUNDING_MODE: "identical results up to rounding",
    RELAXED: "results that may differ by rounding, random numbers, order or ties; changes outside the blockers",
    OPTIMISTIC: "as relaxed, and approvals may rest on assumptions the code does not prove; validate the results",
}
# the modes in which an approval may change code for problems which are not listed blockers (e.g. synchronizing shared
# state in a called function, seeding per-thread generators): listed in the answer's "changes"
WIDER_CHANGES: FrozenSet[str] = frozenset({RELAXED, OPTIMISTIC})
# the record field of an approval which made such changes
CHANGES_OUTSIDE_BLOCKERS = "changes_outside_blockers"
# the modes in which an approval may rest on assumptions the code does not prove (the answer's "unproven_assumptions");
# their approvals are only as good as the validation of their results
UNPROVEN_ALLOWED: FrozenSet[str] = frozenset({OPTIMISTIC})
# the record field listing them ({"assumption", "evidence"} each)
UNPROVEN_ASSUMPTIONS = "unproven_assumptions"


class DifferencesError(ValueError):
    """result differences which cannot be read"""


def parse_differences(value: Any) -> Tuple[str, ...]:
    """The declared kinds in the order of DIFFERENCE_KINDS, () for none. Takes "none", one kind, comma separated
    kinds or a list of them (the forms answers and stored results use); raises DifferencesError for anything else."""
    if value is None:
        raise DifferencesError("no result differences declared")
    if isinstance(value, str):
        items: List[Any] = [part for part in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise DifferencesError("result differences must be a string or a list, not " + type(value).__name__)
    kinds = set()
    for item in items:
        if not isinstance(item, str):
            raise DifferencesError("not a kind of result difference: " + repr(item))
        name = item.strip().lower()
        if name in ("", NO_DIFFERENCES):
            continue
        if name not in DIFFERENCE_KINDS:
            raise DifferencesError("not a kind of result difference: " + repr(item.strip()))
        kinds.add(name)
    if not kinds and not any(isinstance(i, str) and i.strip().lower() == NO_DIFFERENCES for i in items):
        raise DifferencesError("no result differences declared")
    return tuple(k for k in DIFFERENCE_KINDS if k in kinds)


def normalize(value: Any) -> Optional[Tuple[str, ...]]:
    """parse_differences, None for a value which cannot be read (e.g. a result without an approval)"""
    try:
        return parse_differences(value)
    except DifferencesError:
        return None


def differences_text(kinds: Iterable[str]) -> str:
    """how results store them: "none", or the kinds comma separated"""
    kinds = tuple(kinds)
    return ",".join(kinds) if kinds else NO_DIFFERENCES


def mode_of(kinds: Iterable[str]) -> str:
    """the strictest mode which accepts the kinds"""
    declared = set(kinds)
    for mode in MODES:
        if declared <= ALLOWED[mode]:
            return mode
    return RELAXED


def mode_of_approval(kinds: Iterable[str], changes_outside_blockers: bool, unproven_assumptions: bool = False) -> str:
    """the strictest mode which accepts the kinds and, if the approval made them, changes outside the blockers and
    assumptions the code does not prove"""
    mode = mode_of(kinds)
    for needed, modes in ((changes_outside_blockers, WIDER_CHANGES), (unproven_assumptions, UNPROVEN_ALLOWED)):
        if needed and mode not in modes:
            mode = next(m for m in MODES if m in modes and MODES.index(m) >= MODES.index(mode))
    return mode


def mode_of_record(record: Dict[str, Any]) -> Optional[str]:
    """the mode of an approval as stored (results, approved.json, the marker of a published one): its declared
    differences and whether it changed code outside the blockers decide; None if it declares no differences that can
    be read"""
    kinds = normalize(record.get("result_differences"))
    if kinds is None:
        return None
    return mode_of_approval(kinds, bool(record.get(CHANGES_OUTSIDE_BLOCKERS)), bool(record.get(UNPROVEN_ASSUMPTIONS)))


def accepts(mode: str, kinds: Iterable[str]) -> bool:
    return set(kinds) <= ALLOWED[mode]


def ladder(ceiling: str) -> List[str]:
    """the modes from accurate up to the ceiling"""
    return list(MODES[: MODES.index(ceiling) + 1])


def parse_modes(text: str) -> List[str]:
    """comma separated mode names, in the order of MODES; raises ValueError for an unknown one"""
    names = {part.strip().lower() for part in text.split(",") if part.strip()}
    unknown = sorted(names - set(MODES))
    if unknown:
        raise ValueError("unknown mode " + ", ".join(unknown) + " (options: " + ", ".join(MODES) + ")")
    return [mode for mode in MODES if mode in names]


def allowed_text(mode: str) -> str:
    """the rule on the results for the agents, as the prompts insert it (placeholder {allowed_differences})"""
    allowed = ALLOWED[mode]
    lines = [
        "Correct means the same results as the sequential program for every input, in exact",
        "arithmetic, except for the differences allowed here:",
        "",
    ]
    if allowed:
        lines += [
            "- **" + kind + "**: " + DIFFERENCE_DESCRIPTIONS[kind] + "." for kind in DIFFERENCE_KINDS if kind in allowed
        ]
    else:
        lines.append("- none: the results must be identical, bit for bit.")
    forbidden = [kind for kind in DIFFERENCE_KINDS if kind not in allowed]
    lines.append("")
    lines.append("Never allowed: lost updates, data races and undefined behaviour.")
    if forbidden:
        lines.append("Not allowed here either: " + "; ".join(DIFFERENCE_DESCRIPTIONS[k] for k in forbidden) + ".")
    if mode in UNPROVEN_ALLOWED:
        lines.append(
            "A difference is only allowed if the program's results do not depend on it. Restructuring the code "
            "(e.g. per-thread buffers merged in iteration order) to avoid a difference is always better than "
            "declaring it."
        )
    elif allowed - {ROUNDING}:
        lines.append(
            "A difference is only allowed if the code shows that the program's results do not depend on it: e.g. "
            "nothing reads the order that changes, or every draw stays independent and from the same distribution. "
            "Restructuring the code (e.g. per-thread buffers merged in iteration order) to avoid a difference is "
            "always better than declaring it."
        )
    return "\n".join(lines)


def scope_text(mode: str) -> str:
    """which changes an approval may make, as the prompts insert it (placeholder {change_scope})"""
    lines = [
        "Change only source files, and only what the parallel loop needs. Name the lines of every change outside",
        'the loop body in the "evidence" of the blocker it resolves.',
    ]
    if mode in WIDER_CHANGES:
        lines += [
            "",
            "The listed blockers come from one profiled run, so the loop may need more than they show. You may also",
            "change code that no listed blocker covers, in functions the loop calls or before or after the loop,",
            "where the parallel loop needs it for a problem you found in the code.",
            'List every such change in "changes", with its lines and why the loop needs it. Such a change affects',
            "every caller of the changed code: show that the rest of the program keeps its results (within the",
            "allowed differences) and stays free of races.",
            "The size of a change is no reason to reject: reject only if you cannot show it correct.",
        ]
    else:
        lines += ["", 'Leave "changes" empty: changes for problems that are not listed blockers are not allowed here.']
    return "\n".join(lines)


def proof_rule_text(mode: str) -> str:
    """what an approval has to show, for the check (placeholder {proof_rule} of check.md)"""
    if mode not in UNPROVEN_ALLOWED:
        return "\n".join(
            [
                "**Rejection is the default.** A wrong approval makes the program compute wrong",
                'results; a rejection only costs a missed speedup. "unsure" counts as a rejection.',
                "Approve only if you can show every point below from the code. If you would write",
                '"probably" or "usually", reject. The assumption of an approval may only contain what',
                "you showed from the code or what the sequential program already requires: unproven",
                "aliasing, sizes or input properties mean: reject.",
            ]
        )
    return "\n".join(
        [
            "**Optimistic mode.** Every approval is validated afterwards: the program is run, its",
            "results are checked, and the user decides whether to use it. A wrong approval costs a",
            "failed validation; a missed parallelization costs the speedup.",
            "",
            'Reject what the code shows to be wrong; "unsure" counts as a rejection. Show from the',
            "code what you can. Where the code leaves a point below open, you may approve under an",
            "assumption about the program, its inputs or its environment, if the parallel loop is",
            "correct whenever it holds and nothing in the code contradicts it. List every such",
            'assumption in "unproven_assumptions", with the lines it concerns:',
            "",
            '    "unproven_assumptions": [{"assumption": "what you assume", "evidence": ["path:line"]}]',
            "",
            "An approval that relies on an assumption it does not list is wrong.",
        ]
    )


def review_proof_rule_text(mode: str) -> str:
    """what the review demands of the justifications (placeholder {proof_rule} of review.md)"""
    if mode not in UNPROVEN_ALLOWED:
        return "\n".join(
            [
                "- Every justification is backed by the code, not by typical inputs.",
                "- The assumption is proven by the code or required by the sequential program.",
                "  Unverifiable aliasing, sizes or input properties mean disagree.",
            ]
        )
    return "\n".join(
        [
            "- Every justification is backed by the code, or by an assumption listed under",
            '  "Unproven assumptions" in the approval. This mode accepts such an assumption if',
            "  nothing in the code contradicts it: the results are validated afterwards by running",
            "  the program. Disagree if the code contradicts a listed assumption, or if the approval",
            "  relies on one it does not list.",
            "- The parallel loop is correct whenever the listed assumptions hold.",
        ]
    )


def answer_format_text(mode: str) -> str:
    """the allowed values of "result_differences" in the answer format (placeholder {result_differences_format})"""
    allowed = [kind for kind in DIFFERENCE_KINDS if kind in ALLOWED[mode]]
    return " | ".join([NO_DIFFERENCES] + allowed) + (" (a list if several apply)" if len(allowed) > 1 else "")
