# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The check of one unsure suggestion, with scripted agents working in their workspaces."""

from __future__ import annotations

import dataclasses
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

import pytest

from discopop_library.BlockerResolution.answers import AnswerError, Justification, parse_check_answer
from discopop_library.BlockerResolution.facts import SourceFiles, describe_blocker, function_name, header_start
from discopop_library.BlockerResolution.modes import ladder, mode_of_approval, mode_of_record, review_proof_rule_text
from discopop_library.BlockerResolution.check import (
    STATE_APPROVED,
    STATE_FAILED,
    STATE_REJECTED,
    VERIFICATION_STATIC,
    AgentReply,
    Budget,
    CheckOptions,
    Outcome,
    unexplained_files,
    check_suggestion,
)
from discopop_library.BlockerResolution.conftest import (
    AGREE,
    APPROVAL,
    APPROVED_SOURCE,
    LOOP_LINE,
    PARALLEL,
    SOURCE,
    Project,
    approval,
    ScriptedAgent,
    edits,
    json_answer,
    with_line_before,
)
from discopop_library.BlockerResolution.unsure import Blocker, Call, Location
from discopop_library.BlockerResolution.workspace import ProjectChanged, ProjectGuard


def run(
    project: Project,
    agent: ScriptedAgent,
    reviewer: Optional[ScriptedAgent] = None,
    options: Optional[CheckOptions] = None,
    **budget: Any,
) -> Outcome:
    return check_suggestion(
        project.suggestion,
        project.files,
        str(project.root),
        agent,
        reviewer,
        Budget(**budget),
        guard=ProjectGuard(str(project.root)).check,
        options=options,
    )


def approve(code: str = APPROVED_SOURCE) -> Any:
    return edits(code, APPROVAL)


@pytest.mark.parametrize("verdict", ["rejected", "unsure"])
def test_a_rejection_is_final(project: Project, verdict: str) -> None:
    agent = ScriptedAgent([json_answer(verdict=verdict, reason="the order matters")])
    outcome = run(project, agent)
    assert (outcome.state, outcome.verdict, outcome.reason) == (STATE_REJECTED, verdict, "the order matters")
    assert outcome.patch is None
    assert outcome.calls == 1


def test_the_agent_works_in_a_copy_of_the_project(project: Project) -> None:
    agent = ScriptedAgent([json_answer(verdict="unsure", reason="?")])
    run(project, agent)
    workdir = agent.workdirs[0]
    assert os.path.realpath(workdir) != os.path.realpath(project.root)
    assert agent.seen_code == [SOURCE]
    # removed afterwards
    assert not os.path.exists(workdir)


def test_an_approval_agreed_by_the_review_is_approved_with_the_patch_of_the_changes(project: Project) -> None:
    reviewer = ScriptedAgent([AGREE])
    outcome = run(project, ScriptedAgent([approve()]), reviewer)
    assert outcome.state == STATE_APPROVED
    assert outcome.verification == VERIFICATION_STATIC
    assert outcome.assumption == "the values only need to be random"
    assert outcome.review == {"verdict": "agree", "reason": "holds"}
    assert outcome.patch is not None and sorted(outcome.patch.entries) == [1]
    patch = outcome.patch.entries[1].text
    assert re.search(r"^\+\s*#pragma omp parallel for", patch, re.MULTILINE)
    assert "+// each thread has its own state" in patch
    # the project itself is unchanged
    assert (project.root / "code.cpp").read_text() == SOURCE
    # the reviewer sees the approval, the patch and a copy with the changes, in a directory of its own
    assert "the values only need to be random" in reviewer.prompts[0]
    assert "+++ b/code.cpp" in reviewer.prompts[0]
    assert reviewer.seen_code == [APPROVED_SOURCE]


def test_a_disagreeing_review_rejects(project: Project) -> None:
    outcome = run(project, ScriptedAgent([approve()]), ScriptedAgent([json_answer(verdict="disagree", reason="no")]))
    assert outcome.state == STATE_REJECTED
    assert outcome.reason == "the review disagreed: no"
    assert outcome.patch is None


def test_a_review_without_a_usable_answer_rejects(project: Project) -> None:
    outcome = run(project, ScriptedAgent([approve()]), ScriptedAgent(["looks fine", "really fine"]), retries=1)
    assert outcome.state == STATE_REJECTED
    assert outcome.patch is None


