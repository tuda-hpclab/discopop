# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Immutable snapshots of what a GUI panel asks a background job to do.

A panel reads its widgets and Tk variables on the main thread into one of these objects and hands only
the snapshot to the worker thread; the worker never touches a widget or a Tk variable.
"""

from dataclasses import dataclass
from typing import Optional, Tuple

from discopop_library.PatchRepair.PatchRepairArguments import DEFAULT_HOTSPOT_TYPES
from discopop_library.PatchRepair.workers import DEFAULT_AGENT_JOBS


@dataclass(frozen=True)
class ExplorerRequest:
    enable_patterns: str
    jobs: str
    ignore_dependency_states: bool
    # write task-graph dumps for rendering by discopop-gui (``--gui-dump``)
    gui_dump: bool = False
    # Deprecated
    # # open the explorer's own graph visualizer (``--visualize``); the Tk GUI runs a visualized run in-process instead
    # visualize: bool = False

    # also write explorer/unsure_suggestions.json (``--unsure-suggestions``), the input of the blocker resolution
    unsure_suggestions: bool = False


@dataclass(frozen=True)
class SlurmRequest:
    """How the autotuner uses Slurm (``--executor slurm``), on a cluster reached via SSH (``cluster``) or not."""

    # Slurm jobs per stage; not used if the candidates per Slurm job are given
    max_packages: int
    jobs_per_package: Optional[int]
    # Slurm jobs running at the same time, if the candidates per Slurm job are given (0: no limit)
    max_parallel: int
    shared_builds: bool = True
    # its name (``--executor cluster``); empty: the Slurm of this computer
    cluster: str = ""


@dataclass(frozen=True)
class AutotunerRequest:
    configuration: str
    hotspot_types: str
    threads: str
    repetitions: int
    # set when the repetition field held an unusable value, to be reported to the user
    repetitions_warning: Optional[str]
    algorithm: str
    log_level: str
    # "evaluate" or the search mode
    mode: str
    evaluate_ids: Tuple[str, ...]
    # None: the whole search space
    search_space_ids: Optional[Tuple[str, ...]]
    # compile the seq / par candidates one after the other in the kept build tree of their mode (False: a copy of
    # the project per candidate, --no-kept-build-trees)
    kept_build_trees: bool = True
    # how many candidates are built at the same time (--local-workers)
    local_workers: int = 1
    # algorithm 7 (ceiling-guided batch search) only: wall clock budget of the whole search in seconds (0: unlimited)
    # and the configuration the correctness is checked on (empty: the tuning configuration)
    time_budget_s: float = 0.0
    correctness_config: str = ""
    # None: on this computer
    slurm: Optional[SlurmRequest] = None
    # "evaluate" only: only measure the speedup of exactly evaluate_ids: no refinement, no validate.sh
    exact_combination: bool = False
    # then: further numbers of threads to run them with (--scaling-threads)
    scaling_threads: Tuple[int, ...] = ()


@dataclass(frozen=True)
class PatchRepairRequest:
    configuration: str
    hotspot_types: str
    prompts: int
    retries: int
    agent_timeout: int
    log_level: str
    backend: str
    model: str
    dry_run: bool
    # None: all suggestions
    suggestion_ids: Optional[Tuple[str, ...]]
    # a stored connection of the LLM configuration shared with the blocker resolution; None: backend and model
    connection: Optional[str] = None
    # --agent-jobs: how many suggestions are repaired at the same time; 0: all
    agent_jobs: int = DEFAULT_AGENT_JOBS


@dataclass(frozen=True)
class BlockerResolutionRequest:
    # a stored connection of the LLM configuration shared with patch repair; empty: backend and model below
    connection: str
    prompts: int
    retries: int
    agent_timeout: int
    log_level: str
    backend: str
    # empty: the backend's default model
    model: str
    review: bool
    # --modes: the modes to check in (BlockerResolution/modes.py), in the order of MODES; the widest one is the mode
    # of the run, the hot loops climb through the others
    modes: Tuple[str, ...]
    # False: --no-discopop-tools
    discopop_tools: bool
    # 0: no limit
    max_suggestions: int
    # None: all unsure suggestions
    suggestion_ids: Optional[Tuple[str, ...]]
    # comma separated (yes, maybe, no): the others are skipped, the explicit ids above are checked regardless
    hotspot_types: str = DEFAULT_HOTSPOT_TYPES
    # False: --no-use-approved (the approvals stay unused until "Use approved suggestions"); True: in use when it ends
    use_approved: bool = True
    # --agent-jobs: how many suggestions are checked at the same time; 0: all
    agent_jobs: int = DEFAULT_AGENT_JOBS
    # False: --no-escalate-yes (hot loops are checked in the widest selected mode only, not in each selected one)
    escalate_yes: bool = True
