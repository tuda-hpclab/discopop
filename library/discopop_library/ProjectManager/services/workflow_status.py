# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The state of each stage of the workflow (configure, profile, ...), for the sidebar of the main window.

Everything here is a stat call or the read of a small file: the statuses are recomputed after every project state
event on the GUI thread, so no profiler output is parsed and nothing is run.
"""

import json
import os
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Mapping, Optional, Set, Tuple

from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.configurations.build_sharing import build_owner_of
from discopop_library.ProjectManager.configurations.builds import ROLE_VALIDATE, list_builds
from discopop_library.ProjectManager.configurations.project_environment import stale_directories_message
from discopop_library.ProjectManager.plots import hotspot_data
from discopop_library.ProjectManager.services import callpath_pruning, openmp_handling
from discopop_library.ProjectManager.services.optimizer_selection import is_good, read_measurements
from discopop_library.ProjectManager.services.source_changes import changed_after
from discopop_library.ProjectManager.services.autotuner_results import autotuner_results_exist
from discopop_library.ProjectManager.services.explorer_state import (
    explorer_prerequisites_met,
    pattern_detection_executed,
    required_explorer_files,
)
from discopop_library.ProjectManager.services.hotspot_build import BUILD_MISMATCH
from discopop_library.ProjectManager.services.hotspot_session import HotspotSession
from discopop_library.ProjectManager.services.hotspot_session import forget_build_states as forget_hotspot_build_states
from discopop_library.ProjectManager.services.patch_repair_view import load_results as load_patch_repair_results
from discopop_library.ProjectManager.services.patches import applied_suggestions, count_patches, has_patches
from discopop_library.ProjectManager.services import blocker_resolution_view
from discopop_library.ProjectManager.services.reports import measured_clusters, results_path

# The keys of the stages; they equal the names of the tabs of the main window (qt_gui/tabs.py re-exports them).
STAGE_SETUP = "Setup"
STAGE_EDITOR = "Editor"
STAGE_BUILD = "Build"
STAGE_PROFILING = "Profiling"
STAGE_EXECUTE = "Execute"
STAGE_REPORT = "Report"
STAGE_HOTSPOT = "Hotspot Detection"
STAGE_PATTERN_DETECTION = "Pattern Detection"
STAGE_BLOCKER_RESOLUTION = "Blocker Resolution"
STAGE_PATCH_REPAIR = "Patch Repair"
STAGE_AUTOTUNING = "Autotuning"
STAGE_APPLY = "Apply Suggestions"


class StageState(Enum):
    DONE = "done"
    STALE = "stale"
    NOT_RUN = "not run"
    LOCKED = "locked"


@dataclass(frozen=True)
class StageStatus:
    state: StageState
    detail: str  # one short line, e.g. "2 suggestions", "sources changed", "needs profiling data"


# the detail of a stage whose results were made from the sources before suggestions were applied or undone
SOURCES_CHANGED = "sources changed"


# what the autotuner is missing (autotuning_missing)
MISSING_PROFILING_DATA = "profiling data"
MISSING_SUGGESTIONS = "suggestions"


def autotuning_missing(dot_dp: str) -> Optional[str]:
    """The first prerequisite of the autotuner that is missing (``MISSING_*``), or None if it can start."""
    if not explorer_prerequisites_met(dot_dp):
        return MISSING_PROFILING_DATA
    if not has_patches(dot_dp):
        return MISSING_SUGGESTIONS
    return None


def autotuning_ready(dot_dp: str) -> bool:
    """Whether the autotuner can start: profiling data and parallelization suggestions exist."""
    return autotuning_missing(dot_dp) is None


# (size, mtime_ns) and count of every execution_results.json read, by path: the file holds the output of every run and
# can be tens of megabytes, the sidebar asks after every burst of events
_execution_result_counts: Dict[str, Tuple[Tuple[int, int], int]] = {}


def count_execution_results(project_dir: str, machine: str = "") -> int:
    """The number of recorded runs in ``execution_results.json`` (configuration -> script -> settings -> runs)."""
    path = os.path.abspath(results_path(project_dir, machine))
    try:
        stat = os.stat(path)
    except OSError:
        return 0
    state = (stat.st_size, stat.st_mtime_ns)
    known = _execution_result_counts.get(path)
    if known is None or known[0] != state:
        known = _execution_result_counts[path] = (state, _count_execution_results(path))
    return known[1]


def _count_execution_results(path: str) -> int:
    try:
        with open(path, "r") as f:
            results: Any = json.load(f)
    except (OSError, ValueError):
        return 0
    if not isinstance(results, dict):
        return 0
    return sum(
        len(runs)
        for scripts in results.values()
        if isinstance(scripts, dict)
        for settings in scripts.values()
        if isinstance(settings, dict)
        for runs in settings.values()
        if isinstance(runs, list)
    )


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _mtime(path: str) -> Optional[float]:
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def detection_is_stale(dot_dp: str) -> bool:
    """Whether a profiling file is newer than the last detection result (``explorer/patterns.json``)."""
    detected = _mtime(os.path.join(dot_dp, "explorer", "patterns.json"))
    if detected is None:
        return False
    # FileMapping.txt is left out: every instrumented build rewrites it (the hotspot build too), without changing
    # the profiling data the detection used
    profiling_files = [path for path in required_explorer_files(dot_dp) if os.path.basename(path) != "FileMapping.txt"]
    return any(profiled is not None and profiled > detected for profiled in map(_mtime, profiling_files))


def _setup_status(arguments: ProjectManagerArguments) -> StageStatus:
    """The shared build: compile.sh, the settings of the sequential build and the ones derived from them."""
    for name in ("compile.sh", "seq_settings.json"):
        if not os.path.isfile(os.path.join(arguments.project_config_dir, name)):
            return StageStatus(StageState.NOT_RUN, f"no {name}")
    if not os.path.isfile(os.path.join(arguments.project_config_dir, "dp_settings.json")):
        return StageStatus(StageState.NOT_RUN, "settings not derived")
    return StageStatus(StageState.DONE, "compile.sh, settings")


def _editor_status(arguments: ProjectManagerArguments, config: Optional[str]) -> StageStatus:
    if not config:
        return StageStatus(StageState.NOT_RUN, "no configuration selected")
    if os.path.isfile(os.path.join(arguments.project_config_dir, config, "execute.sh")):
        return StageStatus(StageState.DONE, config)
    return StageStatus(StageState.NOT_RUN, "no execute.sh")


# the detail of a stage whose data was instrumented with other project directories than the stored ones
OTHER_DIRECTORIES = "project directories changed"


def _instrumented_with_other_directories(arguments: ProjectManagerArguments, mode: str) -> bool:
    return stale_directories_message(arguments.dot_dp, mode, arguments.project_dir) is not None


def _build_status(arguments: ProjectManagerArguments, config: Optional[str]) -> StageStatus:
    """The kept builds of the selected configuration (whether they are current is checked in the Build stage: it
    reads the whole project)."""
    if not config:
        return StageStatus(StageState.NOT_RUN, "no configuration selected")
    owner = build_owner_of(arguments.project_config_dir, config)
    builds = [
        build
        for build in list_builds(arguments.project_dir)
        if build.configuration == owner and build.role != ROLE_VALIDATE
    ]
    modes = sorted({build.mode for build in builds})
    if not modes:
        return StageStatus(StageState.NOT_RUN, "no build")
    # the Build stage compares the sources with the fingerprint of each build itself (it reads the whole project); the
    # sidebar only knows that the applied suggestions are not those the newest build was made with
    if changed_after(arguments.dot_dp, max(build.built_at for build in builds)):
        return StageStatus(StageState.STALE, SOURCES_CHANGED)
    return StageStatus(StageState.DONE, "built: " + ", ".join(modes))


def _profiling_status(arguments: ProjectManagerArguments, config: Optional[str]) -> StageStatus:
    if not explorer_prerequisites_met(arguments.dot_dp):
        return StageStatus(StageState.NOT_RUN, "no profiling data")
    if _instrumented_with_other_directories(arguments, "dp"):
        return StageStatus(StageState.STALE, OTHER_DIRECTORIES)
    if callpath_pruning.stale_message(arguments, config) is not None:
        return StageStatus(StageState.STALE, "call path pruning changed")
    if openmp_handling.stale_message(arguments) is not None:
        return StageStatus(StageState.STALE, "OpenMP flag handling changed")
    profiled = [mtime for mtime in map(_mtime, required_explorer_files(arguments.dot_dp)) if mtime is not None]
    if changed_after(arguments.dot_dp, max(profiled, default=None)):
        return StageStatus(StageState.STALE, SOURCES_CHANGED)
    return StageStatus(StageState.DONE, "profiled")


def _execute_status(runs: int) -> StageStatus:
    if not runs:
        return StageStatus(StageState.NOT_RUN, "no measured runs")
    return StageStatus(StageState.DONE, _plural(runs, "measured run"))


# The build state walks the source tree for the newest modification time, the only part of stage_statuses that is
# not a few stat calls. The GUI asks after every burst of events; within this many seconds the last answer is reused
# (forget_build_states() drops it when the GUI knows the build changed).
BUILD_STATE_MAX_AGE_S = 5.0
_build_states: Dict[Tuple[str, Optional[str]], Tuple[float, str]] = {}


def forget_build_states() -> None:
    """Drop the cached build states (call after a hotspot build or measurement)."""
    _build_states.clear()
    forget_hotspot_build_states()


def _build_state(arguments: ProjectManagerArguments, config: Optional[str]) -> str:
    key = (arguments.dot_dp, config)
    now = time.monotonic()
    cached = _build_states.get(key)
    if cached is not None and now - cached[0] < BUILD_STATE_MAX_AGE_S:
        return cached[1]
    state, _detail = HotspotSession(arguments).build_state(config)
    _build_states[key] = (now, state)
    return state


def _hotspot_status(arguments: ProjectManagerArguments, config: Optional[str]) -> StageStatus:
    if not os.path.exists(hotspot_data.hotspots_json_path(arguments.dot_dp)):
        return StageStatus(StageState.NOT_RUN, "no hotspot results")
    if _instrumented_with_other_directories(arguments, "hd"):
        return StageStatus(StageState.STALE, OTHER_DIRECTORIES)
    # the same rule as the "Instrumented build" line of the Hotspot panel
    state = _build_state(arguments, config)
    if state == BUILD_MISMATCH:
        return StageStatus(StageState.STALE, "sources changed")
    return StageStatus(StageState.DONE, "")


def _pattern_detection_status(arguments: ProjectManagerArguments) -> StageStatus:
    dot_dp = arguments.dot_dp
    if not explorer_prerequisites_met(dot_dp):
        return StageStatus(StageState.LOCKED, "needs profiling data")
    if not pattern_detection_executed(dot_dp):
        return StageStatus(StageState.NOT_RUN, "")
    suggestions = _plural(count_patches(dot_dp), "suggestion")
    if detection_is_stale(dot_dp):
        return StageStatus(StageState.STALE, "profiling data newer than the results")
    if changed_after(dot_dp, _mtime(os.path.join(dot_dp, "explorer", "patterns.json"))):
        return StageStatus(StageState.STALE, SOURCES_CHANGED)
    return StageStatus(StageState.DONE, suggestions)


# the detail of the locked Blocker Resolution stage
NEEDS_UNSURE_SUGGESTIONS = "needs unsure suggestions"
NO_BLOCKED_LOOPS = "no blocked loops"

# the entry count of the last unsure_suggestions.json read, by (path, size, mtime_ns)
_blocked_loop_counts: Dict[Tuple[str, int, int], int] = {}


def unsure_suggestions_are_current(dot_dp: str) -> bool:
    """Whether ``explorer/unsure_suggestions.json`` belongs to the last detection: it is not older than
    ``explorer/patterns.json``. The explorer never deletes the file, so a run without ``--unsure-suggestions`` leaves
    the one of an earlier run behind, which must not count. (The same rule as the blocker resolution branch.)"""
    unsure = _mtime(blocker_resolution_view.unsure_path(dot_dp))
    detected = _mtime(os.path.join(dot_dp, "explorer", "patterns.json"))
    return unsure is not None and (detected is None or unsure >= detected)


def count_blocked_loops(dot_dp: str) -> int:
    """The number of loops in ``explorer/unsure_suggestions.json`` (rejected only for a few dependencies between
    iterations; the input of the blocker resolution); 0 without a readable file or with a leftover of an earlier run
    (``unsure_suggestions_are_current``)."""
    if not unsure_suggestions_are_current(dot_dp):
        return 0
    path = blocker_resolution_view.unsure_path(dot_dp)
    try:
        stat = os.stat(path)
    except OSError:
        return 0
    key = (path, stat.st_size, stat.st_mtime_ns)
    if key not in _blocked_loop_counts:
        _blocked_loop_counts.clear()
        count = 0
        try:
            with open(path, "r") as f:
                document: Any = json.load(f)
            if isinstance(document, dict) and isinstance(document.get("suggestions"), list):
                count = len(document["suggestions"])
        except (OSError, ValueError):
            pass
        _blocked_loop_counts[key] = count
    return _blocked_loop_counts[key]


def _blocker_resolution_status(arguments: ProjectManagerArguments) -> StageStatus:
    """Locked without ``explorer/unsure_suggestions.json`` or blocked loops in it (and without results); stale if the
    check belongs to another explorer run."""
    dot_dp = arguments.dot_dp
    if not blocker_resolution_view.has_unsure_suggestions(dot_dp):
        return StageStatus(StageState.LOCKED, NEEDS_UNSURE_SUGGESTIONS)
    document = blocker_resolution_view.load_document(dot_dp)
    records = blocker_resolution_view.records_of(document)
    if records is None:
        blocked = count_blocked_loops(dot_dp)
        if not blocked:
            return StageStatus(StageState.LOCKED, NO_BLOCKED_LOOPS)
        return StageStatus(StageState.NOT_RUN, _plural(blocked, "blocked loop"))
    if blocker_resolution_view.results_are_stale(dot_dp, document):
        return StageStatus(StageState.STALE, "the explorer ran again")
    approved = len(blocker_resolution_view.approved_ids(records))
    return StageStatus(StageState.DONE, _plural(len(records), "check") + ", " + str(approved) + " approved")


def _patch_repair_status(arguments: ProjectManagerArguments) -> StageStatus:
    dot_dp = arguments.dot_dp
    if not has_patches(dot_dp):
        return StageStatus(StageState.LOCKED, "needs suggestions")
    records = load_patch_repair_results(dot_dp)
    if records is None:
        return StageStatus(StageState.NOT_RUN, "optional")
    return StageStatus(StageState.DONE, _plural(len(records), "result"))


def _autotuning_status(arguments: ProjectManagerArguments) -> StageStatus:
    dot_dp = arguments.dot_dp
    if not explorer_prerequisites_met(dot_dp):
        return StageStatus(StageState.LOCKED, "needs profiling data")
    if not has_patches(dot_dp):
        return StageStatus(StageState.LOCKED, "needs suggestions")
    if autotuner_results_exist(dot_dp) or is_good(list(read_measurements(dot_dp).values())):
        return StageStatus(StageState.DONE, "")
    return StageStatus(StageState.NOT_RUN, "")


def _apply_status(arguments: ProjectManagerArguments) -> StageStatus:
    dot_dp = arguments.dot_dp
    applied = applied_suggestions(dot_dp)
    if applied:
        return StageStatus(StageState.DONE, _plural(len(applied), "suggestion") + " applied")
    if not has_patches(dot_dp):
        return StageStatus(StageState.LOCKED, "needs suggestions")
    return StageStatus(StageState.NOT_RUN, "")


def stage_statuses(arguments: ProjectManagerArguments, config: Optional[str]) -> Dict[str, StageStatus]:
    """The status of every stage of the workflow, by stage key; cheap enough to call after every project event."""
    runs = count_execution_results(arguments.project_dir)
    clusters = measured_clusters(arguments.project_dir)
    reported = runs + sum(count_execution_results(arguments.project_dir, name) for name in clusters)
    return {
        STAGE_SETUP: _setup_status(arguments),
        STAGE_EDITOR: _editor_status(arguments, config),
        STAGE_BUILD: _build_status(arguments, config),
        STAGE_PROFILING: _profiling_status(arguments, config),
        STAGE_EXECUTE: _execute_status(runs),
        STAGE_HOTSPOT: _hotspot_status(arguments, config),
        STAGE_PATTERN_DETECTION: _pattern_detection_status(arguments),
        STAGE_BLOCKER_RESOLUTION: _blocker_resolution_status(arguments),
        STAGE_PATCH_REPAIR: _patch_repair_status(arguments),
        STAGE_AUTOTUNING: _autotuning_status(arguments),
        STAGE_APPLY: _apply_status(arguments),
        STAGE_REPORT: StageStatus(
            StageState.DONE if reported else StageState.NOT_RUN, _plural(reported, "execution result")
        ),
    }


# the stages of the standard path that only experts need (they need an LLM connection): hidden in the sidebar unless
# the user asks for them or the project gives a reason (expert_stages_to_show)
EXPERT_STAGES = (STAGE_BLOCKER_RESOLUTION, STAGE_PATCH_REPAIR)


def recommended_next_stage(statuses: Mapping[str, StageStatus]) -> Optional[str]:
    """The stage the user should open next on the standard path, or None if nothing is left to do.

    Decided from the stage states alone (``stage_statuses``), first match wins:

    1. *Project Setup* is not done (compile.sh / settings missing) -> Project Setup.
    2. *Configuration Setup* is not done (no configuration with an execute.sh) -> Configuration Setup.
    3. The profiling data is not done (not run, or stale because the instrumentation settings changed): *Hotspots*
       if there are no hotspot results at all (never because they are stale: they are optional and only sharpen the
       hotness of the suggestions), else *Profiling*.
    4. *Pattern Detection* is not run or stale (its input is newer) -> Pattern Detection.
    5. *Autotuning* is not run -> Autotuning; it records its measurements as execution results.
    6. *Autotuning* is locked (no suggestions to tune) and nothing was measured yet (*Execute* not run) -> Execute.
    7. nothing: the standard path is complete (*Build*, which every run does on demand, and the expert stages
       *Blocker Resolution* and *Patch Repair* are never recommended; the sidebar marks blocked loops separately).

    A locked stage is never recommended (a stage of rules 3-4 is locked only if the one before it is not done).
    """

    def state(stage: str) -> Optional[StageState]:
        status = statuses.get(stage)
        return status.state if status is not None else None

    def open_(stage: str) -> bool:
        return state(stage) in (StageState.NOT_RUN, StageState.STALE)

    if state(STAGE_SETUP) is not None and state(STAGE_SETUP) != StageState.DONE:
        return STAGE_SETUP
    if state(STAGE_EDITOR) is not None and state(STAGE_EDITOR) != StageState.DONE:
        return STAGE_EDITOR
    if state(STAGE_PROFILING) is not None and state(STAGE_PROFILING) != StageState.DONE:
        return STAGE_HOTSPOT if state(STAGE_HOTSPOT) == StageState.NOT_RUN else STAGE_PROFILING
    if open_(STAGE_PATTERN_DETECTION):
        return STAGE_PATTERN_DETECTION
    if state(STAGE_AUTOTUNING) == StageState.NOT_RUN:
        return STAGE_AUTOTUNING
    if state(STAGE_AUTOTUNING) == StageState.LOCKED and state(STAGE_EXECUTE) == StageState.NOT_RUN:
        return STAGE_EXECUTE
    return None


def expert_stages_to_show(statuses: Mapping[str, StageStatus], show_all: bool) -> Set[str]:
    """The expert stages (``EXPERT_STAGES``) the sidebar shows: all of them if ``show_all`` (the user's switch),
    else those that are not locked and have a reason: *Blocker Resolution* when the pattern detection found blocked
    loops (it is then not locked) or it has results; *Patch Repair* when it has results. A stage with data is never
    hidden."""
    if show_all:
        return set(EXPERT_STAGES)
    shown: Set[str] = set()
    blocker = statuses.get(STAGE_BLOCKER_RESOLUTION)
    if blocker is not None and blocker.state != StageState.LOCKED:
        shown.add(STAGE_BLOCKER_RESOLUTION)
    patch_repair = statuses.get(STAGE_PATCH_REPAIR)
    if patch_repair is not None and patch_repair.state in (StageState.DONE, StageState.STALE):
        shown.add(STAGE_PATCH_REPAIR)
    return shown
