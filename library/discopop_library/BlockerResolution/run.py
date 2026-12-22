# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""discopop_blocker_resolution: an LLM agent resolves the blockers of the unsure suggestions of the explorer."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import json
import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from discopop_library.PatchRepair import llm_backends, llm_config
from discopop_library.PathManagement.PathManagement import load_file_mapping
from discopop_library.ProjectManager.services.fingerprint_ignore import load_fingerprint_ignore
from discopop_library.BlockerResolution.BlockerResolutionArguments import BlockerResolutionArguments
from discopop_library.BlockerResolution.check import (
    STATE_APPROVED,
    STATE_FAILED,
    STATE_REJECTED,
    Agent,
    AgentReply,
    Budget,
    CheckCancelled,
    CheckOptions,
    Outcome,
    check_suggestion,
)
from discopop_library.BlockerResolution import hotspots
from discopop_library.BlockerResolution.prompt_store import missing_placeholders, effective_template
from discopop_library.BlockerResolution.discopop_tools import EXECUTABLE as DISCOPOP_TOOLS_EXECUTABLE
from discopop_library.BlockerResolution.discopop_tools import DiscoPoPTools
from discopop_library.BlockerResolution.discopop_tools import locate as locate_discopop_tools
from discopop_library.BlockerResolution.prompt_store import prompt_info
from discopop_library.BlockerResolution.facts import SourceFiles
from discopop_library.BlockerResolution.publish import publish_approved
from discopop_library.BlockerResolution.results import Results
from discopop_library.BlockerResolution.workspace import ProjectChanged, ProjectGuard
from discopop_library.BlockerResolution.workers import Emit, run_jobs
from discopop_library.BlockerResolution.unsure import (
    UNSURE_SUGGESTIONS_FILE,
    Fingerprint,
    UnsureSuggestion,
    UnsureSuggestionsError,
    group_duplicates,
    load_unsure_suggestions,
)

logger = logging.getLogger("BlockerResolution")

# seconds before a call is repeated that got no answer, doubled each time (Budget.agent_error_delay)
AGENT_ERROR_DELAY = 5.0


# What the agent may do, switched on its command line, not only asked for in the prompt: read and edit files in its
# working directory (its copy of the project), nothing else (design/blocker_resolution.md, §5.2).
EDIT = "edit"
READ = "read"
_CLAUDE_TOOLS = {EDIT: "Read,Edit,Write,Grep,Glob", READ: "Read,Grep,Glob"}
_OPENCODE_PERMISSIONS = {
    EDIT: {"edit": "allow", "bash": "deny", "webfetch": "deny"},
    READ: {"edit": "deny", "bash": "deny", "webfetch": "deny"},
}


def restricted(profile: Dict[str, Any], mode: str, tools: Optional[DiscoPoPTools] = None) -> Dict[str, Any]:
    """profile with the agent's tools restricted to mode (EDIT or READ) in its working directory, and to the
    described tools of DiscoPoP's MCP server if tools is given"""
    result = copy.deepcopy(profile)
    backend = llm_backends.backend_of(result)
    if backend == "claude":
        arguments = ["--tools", _CLAUDE_TOOLS[mode], "--strict-mcp-config", "--restricted"]
        if mode == EDIT:
            # nobody answers permission prompts: edits in the working directory must not need one
            arguments += ["--permission-mode", "acceptEdits"]
        if tools is not None:
            arguments += tools.claude_arguments()
        result["extra_args"] = list(result.get("extra_args") or []) + arguments
    elif backend == "opencode":
        # never auto-approve; what is not allowed is denied. Not yet verified against a real opencode run.
        result.setdefault("backend_options", {})["auto"] = False
        result["auto"] = False
        config: Dict[str, Any] = {"permission": _OPENCODE_PERMISSIONS[mode]}
        if tools is not None:
            config.update(tools.opencode_config())
        result["env"] = {**(result.get("env") or {}), "OPENCODE_CONFIG_CONTENT": json.dumps(config)}
    else:
        raise ValueError("the blocker resolution cannot restrict the tools of the backend " + str(backend))
    return result


