# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from __future__ import annotations

import os
import sys
from typing import Tuple
from argparse import ArgumentParser, Namespace

from discopop_library.GlobalLogger.setup import setup_logger
from discopop_library.BlockerResolution.BlockerResolutionArguments import (
    VERIFY_CHOICES,
    VERIFY_NONE,
)
from discopop_library.BlockerResolution.BlockerResolutionArguments import BlockerResolutionArguments
from discopop_library.PatchRepair.PatchRepairArguments import DEFAULT_HOTSPOT_TYPES
from discopop_library.PatchRepair.workers import DEFAULT_AGENT_JOBS
from discopop_library.BlockerResolution.publish import manage_published
from discopop_library.BlockerResolution.mode_settings import default_modes
from discopop_library.BlockerResolution.modes import ACCURATE, DEFAULT_MODES, MODES, ladder, parse_modes
from discopop_library.BlockerResolution.run import run


def _modes(parser: ArgumentParser, arguments: Namespace) -> Tuple[str, ...]:
    """the selected modes: --modes, or --mode and every stricter one, or --reject-rounding (accurate only)"""
    given = [name for name, value in (("--modes", arguments.modes), ("--mode", arguments.mode)) if value is not None]
    if arguments.reject_rounding:
        given.append("--reject-rounding")
    if len(given) > 1:
        parser.error(" and ".join(given) + " exclude each other")
    if arguments.reject_rounding:
        return (ACCURATE,)
    if arguments.mode is not None:
        return tuple(ladder(arguments.mode))
    if arguments.modes is not None:
        try:
            selected = parse_modes(arguments.modes)
        except ValueError as error:
            parser.error("--modes: " + str(error))
        if not selected:
            parser.error("--modes: select at least one mode")
        return tuple(selected)
    # the project's defaults (Settings > Blocker resolution modes in the GUI), otherwise DiscoPoP's
    return default_modes(arguments.dot_dp_path)


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        description="Resolves the blockers of the unsure suggestions of discopop_explorer --unsure-suggestions "
        "with an LLM agent, which turns them into new candidates. An approved one rests on an assumption the agent "
        "states, and stays apart from DiscoPoP's suggestions."
    )
    # fmt: off
    parser.add_argument("--dot-dp-path", default=os.getcwd(), help="Path to the .discopop folder. Default: current "
                        "directory.")
    parser.add_argument("--project-root", default=None, help="The project; the agent works in a copy of its files. "
                        "Default: the directory holding the .discopop folder.")
    parser.add_argument("-s", "--suggestions", default=None, help="Comma separated pattern ids of unsure suggestions "
                        "to check, whatever their hotspot type. Default: all.")
    parser.add_argument("-ht", "--hotspot-types", default=DEFAULT_HOTSPOT_TYPES, help="Hotspot types of the "
                        "suggestions to check, comma separated (yes, maybe, no). The others are skipped to save agent "
                        "calls on loops which do not matter for the runtime; ids given with -s are checked regardless. "
                        "Without hotspot results every suggestion counts as yes. Default: " + DEFAULT_HOTSPOT_TYPES)
    parser.add_argument("--max-suggestions", type=int, default=0, help="Check at most this many. Default: 0, no limit.")
    parser.add_argument("--prompts", type=int, default=2, help="Independent attempts per suggestion, each with a new "
                        "conversation. Default: 2")
    parser.add_argument("--retries", type=int, default=2, help="Follow-up turns within one attempt for answers which "
                        "cannot be used. Default: 2")
    parser.add_argument("--agent-error-retries", type=int, default=2, help="Calls without an answer (unreachable, "
                        "timeout) allowed per suggestion; they use none of the budget above. Default: 2")
    parser.add_argument("--agent-jobs", type=int, default=DEFAULT_AGENT_JOBS, help="Check this many suggestions at the "
                        "same time, each with one agent at a time; 0: all. More finish sooner, but reach the rate "
                        "limits of the model sooner. Default: " + str(DEFAULT_AGENT_JOBS))
    parser.add_argument("--no-review", dest="review", action="store_false", help="Do not have an approval reviewed "
                        "by a second agent call with a fresh conversation.")
    parser.add_argument("--verify", choices=VERIFY_CHOICES, default=VERIFY_NONE, help="Verify an approval by building "
                        "(build) or building, running and validating (run) it. Only none is implemented so far.")
    parser.add_argument("--connection", default=None, help="Connection of the LLM configuration (shared with "
                        "discopop_patch_repair).")
    parser.add_argument("--backend", default=None, help="LLM agent backend; overrides the connection.")
    parser.add_argument("--model", default=None, help="Model; overrides the connection.")
    parser.add_argument("--agent-timeout", type=float, default=600.0, help="Seconds per agent call. Default: 600")
    parser.add_argument("--llm-config", default=None, help="Alternative LLM configuration file.")
    parser.add_argument("--modes", default=None, help="The modes to check in, comma separated, of: accurate "
                        "(identical results), rounding (floating-point operations in another order), relaxed (also "
                        "other random numbers of the same distributions, another order of elements nothing depends on, "
                        "another choice on ties, changes outside the blockers) and optimistic (as relaxed, and an "
                        "approval may rest on assumptions the code does not prove, listed in its "
                        "unproven_assumptions; may find additional speedups, validate its results). Every loop is "
                        "checked in the widest selected mode; hot loops climb through the selected ones (see "
                        "--no-escalate-yes). Every approval declares its differences and is marked with the mode they "
                        "fit in. Default: the project's defaults (GUI: Settings > Blocker resolution modes, stored in "
                        ".discopop/project/blocker_resolution_modes.json), otherwise " + ",".join(DEFAULT_MODES))
    parser.add_argument("--mode", choices=MODES, default=None, help="Short for --modes with this mode and every "
                        "stricter one.")
    parser.add_argument("--no-escalate-yes", dest="escalate_yes", action="store_false", help="Check the hot loops "
                        "(hotspot type YES) in the widest selected mode only. By default they are checked in each "
                        "selected mode, from the strictest one, until one approves, so that an approval keeps the "
                        "results identical where it can; without hotspot results every loop counts as hot, and none is "
                        "checked twice.")
    parser.add_argument("--reject-rounding", action="store_true", help="The same as --mode " + ACCURATE + ".")
    parser.add_argument("--no-discopop-tools", dest="discopop_tools", action="store_false", help="Do not give "
                        "the agents DiscoPoP's data (side effects of functions, why code was not parallelized) through "
                        "the MCP server. By default they get it if discopop_mcp_server is found, read-only.")
    parser.add_argument("--prompt-dir", default=None, help="Directory with the project's own prompt "
                        "templates (check.md, review.md, retry.md). Default: "
                        ".discopop/project/prompts/blocker_resolution, as edited in the GUI (Settings > Blocker "
                        "resolution prompts). A template not found there is the shipped one.")
    parser.add_argument("--no-use-approved", dest="use_approved", action="store_false", help="Do not put the "
                        "approvals of this run into use. By default they are published to patch_generator/ when the "
                        "run ends (as --publish-approved does), each with the assumption it rests on; "
                        "--withdraw-published takes them back.")
    parser.add_argument("--publish-approved", action="store_true", help="Do not check anything: make the approved "
                        "suggestions (all, or those of -s) usable by the patch applicator, the autotuner and the GUI, "
                        "by copying their patches to patch_generator/. They are marked as approved by an agent and "
                        "never replace a generated patch.")
    parser.add_argument("--withdraw-published", action="store_true", help="Do not check anything: remove the "
                        "published approvals again (all, or those of -s).")
    parser.add_argument("--log", dest="log_level", default="WARNING", help="Log level. Default: WARNING")
    parser.add_argument("--write-log", action="store_true", help="Create a log file.")
    # fmt: on
    return parser


