# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Optional, Tuple

from discopop_library.ArgumentClasses.GeneralArguments import GeneralArguments
from discopop_library.HostpotLoader.HotspotType import parse_hotspot_types
from discopop_library.PatchRepair.PatchRepairArguments import DEFAULT_HOTSPOT_TYPES
from discopop_library.BlockerResolution.prompt_store import custom_prompt_dir
from discopop_library.BlockerResolution.modes import DEFAULT_MODES, MODES, ladder

# agent calls wait for the model almost all the time; more at once mostly run into its rate limits
DEFAULT_AGENT_JOBS = 4

VERIFY_NONE = "none"
VERIFY_BUILD = "build"
VERIFY_RUN = "run"
VERIFY_CHOICES = (VERIFY_NONE, VERIFY_BUILD, VERIFY_RUN)


@dataclass
class BlockerResolutionArguments(GeneralArguments):
    """the arguments of discopop_blocker_resolution"""

    dot_dp_path: str
    # the project whose copy the agent works in; default: the directory holding .discopop
    project_root: Optional[str] = None
    # explicit pattern ids, comma separated; all unsure suggestions without
    suggestions: Optional[str] = None
    # the hotspot classes to check, comma separated (yes, maybe, no), as patch repair's; explicit ids are checked
    # whatever their class. Without hotspot results every suggestion counts as yes.
    hotspot_types: str = DEFAULT_HOTSPOT_TYPES
    # stop after checking this many suggestions; 0: no limit
    max_suggestions: int = 0
    prompts: int = 2
    retries: int = 2
    agent_error_retries: int = 2
    # how many suggestions are checked at the same time, each with one agent at a time; 0: all
    agent_jobs: int = DEFAULT_AGENT_JOBS
    review: bool = True
    # verification of an approval by building / running it; only "none" is implemented so far
    verify: str = VERIFY_NONE
    connection: Optional[str] = None
    backend: Optional[str] = None
    model: Optional[str] = None
    agent_timeout: float = 600.0
    llm_config: Optional[str] = None
    # the modes selected for the run (modes.py), in the order of MODES; None: mode and the stricter ones if mode is
    # given, otherwise DEFAULT_MODES. The widest one is the mode of the run: every loop is checked in it, the hot ones
    # climb through the selected modes from the strictest one (escalate_yes)
    modes: Optional[Tuple[str, ...]] = None
    # the mode of the run (the widest selected one); given alone, it selects itself and every stricter mode
    mode: Optional[str] = None
    # check the hot loops (hotspot type YES) in each selected mode, from the strictest one, until one approves
    escalate_yes: bool = True
    # DiscoPoP's data for the agents, through its MCP server (read-only, bound to the project); on if it is found
    discopop_tools: bool = True
    # the project's own prompt templates; default: .discopop/project/prompts/blocker_resolution (see prompt_store)
    prompt_dir: Optional[str] = None
    # approvals are put into use (publish.py) at the end of the run; the user withdraws them if they do not agree with
    # the assumption. False: they stay unused until --publish-approved
    use_approved: bool = True
    # not a check: make approvals usable by the other tools (publish.py), or take them back
    publish_approved: bool = False
    withdraw_published: bool = False

    def __post_init__(self) -> None:
        problems: List[str] = []
        if not os.path.isdir(self.dot_dp_path):
            problems.append("no .discopop directory at " + self.dot_dp_path)
        if self.prompts < 1:
            problems.append("--prompts must be at least 1")
        if self.retries < 0 or self.agent_error_retries < 0 or self.max_suggestions < 0:
            problems.append("--retries, --agent-error-retries and --max-suggestions must not be negative")
        if self.agent_jobs < 0:
            problems.append("--agent-jobs must not be negative")
        try:
            parse_hotspot_types(self.hotspot_types)
        except ValueError as error:
            problems.append("--hotspot-types: " + str(error).rstrip(".") + " (options: yes, maybe, no)")
        if self.modes is None:
            if self.mode is None:
                self.modes = DEFAULT_MODES
            elif self.mode in MODES:
                self.modes = tuple(ladder(self.mode))
            else:
                problems.append("--mode must be one of " + ", ".join(MODES))
                self.modes = DEFAULT_MODES
        unknown = [m for m in self.modes if m not in MODES]
        if unknown:
            problems.append("unknown mode " + ", ".join(unknown) + " (options: " + ", ".join(MODES) + ")")
        self.modes = tuple(m for m in MODES if m in self.modes)
        if not self.modes:
            problems.append("select at least one mode (options: " + ", ".join(MODES) + ")")
        elif self.mode is not None and self.mode != self.modes[-1]:
            problems.append("--mode " + self.mode + " is not the widest of the selected modes " + ", ".join(self.modes))
        self.mode = self.modes[-1] if self.modes else self.mode
        if self.verify not in VERIFY_CHOICES:
            problems.append("--verify must be one of " + ", ".join(VERIFY_CHOICES))
        elif self.verify != VERIFY_NONE:
            problems.append("--verify " + self.verify + " is not implemented yet; use --verify none")
        if self.publish_approved and self.withdraw_published:
            problems.append("--publish-approved and --withdraw-published exclude each other")
        if problems:
            raise ValueError("; ".join(problems))

    @property
    def blocker_resolution_path(self) -> str:
        return os.path.join(self.dot_dp_path, "blocker_resolution")

    @property
    def patch_repair_path(self) -> str:
        """the LLM configuration is shared with patch repair"""
        return os.path.join(self.dot_dp_path, "patch_repair")

    @property
    def effective_prompt_dir(self) -> str:
        return self.prompt_dir or custom_prompt_dir(self.dot_dp_path)

    def selected_hotspot_types(self) -> List[str]:
        """the selected classes, lower case: yes, maybe, no"""
        return [t.name.lower() for t in parse_hotspot_types(self.hotspot_types)]

    def suggestion_ids(self) -> Optional[List[int]]:
        if self.suggestions is None or not self.suggestions.strip():
            return None
        return [int(s) for s in self.suggestions.split(",") if s.strip()]