class BackendAgent:
    """an agent which drives the backend of a profile in the directory it is given"""

    def __init__(
        self,
        profile: Dict[str, Any],
        timeout: float,
        mode: str,
        tools: Optional[DiscoPoPTools] = None,
        cancel: Optional[threading.Event] = None,
    ) -> None:
        self.profile = restricted(profile, mode, tools)
        self.module = llm_backends.for_profile(self.profile)
        self.timeout = timeout
        # stops a running call, whose reply is then no answer
        self.cancel = cancel

    def __call__(self, prompt: str, session: Optional[str], workdir: str) -> AgentReply:
        new_session = None if session else self.module.new_session_id()
        try:
            invocation = llm_backends.run_agent(
                self.module,
                self.profile,
                prompt,
                cwd=workdir,
                timeout=self.timeout,
                session=session,
                new_session=new_session,
                cancel=self.cancel,
            )
        except llm_backends.Cancelled:
            raise CheckCancelled()
        return AgentReply(
            text=invocation.text,
            answered=invocation.ok,
            failure=invocation.failure_reason(),
            session=session or invocation.session_id or new_session,
            events=invocation.raw,
        )


# makes the agents of one suggestion: (mode) -> agent
AgentFactory = Callable[[str], Agent]


def _select(
    suggestions: List[UnsureSuggestion], arguments: BlockerResolutionArguments, classes: Dict[int, str]
) -> Tuple[List[UnsureSuggestion], List[UnsureSuggestion]]:
    """(to check, skipped by the hotspot filter). Explicit ids are checked whatever their hotspot class: whoever names
    them has decided they are worth the agent calls. The filter applies before --max-suggestions, which must not be
    spent on skipped loops."""
    ids = arguments.suggestion_ids()
    skipped: List[UnsureSuggestion] = []
    if ids is not None:
        known = {s.pattern_id for s in suggestions}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise UnsureSuggestionsError("not an unsure suggestion: " + ", ".join(str(i) for i in unknown))
        suggestions = [s for s in suggestions if s.pattern_id in ids]
    else:
        suggestions, skipped = hotspots.split(suggestions, classes, arguments.selected_hotspot_types())
    if arguments.max_suggestions:
        suggestions = suggestions[: arguments.max_suggestions]
    return suggestions, skipped


def _check_in_modes(
    suggestion: UnsureSuggestion,
    modes: List[str],
    check: Callable[[str, str], Outcome],
    transcripts: str,
    emit: Emit,
) -> Outcome:
    """Checks the suggestion in each mode in turn until one approves it; the outcome of the last mode tried, with the
    history of all of them in ``levels`` and their calls summed up. A failure (no usable answer, the agent
    unreachable) ends the ladder: a wider mode would not answer it."""
    outcome: Optional[Outcome] = None
    levels: List[Dict[str, Any]] = []
    calls = unanswered = tool_calls = 0
    for mode in modes:
        if len(modes) > 1:
            emit("mode", pattern_id=suggestion.pattern_id, mode=mode)
        # one transcript directory per mode, so that the attempts of the modes do not overwrite each other
        outcome = check(mode, os.path.join(transcripts, mode) if len(modes) > 1 else transcripts)
        calls += outcome.calls
        unanswered += outcome.unanswered
        tool_calls += outcome.tool_calls
        levels.append(
            {
                "mode": mode,
                "state": outcome.state,
                "verdict": outcome.verdict,
                "reason": outcome.reason,
                "result_differences": outcome.result_differences,
                "calls": outcome.calls,
            }
        )
        if outcome.state != STATE_REJECTED:
            break
    assert outcome is not None
    outcome.calls, outcome.unanswered, outcome.tool_calls = calls, unanswered, tool_calls
    outcome.levels = levels
    return outcome


def _shared_outcome(outcome: Outcome, pattern_id: int) -> Outcome:
    """the outcome of a check for another suggestion of its group (unsure.group_duplicates): the same verdict, patch
    and reasons; the agent calls were spent on the checked suggestion"""
    return dataclasses.replace(
        outcome,
        pattern_id=pattern_id,
        calls=0,
        unanswered=0,
        tool_calls=0,
        levels=[{**level, "calls": 0} for level in outcome.levels],
    )


def _warn_about_custom_templates(prompt_dir: Optional[str]) -> None:
    """a project's own template without the placeholders of the mode keeps the rules it states: the agents do not
    learn which differences the run accepts"""
    for name in ("check", "review"):
        missing = [
            p
            for p in missing_placeholders(name, effective_template(name, prompt_dir))
            if p in ("allowed_differences", "result_differences_format", "change_scope", "proof_rule")
        ]
        if missing:
            message = (
                "The project's prompt template "
                + name
                + ".md lacks "
                + ", ".join("{" + p + "}" for p in missing)
                + ": the agents do not learn which result differences and changes the mode accepts. Reset the "
                "template or add the placeholders (Settings > Blocker resolution prompts)."
            )
            logger.warning(message)
            print(message)