def test_without_a_review_an_approval_is_still_only_static(project: Project) -> None:
    outcome = run(project, ScriptedAgent([approve()]))
    assert (outcome.state, outcome.verification, outcome.review) == (STATE_APPROVED, VERIFICATION_STATIC, None)


def test_a_loop_which_already_has_its_directive_is_rejected_without_asking_the_agent(project: Project) -> None:
    source = project.root / "code.cpp"
    source.write_text(with_line_before(SOURCE, LOOP_LINE, PARALLEL))
    agent = ScriptedAgent([approve()])
    project.files = SourceFiles({1: source}, str(project.root))
    # the explorer's line numbers are those of this source: the directive shifted the header by one line
    project.suggestion = dataclasses.replace(project.suggestion, start=Location(1, LOOP_LINE + 1))
    outcome = run(project, agent)
    assert outcome.state == STATE_REJECTED and "already has an OpenMP parallel for directive" in outcome.reason
    assert agent.prompts == []


def test_an_approval_without_the_directive_is_sent_back_and_the_changes_stay(project: Project) -> None:
    only_comment = with_line_before(SOURCE, 3, "// each thread has its own state\n")
    agent = ScriptedAgent([edits(only_comment, APPROVAL), approve()])
    outcome = run(project, agent)
    assert outcome.state == STATE_APPROVED
    assert "not directly preceded by its OpenMP directive" in agent.prompts[1]
    # the follow-up turn continues the conversation in the same copy
    assert agent.sessions == [None, "s1"]
    assert agent.workdirs[0] == agent.workdirs[1]
    assert agent.seen_code[1] == only_comment


@pytest.mark.parametrize(
    "code",
    [
        with_line_before(SOURCE, LOOP_LINE, "  // #pragma omp parallel for\n"),
        with_line_before(SOURCE, 6, PARALLEL),
        with_line_before(SOURCE, LOOP_LINE, PARALLEL).replace("i < 100; i++", "i < 100; ++i"),
        SOURCE,
    ],
    ids=["comment", "other_line", "header_changed", "unchanged"],
)
def test_the_loop_must_be_directly_preceded_by_its_directive(project: Project, code: str) -> None:
    outcome = run(project, ScriptedAgent([edits(code, APPROVAL)]), retries=0, prompts=1)
    assert outcome.state == STATE_FAILED
    assert outcome.patch is None


# the loop of SOURCE with its header on two lines: the explorer's start line of such a loop is the second one
TWO_LINE_SOURCE = SOURCE.replace("  for (int i = 0; i < 100; i++) {\n", "  for (int i = 0;\n       i < 100; i++) {\n")


@pytest.fixture
def two_line_header(project: Project) -> Project:
    source = project.root / "code.cpp"
    source.write_text(TWO_LINE_SOURCE)
    project.files = SourceFiles({1: source}, str(project.root))
    project.suggestion = dataclasses.replace(project.suggestion, start=Location(1, LOOP_LINE + 1), end=Location(1, 11))
    return project


def test_a_header_on_two_lines_takes_the_directive_before_its_for(two_line_header: Project) -> None:
    agent = ScriptedAgent([approve(with_line_before(TWO_LINE_SOURCE, LOOP_LINE, PARALLEL))])
    outcome = run(two_line_header, agent, retries=0, prompts=1)
    assert outcome.state == STATE_APPROVED
    assert outcome.patch is not None


def test_a_directive_inside_a_header_on_two_lines_is_sent_back(two_line_header: Project) -> None:
    inside = with_line_before(TWO_LINE_SOURCE, LOOP_LINE + 1, PARALLEL)
    agent = ScriptedAgent([edits(inside, APPROVAL), approve(with_line_before(TWO_LINE_SOURCE, LOOP_LINE, PARALLEL))])
    outcome = run(two_line_header, agent)
    assert outcome.state == STATE_APPROVED
    # the message names the line holding `for` and the whole header
    assert "code.cpp:7 (`for (int i = 0; i < 100; i++) {`)" in agent.prompts[1]
    assert "header lines were changed" in agent.prompts[1]


def test_a_header_on_two_lines_which_already_has_its_directive_is_not_checked(two_line_header: Project) -> None:
    source = two_line_header.root / "code.cpp"
    source.write_text(with_line_before(TWO_LINE_SOURCE, LOOP_LINE, PARALLEL))
    two_line_header.suggestion = dataclasses.replace(
        two_line_header.suggestion, start=Location(1, LOOP_LINE + 2), end=Location(1, 12)
    )
    agent = ScriptedAgent([approve()])
    outcome = run(two_line_header, agent)
    assert outcome.state == STATE_REJECTED and "already has an OpenMP parallel for directive" in outcome.reason
    assert agent.prompts == []