def parse_args() -> BlockerResolutionArguments:
    parser = build_parser()
    arguments = parser.parse_args()
    try:
        return BlockerResolutionArguments(
            log_level=arguments.log_level.upper(),
            write_log=arguments.write_log,
            dot_dp_path=arguments.dot_dp_path,
            project_root=arguments.project_root,
            suggestions=arguments.suggestions,
            hotspot_types=arguments.hotspot_types,
            max_suggestions=arguments.max_suggestions,
            prompts=arguments.prompts,
            retries=arguments.retries,
            agent_error_retries=arguments.agent_error_retries,
            agent_jobs=arguments.agent_jobs,
            review=arguments.review,
            verify=arguments.verify,
            connection=arguments.connection,
            backend=arguments.backend,
            model=arguments.model,
            agent_timeout=arguments.agent_timeout,
            llm_config=arguments.llm_config,
            modes=_modes(parser, arguments),
            escalate_yes=arguments.escalate_yes,
            prompt_dir=arguments.prompt_dir,
            discopop_tools=arguments.discopop_tools,
            use_approved=arguments.use_approved,
            publish_approved=arguments.publish_approved,
            withdraw_published=arguments.withdraw_published,
        )
    except ValueError as error:
        parser.error(str(error))


def main() -> None:
    arguments = parse_args()
    setup_logger(arguments)
    if arguments.publish_approved or arguments.withdraw_published:
        sys.exit(manage_published(arguments))
    sys.exit(run(arguments))


if __name__ == "__main__":
    main()