def run(arguments: BlockerResolutionArguments, agent_factory: Optional[AgentFactory] = None) -> int:
    dot = os.path.abspath(arguments.dot_dp_path)
    try:
        unsure = load_unsure_suggestions(dot)
        hotspot_information = hotspots.load(dot)
        classes = hotspots.classify(unsure, hotspot_information)
        suggestions, skipped = _select(unsure, arguments, classes)
    except UnsureSuggestionsError as error:
        logger.error(str(error))
        print(str(error))
        return 1
    project_root = os.path.abspath(arguments.project_root or os.path.dirname(dot))
    files = SourceFiles(load_file_mapping(os.path.join(dot, "FileMapping.txt")), project_root)
    guard = ProjectGuard(project_root)
    # DiscoPoP's data through its MCP server, bound to the project root: the server reads <project>/.discopop
    tools: Optional[DiscoPoPTools] = None
    tools_state = "off"
    if arguments.discopop_tools:
        message = ""
        if os.path.realpath(dot) != os.path.realpath(os.path.join(project_root, ".discopop")):
            message = (
                "DiscoPoP's MCP server reads the data of <project root>/.discopop, but the data is in " + dot + " and "
                "the project root is " + project_root + ": the agents work without DiscoPoP's data."
            )
        else:
            tools = locate_discopop_tools(project_root)
            if tools is None:
                message = (
                    "DiscoPoP's MCP server (" + DISCOPOP_TOOLS_EXECUTABLE + ") was not found, or is too old to be "
                    "bound read-only to a project (--tools readonly --project): the agents work without DiscoPoP's "
                    "data. Install the current version, or pass --no-discopop-tools to silence this."
                )
        tools_state = "on" if tools is not None else "unavailable"
        if message:
            logger.warning(message)
            print(message)
    # the selected modes, strictest first; the widest one is the mode of the run (BlockerResolutionArguments)
    selected_modes: Tuple[str, ...] = tuple(arguments.modes or ())
    run_mode = selected_modes[-1]
    # set when the run ends, also early: the checks still running stop their agents
    cancel = threading.Event()
    options = CheckOptions(
        ignore=load_fingerprint_ignore(os.path.join(dot, "project")),
        prompt_dir=arguments.effective_prompt_dir,
        mode=run_mode,
        discopop_tools=tools is not None,
        cancel=cancel,
    )
    # the hot loops are checked in the strictest mode first: an approval with identical results is worth more calls
    # than one that changes them. Without hotspot results every loop counts as hot, so nothing climbs then.
    escalate = arguments.escalate_yes and bool(hotspot_information) and len(selected_modes) > 1
    _warn_about_custom_templates(options.prompt_dir)

    run_info: Dict[str, Any] = {
        "review_enabled": arguments.review,
        "verify": arguments.verify,
        "run_mode": run_mode,
        "run_modes": list(selected_modes),
        "escalate_yes": escalate,
        "discopop_tools": tools_state,
        "agent_jobs": arguments.agent_jobs,
        # which templates were used: a project can replace them (prompt_store)
        "prompts": prompt_info(options.prompt_dir),
    }
    if agent_factory is None:
        config = llm_config.load_config(
            arguments.llm_config or llm_config.default_config_path(arguments.patch_repair_path)
        )
        profile = llm_config.resolve_connection(
            config, name=arguments.connection, backend_override=arguments.backend, model_override=arguments.model
        )
        run_info["backend"] = llm_backends.backend_of(profile)
        run_info["model"] = profile.get("model")

        def agent_factory(mode: str) -> Agent:
            return BackendAgent(profile, arguments.agent_timeout, mode, tools, cancel)

    budget = Budget(arguments.prompts, arguments.retries, arguments.agent_error_retries, AGENT_ERROR_DELAY)
    results = Results(
        arguments.blocker_resolution_path, Fingerprint.of(os.path.join(dot, UNSURE_SUGGESTIONS_FILE)), run_info
    )
    counts: Dict[str, int] = dict()
    groups: List[List[UnsureSuggestion]] = []
    try:
        if skipped:
            results.skipped_by_hotspot = [
                {"pattern_id": s.pattern_id, "hotspot_type": classes[s.pattern_id]} for s in skipped
            ]
            message = (
                "Skipped "
                + str(len(skipped))
                + " cold suggestion(s), whose hotspot type is not in "
                + arguments.hotspot_types
                + ": "
                + ", ".join(str(s.pattern_id) for s in skipped)
            )
            logger.info(message)
            print(message)
        # written even if nothing is checked: which suggestions were skipped, and why; before the event, so that
        # results.json holds them when it arrives
        results.save()
        if skipped:
            results.progress("skipped_by_hotspot", suggestions=results.skipped_by_hotspot)
        approved_ids: List[int] = []
        results.progress("start", suggestions=[s.pattern_id for s in suggestions])
        groups = group_duplicates(suggestions)

        def judge(group: List[UnsureSuggestion], emit: Emit) -> Outcome:
            """checks one group; in a worker thread if several are checked at once, so it only writes transcripts"""
            suggestion = group[0]
            emit("check", pattern_id=suggestion.pattern_id)
            results.clear_transcripts(suggestion.pattern_id)
            modes = (
                list(selected_modes) if escalate and classes.get(suggestion.pattern_id) == hotspots.YES else [run_mode]
            )
            try:
                return _check_in_modes(
                    suggestion,
                    modes,
                    lambda mode, artifacts: check_suggestion(
                        suggestion,
                        files,
                        project_root,
                        agent_factory(EDIT),
                        agent_factory(READ) if arguments.review else None,
                        budget,
                        artifacts,
                        guard.check,
                        dataclasses.replace(options, mode=mode),
                    ),
                    results.transcripts_dir(suggestion.pattern_id),
                    emit,
                )
            except (ProjectChanged, CheckCancelled):
                raise
            except Exception as error:  # noqa: BLE001 - one suggestion must not end the run
                logger.exception("checking suggestion " + str(suggestion.pattern_id) + " failed")
                return Outcome(suggestion.pattern_id, STATE_FAILED, reason="internal error: " + str(error))

        # closed before the results: no check runs anymore then
        with contextlib.closing(run_jobs(groups, judge, arguments.agent_jobs, results.progress, cancel)) as finished:
            for group, outcome in finished:
                suggestion = group[0]
                if outcome.discopop_tools_failed and run_info["discopop_tools"] == "on":
                    # the backend reported that the server did not start: recorded for this and the following results
                    run_info["discopop_tools"] = "failed"
                    message = "DiscoPoP's MCP server failed to start: the agents worked without DiscoPoP's data."
                    logger.warning(message)
                    print(message)
                # the other members of the group are shown the same facts: the verdict holds for them, without calls
                for member in group:
                    if member is not suggestion:
                        results.progress("check", pattern_id=member.pattern_id, checked_with=suggestion.pattern_id)
                        results.clear_transcripts(member.pattern_id)
                    member_outcome = outcome if member is suggestion else _shared_outcome(outcome, member.pattern_id)
                    results.record(
                        member,
                        member_outcome,
                        classes.get(member.pattern_id),
                        checked_with=None if member is suggestion else suggestion.pattern_id,
                    )
                    counts[outcome.state] = counts.get(outcome.state, 0) + 1
                    if outcome.state == STATE_APPROVED:
                        approved_ids.append(member.pattern_id)
                    results.progress("done", pattern_id=member.pattern_id, state=outcome.state, reason=outcome.reason)
        results.progress("end", counts=counts)
    except ProjectChanged as error:
        results.progress("aborted", reason=str(error))
        logger.error(str(error))
        print("ABORTED: " + str(error))
        return 2
    finally:
        results.close()
    print(
        "Checked "
        + str(len(suggestions))
        + " unsure suggestion(s)"
        + (
            " in " + str(len(groups)) + " check(s), as some show the same loop and blockers"
            if len(groups) < len(suggestions)
            else ""
        )
        + (", skipped " + str(len(skipped)) + " cold suggestion(s)" if skipped else "")
        + (": " + ", ".join(str(n) + " " + state for state, n in sorted(counts.items())) if counts else "")
        + ". Approvals rest on the agent's assumptions; see "
        + os.path.join(arguments.blocker_resolution_path, "results.json")
    )
    if arguments.use_approved and approved_ids:
        # approvals are used unless the user withdraws them (also those of a run without a review): the assumption
        # each rests on is in the marker file
        published = publish_approved(dot, sorted(approved_ids))
        print(
            "In use: "
            + (", ".join(map(str, published.published)) or "nothing")
            + " (withdraw with --withdraw-published)"
        )
        for pattern_id, reason in sorted(published.skipped.items()):
            print("Not in use " + str(pattern_id) + ": " + reason)
    # rejections are results, not errors; a run which judged nothing is one
    if suggestions and counts.get(STATE_FAILED, 0) == len(suggestions):
        return 1
    return 0