def test_the_prompt_shows_a_header_on_two_lines_from_its_for(two_line_header: Project) -> None:
    agent = ScriptedAgent([json_answer(verdict="rejected", reason="no")])
    run(two_line_header, agent)
    assert "loop code.cpp:7-11" in agent.prompts[0]
    assert "`code.cpp` lines 7-11" in agent.prompts[0]
    assert "7 |   for (int i = 0;" in agent.prompts[0]


@pytest.mark.parametrize(
    "lines, start, expected",
    [
        (["for (int i = 0; i < n; i++) {"], 1, 1),
        (["for (int i = 0;", "     i < n; i++) {"], 2, 1),
        (["for (int i = 0;", "     i < n;", "     i++) {"], 3, 1),
        (["for (j = f(a,", "         b); j < n; j++) {"], 2, 1),
        # the start line is in the body of a loop whose header closed above it
        (["for (int i = 0; i < n; i++) {", "  x += i;"], 2, 2),
        # a loop nested in the header's line: the inner one starts on the start line
        (["for (i = 0;", "     i < n; i++) for (j = 0; j < n; j++) {"], 2, 2),
        (["int x = 0;", "x++;"], 2, 2),
        ([], 3, 3),
    ],
    ids=["one_line", "two_lines", "three_lines", "call_in_init", "body_line", "for_on_start_line", "no_for", "no_code"],
)
def test_the_header_starts_at_the_line_holding_its_for(lines: list[str], start: int, expected: int) -> None:
    assert header_start(lines, start) == expected


def test_only_source_files_may_change(project: Project) -> None:
    def also_readme(workdir: Path) -> str:
        (workdir / "code.cpp").write_text(APPROVED_SOURCE)
        (workdir / "README").write_text("changed\n")
        (workdir / "new.h").write_text("int x;\n")
        return APPROVAL

    def undoes(workdir: Path) -> str:
        (workdir / "README").write_text("not a source file\n")
        (workdir / "new.h").unlink()
        return APPROVAL

    agent = ScriptedAgent([also_readme, undoes])
    outcome = run(project, agent)
    assert "README, new.h" in agent.prompts[1]
    assert outcome.state == STATE_APPROVED
    assert outcome.patch is not None and sorted(outcome.patch.entries) == [1]


def test_a_new_attempt_starts_with_a_fresh_copy(project: Project) -> None:
    only_comment = with_line_before(SOURCE, 3, "// x\n")
    agent = ScriptedAgent([edits(only_comment, APPROVAL), json_answer(verdict="rejected", reason="no")])
    outcome = run(project, agent, prompts=2, retries=0)
    assert outcome.state == STATE_REJECTED
    assert agent.workdirs[0] != agent.workdirs[1]
    assert agent.seen_code[1] == SOURCE


def test_unusable_answers_end_in_failure_not_approval(project: Project) -> None:
    agent = ScriptedAgent(["no idea"] * 4)
    outcome = run(project, agent, prompts=2, retries=1)
    assert outcome.state == STATE_FAILED
    assert outcome.calls == 4
    assert agent.sessions == [None, "s1", None, "s3"]


def test_without_a_session_a_follow_up_turn_starts_a_new_attempt(project: Project) -> None:
    agent = ScriptedAgent(["no idea", json_answer(verdict="rejected", reason="no")], sessions=False)
    outcome = run(project, agent, prompts=2, retries=2)
    assert outcome.state == STATE_REJECTED
    assert agent.prompts[1] == agent.prompts[0]


def test_a_review_without_a_session_is_not_continued(project: Project) -> None:
    reviewer = ScriptedAgent(["fine"], sessions=False)
    outcome = run(project, ScriptedAgent([approve()]), reviewer, retries=2)
    assert outcome.state == STATE_REJECTED
    assert len(reviewer.prompts) == 1


def test_an_unreachable_agent_fails_without_using_the_budget(project: Project) -> None:
    agent = ScriptedAgent([None, None, json_answer(verdict="rejected", reason="no")])
    outcome = run(project, agent, agent_error_retries=2, prompts=1, retries=0)
    assert (outcome.state, outcome.unanswered, outcome.calls) == (STATE_REJECTED, 2, 3)

    outcome = run(project, ScriptedAgent([None, None, None]), agent_error_retries=2)
    assert outcome.state == STATE_FAILED
    assert outcome.reason.startswith("the agent did not answer")


def test_an_unreachable_reviewer_leaves_nothing_of_the_approval(project: Project) -> None:
    outcome = run(project, ScriptedAgent([approve()]), ScriptedAgent([None] * 3), agent_error_retries=2)
    assert outcome.state == STATE_FAILED
    assert (outcome.patch, outcome.verdict, outcome.assumption, outcome.justifications) == (None, None, "", [])


def test_an_agent_which_changes_the_project_itself_ends_the_run(project: Project) -> None:
    def escapes(workdir: Path) -> str:
        (project.root / "code.cpp").write_text(APPROVED_SOURCE)
        return APPROVAL

    with pytest.raises(ProjectChanged, match="code.cpp"):
        run(project, ScriptedAgent([escapes]))


def test_the_prompt_states_facts_and_proposes_no_fix(project: Project) -> None:
    agent = ScriptedAgent([json_answer(verdict="unsure", reason="?")])
    run(project, agent)
    prompt = agent.prompts[0]
    assert "Suggestion 5: loop code.cpp:7-10: doall, 1 blocker." in prompt
    assert "#pragma omp parallel for firstprivate(drawn)" in prompt
    assert "### Blocker 1" in prompt
    assert "`code.cpp:8`: `state = state * 3u + 1u;`" in prompt
    assert "_ZL5state" in prompt
    assert " 8 |     state = state * 3u + 1u;" in prompt
    # the general means are examples, not a fix for the blocker: none is attached to it
    assert "examples, not the whole" in prompt
    for means in ("`critical`", "`atomic`", "`threadprivate`", "`firstprivate`"):
        assert means in prompt
    blockers = prompt.split("## Blockers", 1)[1].split("## Code", 1)[0]
    for remedy in ("thread_local", "critical", "atomic", "threadprivate", "private"):
        assert remedy not in blockers
    assert "private(state" not in prompt
    # correctness only: profitability is measured later, with production inputs
    assert "Speedup is not your question" in prompt


def _blocker(source: Location, sink: Location, **chains: Any) -> Blocker:
    return Blocker("RAW", source, sink, "dynamic", (), **chains)


def test_a_blocker_shows_how_the_loop_reaches_its_statements(project: Project) -> None:
    """two calls: the loop's line 9 calls draw (code.cpp:2), which calls next at line 3 (code.cpp:4)"""
    chain = (
        Call(Location(1, 9), "draw(unsigned int)", Location(1, 2)),
        Call(Location(1, 3), "next()", Location(1, 4)),
    )
    text = describe_blocker(
        1, _blocker(Location(1, 4), Location(1, 4), source_calls=chain, sink_calls=chain), project.files
    )
    assert (
        "- The loop reaches `code.cpp:4` through these calls:\n"
        "  - `code.cpp:9` calls `draw(unsigned int)` (defined at `code.cpp:2`)\n"
        "  - `code.cpp:3` calls `next()` (defined at `code.cpp:4`)\n"
    ) in text


def test_ends_with_the_same_chain_share_it_and_others_get_their_own(project: Project) -> None:
    chain = (Call(Location(1, 9), "draw()", Location(1, 2)),)
    both = describe_blocker(
        1, _blocker(Location(1, 3), Location(1, 4), source_calls=chain, sink_calls=chain), project.files
    )
    assert both.count("through these calls") == 1
    assert "The loop reaches `code.cpp:3` and `code.cpp:4` through these calls" in both
    # the sink inside the loop: no chain; the source without a known one
    apart = describe_blocker(1, _blocker(Location(1, 3), Location(1, 8), source_calls=()), project.files)
    assert "- DiscoPoP knows no chain of calls from the loop to `code.cpp:3`." in apart
    assert "through these calls" not in apart
    # without chains (ends inside the loop, or an older explorer): nothing is said about calls
    assert (
        "calls"
        not in describe_blocker(1, _blocker(Location(1, 8), Location(1, 8)), project.files).split(
            "If such a line calls"
        )[0]
    )


NODE = "OctreeNode<BaseCell<true, true, false, false> >"


@pytest.mark.parametrize(
    "name, shown",
    [
        ("draw(unsigned int)", "draw(unsigned int)"),
        (
            "BarnesHutBase<BaseCell<true, true, false, false> >::find_target_neuron(KernelBase const&, " + NODE + "*)",
            "BarnesHutBase<BaseCell<true, true, false, false> >::find_target_neuron(...)",
        ),
        (
            "B<int>::get_nodes("
            + NODE
            + "*, double, bool)::{lambda("
            + NODE
            + "*)#1}::operator()("
            + NODE
            + "*) const",
            "B<int>::get_nodes(...)::{lambda(...)#1}::operator()(...) const",
        ),
        # a mangled name cannot be shortened
        ("_ZN17ProbabilityPicker11pick_target" + "I" * 100, "_ZN17ProbabilityPicker11pick_target" + "I" * 100),
    ],
    ids=["short", "method", "lambda", "mangled"],
)
def test_long_function_names_are_shown_without_their_parameters(name: str, shown: str) -> None:
    assert function_name(name) == shown


ROUNDING_APPROVAL = json_answer(**approval(result_differences="rounding"))


def test_a_rounding_approval_is_accepted_by_default_and_marked(project: Project) -> None:
    reviewer = ScriptedAgent([AGREE])
    outcome = run(project, ScriptedAgent([edits(APPROVED_SOURCE, ROUNDING_APPROVAL)]), reviewer)
    assert outcome.state == STATE_APPROVED
    assert outcome.result_differences == "rounding"
    assert outcome.to_dict()["result_differences"] == "rounding"
    # the reviewer checks the declaration
    assert "Result differences: rounding" in reviewer.prompts[0]


def test_a_rounding_approval_is_rejected_in_the_accurate_mode(project: Project) -> None:
    reviewer = ScriptedAgent([AGREE])
    outcome = run(
        project,
        ScriptedAgent([edits(APPROVED_SOURCE, ROUNDING_APPROVAL)]),
        reviewer,
        CheckOptions(mode="accurate"),
    )
    assert outcome.state == STATE_REJECTED
    assert "rounding" in outcome.reason and "accurate" in outcome.reason
    assert outcome.patch is None
    # no review is spent on it
    assert reviewer.prompts == []


def test_an_approval_without_differences_passes_in_the_accurate_mode(project: Project) -> None:
    outcome = run(project, ScriptedAgent([approve()]), ScriptedAgent([AGREE]), CheckOptions(mode="accurate"))
    assert (outcome.state, outcome.result_differences) == (STATE_APPROVED, "none")
    assert outcome.to_dict()["mode"] == "accurate"
    assert outcome.to_dict()["checked_mode"] == "accurate"


@pytest.mark.parametrize(
    "declared, mode, state",
    [
        (["random"], "rounding", STATE_REJECTED),
        (["random"], "relaxed", STATE_APPROVED),
        ("ties, rounding", "relaxed", STATE_APPROVED),
        (["order"], "accurate", STATE_REJECTED),
    ],
)
def test_the_mode_decides_which_differences_pass(project: Project, declared: Any, mode: str, state: str) -> None:
    answer = json_answer(**{**approval(), "result_differences": declared})
    reviewer = ScriptedAgent([AGREE])
    outcome = run(project, ScriptedAgent([edits(APPROVED_SOURCE, answer)]), reviewer, CheckOptions(mode=mode))
    assert outcome.state == state
    if state == STATE_APPROVED:
        assert outcome.mode == "relaxed"
        # stored in the order of the kinds, whatever the agent's order or form
        assert outcome.result_differences in ("random", "rounding,ties")
        assert "**random**" in reviewer.prompts[0] and "**ties**" in reviewer.prompts[0]
    else:
        assert mode in outcome.reason and outcome.patch is None and reviewer.prompts == []


def test_an_unknown_difference_is_sent_back(project: Project) -> None:
    unknown = json_answer(**{**approval(), "result_differences": "speed"})
    agent = ScriptedAgent([edits(APPROVED_SOURCE, unknown), approve()])
    outcome = run(project, agent, ScriptedAgent([AGREE]))
    assert outcome.state == STATE_APPROVED
    assert "speed" in agent.prompts[1]


@pytest.mark.parametrize("mode", ["accurate", "rounding", "relaxed", "optimistic"])
def test_the_prompt_states_the_rule_of_the_mode(project: Project, mode: str) -> None:
    agent = ScriptedAgent([json_answer(verdict="unsure", reason="?")])
    run(project, agent, options=CheckOptions(mode=mode))
    prompt = agent.prompts[0]
    assert "{allowed_differences}" not in prompt and "{result_differences_format}" not in prompt
    assert ("**rounding**" in prompt) == (mode != "accurate")
    assert ("**random**" in prompt) == (mode in ("relaxed", "optimistic"))
    assert ("must be identical" in prompt) == (mode == "accurate")
    assert "lost updates" in prompt
    assert "{proof_rule}" not in prompt
    assert ("Rejection is the default" in prompt) == (mode != "optimistic")
    assert ("unproven_assumptions" in prompt) == (mode == "optimistic")
    assert ("The size of a change is no reason to reject" in prompt) == (mode in ("relaxed", "optimistic"))


def test_the_projects_own_prompts_are_used(project: Project, tmp_path: Path) -> None:
    prompt_dir = tmp_path / "prompts"
    prompt_dir.mkdir()
    (prompt_dir / "check.md").write_text("MY CHECK PROMPT\n{description}\n{blockers}\n{code}\n")
    (prompt_dir / "review.md").write_text("MY REVIEW PROMPT {result_differences}\n{patch}\n")
    agent = ScriptedAgent([approve()])
    reviewer = ScriptedAgent([AGREE])
    outcome = run(project, agent, reviewer, CheckOptions(prompt_dir=str(prompt_dir)))
    assert outcome.state == STATE_APPROVED
    assert agent.prompts[0].startswith("MY CHECK PROMPT\nSuggestion 5")
    assert reviewer.prompts[0].startswith("MY REVIEW PROMPT none")


def _with_header(project: Project) -> Project:
    header = project.root / "other.h"
    header.write_text("int unrelated = 0;\n")
    files = SourceFiles({1: project.root / "code.cpp", 2: header}, str(project.root))
    return Project(project.root, files, project.suggestion)


def _edits_both(answer: str) -> Any:
    def step(workdir: Path) -> str:
        (workdir / "code.cpp").write_text(APPROVED_SOURCE)
        (workdir / "other.h").write_text("int unrelated = 1;\n")
        return answer

    return step


def test_a_change_no_justification_explains_is_sent_back(project: Project) -> None:
    project = _with_header(project)
    cited = json_answer(**approval(evidence=["code.cpp:8", "other.h:1"]))
    agent = ScriptedAgent([_edits_both(APPROVAL), cited])
    outcome = run(project, agent, ScriptedAgent([AGREE]))
    assert "no justification cites them: other.h" in outcome.gates[0]["detail"]
    assert "other.h" in agent.prompts[1]
    # cited in the evidence: the change is part of the approval
    assert outcome.state == STATE_APPROVED
    assert outcome.patch is not None and sorted(outcome.patch.entries) == [1, 2]


def test_files_of_the_loop_and_the_blockers_need_no_citation(project: Project) -> None:
    project = _with_header(project)
    approval_ = approval(evidence=["code.cpp:8"])
    justifications = parse_check_answer(json_answer(**approval_), 1, ["code.cpp", "other.h"]).justifications
    assert unexplained_files([1], project.suggestion, project.files, justifications) == []
    assert unexplained_files([1, 2], project.suggestion, project.files, justifications) == ["other.h"]
    by_name = parse_check_answer(
        json_answer(**approval(evidence=["code.cpp:8", "`other.h:1`"])), 1, ["code.cpp", "other.h"]
    ).justifications
    assert unexplained_files([1, 2], project.suggestion, project.files, by_name) == []


def test_a_file_name_shared_by_several_changed_files_explains_neither(project: Project) -> None:
    for directory in ("a", "b"):
        (project.root / directory).mkdir()
        (project.root / directory / "util.h").write_text("int x;\n")
    files = SourceFiles(
        {1: project.root / "code.cpp", 2: project.root / "a" / "util.h", 3: project.root / "b" / "util.h"},
        str(project.root),
    )
    justification = [Justification(1, "j", ["code.cpp:8", "util.h:1"])]
    assert unexplained_files([1, 2, 3], project.suggestion, files, justification) == ["a/util.h", "b/util.h"]
    by_path = [Justification(1, "j", ["code.cpp:8", "a/util.h:1"])]
    assert unexplained_files([1, 2, 3], project.suggestion, files, by_path) == ["b/util.h"]


def _reading_agent(code: str) -> Any:
    """approves without opening a file first, then after reading code.cpp; records its prompts"""
    turns = iter([False, True])
    prompts = []

    def agent(prompt: str, session: Optional[str], workdir: str) -> AgentReply:
        prompts.append(prompt)
        read = next(turns)
        (Path(workdir) / "code.cpp").write_text(code)
        content = [{"type": "tool_use", "id": str(len(prompts)), "name": "Read", "input": {"file_path": "code.cpp"}}]
        return AgentReply(APPROVAL, True, session="s", events=json.dumps({"content": content if read else []}))

    agent.prompts = prompts  # type: ignore[attr-defined]
    return agent


@pytest.mark.parametrize("linked", ["root", "file_mapping"])
def test_a_project_reached_through_a_symbolic_link_is_checked_like_any_other(
    project: Project, tmp_path: Path, linked: str
) -> None:
    link = tmp_path / "link"
    link.symlink_to(project.root, target_is_directory=True)
    if linked == "root":
        files, root = SourceFiles({1: project.root / "code.cpp"}, str(link)), str(link)
    else:
        files, root = SourceFiles({1: link / "code.cpp"}, str(project.root)), str(project.root)
    agent = _reading_agent(APPROVED_SOURCE)
    outcome = check_suggestion(project.suggestion, files, root, agent, ScriptedAgent([AGREE]), Budget())
    # the agent is shown the paths of its copy, not absolute ones it cannot open
    assert "`code.cpp:8`" in agent.prompts[0]
    assert str(project.root) not in agent.prompts[0] and str(link) not in agent.prompts[0]
    # the reading gate requires the blocker's file: the approval without reading it is sent back
    assert "Not opened: code.cpp" in outcome.gates[0]["detail"]
    assert (outcome.state, outcome.read_blocker_files) == (STATE_APPROVED, True)


@pytest.mark.parametrize("where", ["outside", "unmapped", "nowhere"])
def test_a_blocker_in_no_file_of_the_copy_rejects_without_asking(project: Project, tmp_path: Path, where: str) -> None:
    outside = tmp_path / "outside.h"
    outside.write_text("int state;\n")
    files = SourceFiles({1: project.root / "code.cpp", 2: outside}, str(project.root))
    blocker = project.suggestion.blockers[0]
    location = {"outside": Location(2, 1), "unmapped": Location(9, 1), "nowhere": None}[where]
    blockers = [dataclasses.replace(blocker, source=location, sink=location if where == "nowhere" else blocker.sink)]
    suggestion = dataclasses.replace(project.suggestion, blockers=blockers)
    agent = ScriptedAgent([])
    outcome = check_suggestion(suggestion, files, str(project.root), agent, None, Budget())
    assert outcome.state == STATE_REJECTED and agent.prompts == []
    assert "no file the agent can open" in outcome.reason


def test_the_debug_level_shows_the_prompt_and_the_response(project: Project, caplog: pytest.LogCaptureFixture) -> None:
    agent = ScriptedAgent([json_answer(verdict="unsure", reason="cannot tell here")])
    with caplog.at_level("DEBUG", logger="BlockerResolution"):
        run(project, agent)
    messages = [r.getMessage() for r in caplog.records if r.name == "BlockerResolution"]
    assert any(m.startswith("Prompt ") and "checking whether a loop" in m for m in messages)
    assert any(m.startswith("Response ") and "cannot tell here" in m for m in messages)


def _with_change(**fields: Any) -> str:
    """an approval which lists a change in other.h for a problem that is no listed blocker"""
    change = {"reason": "the loop calls code that shares state", "evidence": ["other.h:1"]}
    return json_answer(**{**approval(), "changes": [change], **fields})


def test_relaxed_allows_changes_for_problems_that_are_no_listed_blockers(project: Project) -> None:
    project = _with_header(project)
    reviewer = ScriptedAgent([AGREE])
    outcome = run(project, ScriptedAgent([_edits_both(_with_change())]), reviewer, CheckOptions(mode="relaxed"))
    assert outcome.state == STATE_APPROVED and sorted(outcome.patch.entries) == [1, 2]  # type: ignore[union-attr]
    assert [c.evidence for c in outcome.changes] == [["other.h:1"]]
    # identical results, but a change the stricter modes do not allow: the approval is relaxed
    assert outcome.result_differences == "none" and outcome.mode == "relaxed"
    record = outcome.to_dict()
    assert record["changes_outside_blockers"] is True and record["changes"][0]["evidence"] == ["other.h:1"]
    assert "Changes for problems that are no listed blockers:" in reviewer.prompts[0]
    assert "caller of the changed code" in reviewer.prompts[0]


@pytest.mark.parametrize("mode", ["accurate", "rounding"])
def test_the_stricter_modes_send_changes_back(project: Project, mode: str) -> None:
    project = _with_header(project)
    agent = ScriptedAgent([_edits_both(_with_change()), json_answer(verdict="rejected", reason="needs more")])
    outcome = run(project, agent, ScriptedAgent([AGREE]), CheckOptions(mode=mode))
    assert '"changes" must be empty' in agent.prompts[1]
    assert outcome.state == STATE_REJECTED
    assert 'Leave "changes" empty' in agent.prompts[0]


def test_a_change_needs_a_reason_and_evidence(project: Project) -> None:
    answer = json_answer(**{**approval(), "changes": [{"reason": "", "evidence": ["other.h:1"]}]})
    with pytest.raises(AnswerError, match="Change 1 needs"):
        parse_check_answer(answer, 1, ["code.cpp", "other.h"], allow_changes=True)
    # an empty list is no change, in any mode
    empty = json_answer(**{**approval(), "changes": []})
    assert parse_check_answer(empty, 1, ["code.cpp"]).changes == []


def _with_unproven(**fields: Any) -> str:
    """an approval which rests on an assumption the code does not show"""
    unproven = {"assumption": "the input holds no duplicates", "evidence": ["code.cpp:8"]}
    return json_answer(**{**approval(), "unproven_assumptions": [unproven], **fields})


def test_optimistic_allows_unproven_assumptions_and_marks_the_approval(project: Project) -> None:
    reviewer = ScriptedAgent([AGREE])
    agent = ScriptedAgent([edits(APPROVED_SOURCE, _with_unproven())])
    outcome = run(project, agent, reviewer, CheckOptions(mode="optimistic"))
    assert outcome.state == STATE_APPROVED
    assert [u.assumption for u in outcome.unproven] == ["the input holds no duplicates"]
    # identical results, but an assumption the stricter modes do not allow: the approval is optimistic
    assert outcome.result_differences == "none" and outcome.mode == "optimistic"
    record = outcome.to_dict()
    assert record["unproven_assumptions"] == [
        {"assumption": "the input holds no duplicates", "evidence": ["code.cpp:8"]}
    ]
    assert mode_of_record(record) == "optimistic"
    assert "Unproven assumptions (the code does not show them):" in reviewer.prompts[0]
    assert "the input holds no duplicates (code.cpp:8)" in reviewer.prompts[0]
    assert "relies on one it does not list" in reviewer.prompts[0]


def test_an_optimistic_check_without_unproven_assumptions_keeps_the_stricter_mode(project: Project) -> None:
    outcome = run(project, ScriptedAgent([approve()]), ScriptedAgent([AGREE]), CheckOptions(mode="optimistic"))
    assert outcome.state == STATE_APPROVED and outcome.mode == "accurate"


@pytest.mark.parametrize("mode", ["accurate", "rounding", "relaxed"])
def test_the_stricter_modes_send_unproven_assumptions_back(project: Project, mode: str) -> None:
    agent = ScriptedAgent([edits(APPROVED_SOURCE, _with_unproven()), json_answer(verdict="rejected", reason="no")])
    outcome = run(project, agent, ScriptedAgent([AGREE]), CheckOptions(mode=mode))
    assert '"unproven_assumptions" must be empty' in agent.prompts[1]
    assert outcome.state == STATE_REJECTED and outcome.unproven == []


def test_an_unproven_assumption_needs_evidence() -> None:
    answer = json_answer(**{**approval(), "unproven_assumptions": [{"assumption": "x", "evidence": []}]})
    with pytest.raises(AnswerError, match="Unproven assumption 1 needs"):
        parse_check_answer(answer, 1, ["code.cpp"], allow_unproven=True)


def test_the_optimistic_prompts_give_no_example_of_an_assumption(project: Project) -> None:
    # the agent finds its assumptions itself: the prompts name none, e.g. that random draws stay independent
    agent = ScriptedAgent([json_answer(verdict="unsure", reason="?")])
    run(project, agent, options=CheckOptions(mode="optimistic"))
    assert "independent" not in agent.prompts[0]
    assert "independent" not in review_proof_rule_text("optimistic")


@pytest.mark.parametrize(
    "kinds, outside, unproven, mode",
    [
        ((), False, False, "accurate"),
        (("rounding",), True, False, "relaxed"),
        ((), False, True, "optimistic"),
        (("ties",), True, True, "optimistic"),
    ],
)
def test_the_mode_of_an_approval(kinds: Any, outside: bool, unproven: bool, mode: str) -> None:
    assert mode_of_approval(kinds, outside, unproven) == mode
    assert ladder("optimistic") == ["accurate", "rounding", "relaxed", "optimistic"]
