# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

from discopop_library.ProjectManager.configurations.project_environment import (
    ProjectDirectories,
    record_instrumented_directories,
)
from discopop_library.ProjectManager.services.excluded_directories import save_excluded_directories
from discopop_library.ProjectManager.plots import hotspot_data
from discopop_library.ProjectManager.services.hotspot_build import BUILD_CURRENT, BUILD_MISMATCH, BUILD_NONE
from discopop_library.ProjectManager.services.hotspot_session import HotspotSession
from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.services import workflow_status
from discopop_library.BlockerResolution.unsure import Fingerprint
from discopop_library.ProjectManager.services.workflow_status import (
    OTHER_DIRECTORIES,
    forget_build_states,
    STAGE_APPLY,
    STAGE_AUTOTUNING,
    STAGE_EDITOR,
    STAGE_EXECUTE,
    STAGE_BUILD,
    STAGE_PROFILING,
    STAGE_SETUP,
    STAGE_HOTSPOT,
    STAGE_PATCH_REPAIR,
    STAGE_BLOCKER_RESOLUTION,
    STAGE_PATTERN_DETECTION,
    STAGE_REPORT,
    StageState,
    StageStatus,
    autotuning_ready,
    count_execution_results,
    stage_statuses,
)


@pytest.fixture(autouse=True)
def _no_cached_build_states() -> None:
    """The build state cache is module level: a test must not see the answer of another one."""
    forget_build_states()


def make_arguments(root: Path) -> ProjectManagerArguments:
    (root / ".discopop" / "project" / "configs").mkdir(parents=True)
    return ProjectManagerArguments(
        log_level="WARNING",
        write_log=False,
        project_root=str(root),
        full_execute=False,
        list=False,
        execute_configurations="",
        execute_inplace=False,
        skip_cleanup=False,
        generate_report=False,
        show_report=False,
        initialize_directory=False,
        apply_suggestions=None,
        reset=False,
        reset_execution_results=False,
        gui=True,
        label_prefix="",
        timeout_execution=None,
        timeout_compilation=None,
        timeout_validation=None,
        gui_toolkit="qt",
    )


def touch(path: str, content: str = "x", mtime: float = 0.0) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
    if mtime:
        os.utime(path, (mtime, mtime))


def profile(dot_dp: str, mtime: float = 0.0) -> None:
    for name in ("Data.xml", "dynamic_dependencies.txt", "loop_counter_output.txt", "reduction.txt"):
        touch(os.path.join(dot_dp, "profiler", name), mtime=mtime)
    touch(os.path.join(dot_dp, "FileMapping.txt"), mtime=mtime)


def add_patches(dot_dp: str, count: int = 2) -> None:
    for i in range(count):
        touch(os.path.join(dot_dp, "patch_generator", str(i), "a.patch"))


def statuses(arguments: ProjectManagerArguments, config: str = "") -> Dict[str, StageStatus]:
    return stage_statuses(arguments, config or None)


def test_empty_project(tmp_path: Path) -> None:
    result = statuses(make_arguments(tmp_path))
    assert result[STAGE_EDITOR].state == StageState.NOT_RUN
    assert result[STAGE_SETUP] == StageStatus(StageState.NOT_RUN, "no compile.sh")
    assert result[STAGE_PROFILING] == StageStatus(StageState.NOT_RUN, "no profiling data")
    assert result[STAGE_BUILD] == StageStatus(StageState.NOT_RUN, "no configuration selected")
    assert result[STAGE_EXECUTE] == StageStatus(StageState.NOT_RUN, "no measured runs")
    assert result[STAGE_HOTSPOT].state == StageState.NOT_RUN
    assert result[STAGE_PATTERN_DETECTION] == StageStatus(StageState.LOCKED, "needs profiling data")
    assert result[STAGE_PATCH_REPAIR] == StageStatus(StageState.LOCKED, "needs suggestions")
    assert result[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.LOCKED, "needs unsure suggestions")
    assert result[STAGE_AUTOTUNING] == StageStatus(StageState.LOCKED, "needs profiling data")
    assert result[STAGE_REPORT] == StageStatus(StageState.NOT_RUN, "0 execution results")


def test_setup(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    touch(os.path.join(arguments.project_config_dir, "compile.sh"))
    assert statuses(arguments)[STAGE_SETUP] == StageStatus(StageState.NOT_RUN, "no seq_settings.json")
    touch(os.path.join(arguments.project_config_dir, "seq_settings.json"), "{}")
    assert statuses(arguments)[STAGE_SETUP] == StageStatus(StageState.NOT_RUN, "settings not derived")
    touch(os.path.join(arguments.project_config_dir, "dp_settings.json"), "{}")
    assert statuses(arguments)[STAGE_SETUP] == StageStatus(StageState.DONE, "compile.sh, settings")


def test_editor(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    assert statuses(arguments, "A")[STAGE_EDITOR].state == StageState.NOT_RUN
    os.makedirs(os.path.join(arguments.project_config_dir, "A"))
    assert statuses(arguments, "A")[STAGE_EDITOR] == StageStatus(StageState.NOT_RUN, "no execute.sh")
    touch(os.path.join(arguments.project_config_dir, "A", "execute.sh"))
    assert statuses(arguments, "A")[STAGE_EDITOR] == StageStatus(StageState.DONE, "A")


def test_execute_and_report_count_runs(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    results = {"A": {"execute.sh": {"s1": [{"time": 1}, {"time": 2}], "s2": [{"time": 3}]}}, "B": "junk"}
    touch(os.path.join(arguments.project_dir, "execution_results.json"), json.dumps(results))
    assert count_execution_results(arguments.project_dir) == 3
    profile(arguments.dot_dp)
    result = statuses(arguments, "A")
    assert result[STAGE_EXECUTE] == StageStatus(StageState.DONE, "3 measured runs")
    assert result[STAGE_REPORT] == StageStatus(StageState.DONE, "3 execution results")


def test_the_times_of_clusters_count_for_the_report_only(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    results = {"A": {"execute.sh": {"s1": [{"time": 1}, {"time": 2}]}}}
    for name in ("lab", "other"):
        touch(os.path.join(arguments.project_dir, "clusters", name, "execution_results.json"), json.dumps(results))
    result = statuses(arguments, "A")
    assert result[STAGE_REPORT] == StageStatus(StageState.DONE, "4 execution results")
    assert result[STAGE_EXECUTE].state != StageState.DONE


def test_the_run_count_is_read_again_only_after_a_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arguments = make_arguments(tmp_path)
    path = os.path.join(arguments.project_dir, "execution_results.json")
    touch(path, json.dumps({"A": {"execute.sh": {"s1": [{"time": 1}]}}}))
    reads: List[str] = []
    original = workflow_status._count_execution_results

    def counted(file: str) -> int:
        reads.append(file)
        return original(file)

    monkeypatch.setattr(workflow_status, "_count_execution_results", counted)
    assert count_execution_results(arguments.project_dir) == 1
    assert count_execution_results(arguments.project_dir) == 1
    assert len(reads) == 1
    touch(path, json.dumps({"A": {"execute.sh": {"s1": [{"time": 1}, {"time": 2}]}}}))
    assert count_execution_results(arguments.project_dir) == 2
    assert len(reads) == 2
    os.remove(path)
    assert count_execution_results(arguments.project_dir) == 0


def test_unreadable_execution_results(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    touch(os.path.join(arguments.project_dir, "execution_results.json"), "{not json")
    assert count_execution_results(arguments.project_dir) == 0
    assert statuses(arguments)[STAGE_EXECUTE] == StageStatus(StageState.NOT_RUN, "no measured runs")
    profile(arguments.dot_dp)
    assert statuses(arguments)[STAGE_PROFILING] == StageStatus(StageState.DONE, "profiled")


def test_hotspot_done_and_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arguments = make_arguments(tmp_path)
    touch(hotspot_data.hotspots_json_path(arguments.dot_dp), "{}")
    state = {"value": (BUILD_CURRENT, "")}
    monkeypatch.setattr(HotspotSession, "build_state", lambda self, config: state["value"])
    assert statuses(arguments)[STAGE_HOTSPOT].state == StageState.DONE
    state["value"] = (BUILD_MISMATCH, "Changed since the build: project_files.")
    # the build state is reused for a few seconds; the GUI drops it after events and when it is activated
    assert statuses(arguments)[STAGE_HOTSPOT].state == StageState.DONE
    forget_build_states()
    assert statuses(arguments)[STAGE_HOTSPOT] == StageStatus(StageState.STALE, "sources changed")


def test_the_hotspot_build_state_follows_the_kept_build(tmp_path: Path) -> None:
    session = HotspotSession(make_arguments(tmp_path))
    assert session.build_state("tiny") == (BUILD_NONE, "No instrumented build yet.")
    assert session.serving_build_config("tiny") == "tiny" and session.serving_build_config(None) is None


def test_pattern_detection_states(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    dot_dp = arguments.dot_dp
    profile(dot_dp, mtime=1000.0)
    assert statuses(arguments)[STAGE_PATTERN_DETECTION].state == StageState.NOT_RUN
    add_patches(dot_dp, 2)
    touch(os.path.join(dot_dp, "explorer", "patterns.json"), "{}", mtime=2000.0)
    assert statuses(arguments)[STAGE_PATTERN_DETECTION] == StageStatus(StageState.DONE, "2 suggestions")
    os.utime(os.path.join(dot_dp, "profiler", "Data.xml"), (3000.0, 3000.0))
    assert statuses(arguments)[STAGE_PATTERN_DETECTION].state == StageState.STALE


def test_pattern_detection_without_patterns_file_is_not_stale(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    profile(arguments.dot_dp, mtime=1000.0)
    os.makedirs(os.path.join(arguments.dot_dp, "explorer"))
    assert statuses(arguments)[STAGE_PATTERN_DETECTION] == StageStatus(StageState.DONE, "0 suggestions")


def test_patch_repair(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    dot_dp = arguments.dot_dp
    assert statuses(arguments)[STAGE_PATCH_REPAIR].state == StageState.LOCKED
    add_patches(dot_dp, 3)
    assert statuses(arguments)[STAGE_PATCH_REPAIR].state == StageState.NOT_RUN
    touch(os.path.join(dot_dp, "patch_repair", "results.json"), json.dumps({"suggestions": {"0": {}, "1": {}}}))
    assert statuses(arguments)[STAGE_PATCH_REPAIR] == StageStatus(StageState.DONE, "2 results")


def test_autotuning(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    dot_dp = arguments.dot_dp
    assert not autotuning_ready(dot_dp)
    profile(dot_dp)
    assert statuses(arguments)[STAGE_AUTOTUNING] == StageStatus(StageState.LOCKED, "needs suggestions")
    add_patches(dot_dp)
    assert autotuning_ready(dot_dp)
    assert statuses(arguments)[STAGE_AUTOTUNING].state == StageState.NOT_RUN
    touch(os.path.join(dot_dp, "auto_tuner", "results.json"), "{}")
    assert statuses(arguments)[STAGE_AUTOTUNING].state == StageState.DONE


def test_the_build_state_is_reused_for_a_while(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from discopop_library.ProjectManager.services import workflow_status

    calls: List[Optional[str]] = []

    def build_state(_session: object, config: Optional[str]) -> Tuple[str, str]:
        calls.append(config)
        return ("ok", "")

    from discopop_library.ProjectManager.services.hotspot_session import HotspotSession

    monkeypatch.setattr(HotspotSession, "build_state", build_state)
    arguments = make_arguments(tmp_path)
    workflow_status.forget_build_states()
    assert workflow_status._build_state(arguments, "a") == "ok"
    workflow_status._build_state(arguments, "a")
    assert calls == ["a"]
    workflow_status.forget_build_states()
    workflow_status._build_state(arguments, "a")
    assert calls == ["a", "a"]


def exclude(arguments: ProjectManagerArguments, directory: str) -> None:
    save_excluded_directories(arguments.project_dir, [directory])


def test_data_instrumented_with_other_directories_is_stale(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    profile(arguments.dot_dp)
    touch(hotspot_data.hotspots_json_path(arguments.dot_dp), "{}")
    record_instrumented_directories(arguments.dot_dp, "dp", ProjectDirectories(excluded=("src",)))
    record_instrumented_directories(arguments.dot_dp, "hd", ProjectDirectories(excluded=("src",)))
    exclude(arguments, "src")
    assert statuses(arguments)[STAGE_PROFILING] == StageStatus(StageState.DONE, "profiled")
    assert statuses(arguments)[STAGE_HOTSPOT].state == StageState.DONE
    exclude(arguments, "lib")
    assert statuses(arguments)[STAGE_PROFILING] == StageStatus(StageState.STALE, OTHER_DIRECTORIES)
    assert statuses(arguments)[STAGE_HOTSPOT] == StageStatus(StageState.STALE, OTHER_DIRECTORIES)


def test_profiling_is_stale_when_it_was_pruned_differently(tmp_path: Path) -> None:
    from discopop_library.ProjectManager.services import callpath_pruning

    arguments = make_arguments(tmp_path)
    profile(arguments.dot_dp)
    touch(
        os.path.join(arguments.dot_dp, "instrumented_project_directories.json"),
        json.dumps({"dp": {"included": [], "excluded": []}}),
    )
    touch(hotspot_data.hotspots_json_path(arguments.dot_dp), json.dumps({"code_regions": [{"hotness": "YES"}]}))
    callpath_pruning.record_state(arguments.dot_dp, callpath_pruning.state_of({}, arguments.dot_dp))
    assert statuses(arguments)[STAGE_PROFILING] == StageStatus(StageState.DONE, "profiled")
    # pruning is switched on after the data was profiled without it
    callpath_pruning.save_callpath_pruning(arguments.project_dir, callpath_pruning.CallpathPruning(enabled=True))
    assert statuses(arguments)[STAGE_PROFILING] == StageStatus(StageState.STALE, "call path pruning changed")


def test_blocker_resolution(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    dot_dp = arguments.dot_dp
    unsure = os.path.join(dot_dp, "explorer", "unsure_suggestions.json")
    results = os.path.join(dot_dp, "blocker_resolution", "results.json")
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.LOCKED, "needs unsure suggestions")
    touch(unsure, json.dumps({"format_version": 1, "suggestions": []}), mtime=1000.0)
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.LOCKED, "no blocked loops")
    touch(unsure, json.dumps({"format_version": 1, "suggestions": [1]}), mtime=1000.0)
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.NOT_RUN, "1 blocked loop")
    fingerprint = Fingerprint.of(unsure).to_dict()
    entries = [{"pattern_id": 1, "state": "approved"}, {"pattern_id": 2, "state": "rejected"}]
    touch(results, json.dumps({"explorer_output": fingerprint, "suggestions": entries}))
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.DONE, "2 checks, 1 approved")
    # the explorer ran again: the ids may name other loops now
    touch(unsure, json.dumps({"format_version": 1, "suggestions": [1]}), mtime=2000.0)
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.STALE, "the explorer ran again")
    # an unreadable results file counts as not run
    touch(results, "{broken")
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.NOT_RUN, "1 blocked loop")


# ---- the Apply Suggestions stage ----


def test_apply_stage_states(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    dot_dp = arguments.dot_dp
    assert statuses(arguments)[STAGE_APPLY] == StageStatus(StageState.LOCKED, "needs suggestions")
    add_patches(dot_dp, 2)
    assert statuses(arguments)[STAGE_APPLY] == StageStatus(StageState.NOT_RUN, "")
    touch(os.path.join(dot_dp, "patch_applicator", "applied_suggestions.json"), json.dumps({"applied": ["0", "1"]}))
    assert statuses(arguments)[STAGE_APPLY] == StageStatus(StageState.DONE, "2 suggestions applied")


def test_stages_made_from_the_old_sources_are_stale_after_a_change(tmp_path: Path) -> None:
    from discopop_library.ProjectManager.configurations.builds import BuildRecord, write_build
    from discopop_library.ProjectManager.services.patches import EMPTY_STATE
    from discopop_library.ProjectManager.services.source_changes import record_source_change

    arguments = make_arguments(tmp_path)
    dot_dp = arguments.dot_dp
    profile(dot_dp, mtime=1000.0)
    touch(os.path.join(dot_dp, "explorer", "patterns.json"), "{}", mtime=1100.0)
    os.makedirs(arguments.project_config_dir + "/tiny", exist_ok=True)
    write_build(
        arguments.project_dir,
        BuildRecord("tiny_seq", "tiny", "seq", [], "f", str(tmp_path / "tree"), 1200.0, 1.0, "compile.sh"),
    )
    before = statuses(arguments, "tiny")
    assert before[STAGE_BUILD] == StageStatus(StageState.DONE, "built: seq")
    assert before[STAGE_PROFILING] == StageStatus(StageState.DONE, "profiled")
    assert before[STAGE_PATTERN_DETECTION].state == StageState.DONE

    # suggestions were applied (or undone) after all of them were made
    touch(os.path.join(dot_dp, "patch_applicator", "applied_suggestions.json"), json.dumps({"applied": ["1"]}), 2000.0)
    record_source_change(dot_dp, "apply", ["1"], EMPTY_STATE, when=2000.0)
    after = statuses(arguments, "tiny")
    assert after[STAGE_BUILD] == StageStatus(StageState.STALE, "sources changed")
    assert after[STAGE_PROFILING] == StageStatus(StageState.STALE, "sources changed")
    assert after[STAGE_PATTERN_DETECTION] == StageStatus(StageState.STALE, "sources changed")

    # a stage that ran again afterwards is current again
    profile(dot_dp, mtime=3000.0)
    touch(os.path.join(dot_dp, "explorer", "patterns.json"), "{}", mtime=3100.0)
    write_build(
        arguments.project_dir,
        BuildRecord("tiny_seq", "tiny", "seq", [], "f", str(tmp_path / "tree"), 3200.0, 1.0, "compile.sh"),
    )
    again = statuses(arguments, "tiny")
    assert again[STAGE_BUILD].state == again[STAGE_PROFILING].state == StageState.DONE
    assert again[STAGE_PATTERN_DETECTION].state == StageState.DONE


def test_blocked_loops_are_counted(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    unsure = os.path.join(arguments.dot_dp, "explorer", "unsure_suggestions.json")
    assert workflow_status.count_blocked_loops(arguments.dot_dp) == 0
    touch(unsure, json.dumps({"format_version": 1, "suggestions": [{"pattern_id": 3}, {"pattern_id": 4}]}))
    assert workflow_status.count_blocked_loops(arguments.dot_dp) == 2
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.NOT_RUN, "2 blocked loops")
    # the cache follows the file
    touch(unsure, json.dumps({"suggestions": [{"pattern_id": 3}]}), mtime=6000.0)
    assert workflow_status.count_blocked_loops(arguments.dot_dp) == 1
    for broken in ("{broken", "[1, 2]", json.dumps({"suggestions": "x"})):
        touch(unsure, broken, mtime=5000.0 + len(broken))
        assert workflow_status.count_blocked_loops(arguments.dot_dp) == 0


ALL_STAGES = (
    STAGE_SETUP,
    STAGE_EDITOR,
    STAGE_BUILD,
    STAGE_PROFILING,
    STAGE_EXECUTE,
    STAGE_REPORT,
    STAGE_HOTSPOT,
    STAGE_PATTERN_DETECTION,
    STAGE_BLOCKER_RESOLUTION,
    STAGE_PATCH_REPAIR,
    STAGE_AUTOTUNING,
)


def _states(**states: StageState) -> Dict[str, StageStatus]:
    """All stages done except the given ones (keys are the stage keys with spaces as underscores)."""
    keys = {key.replace(" ", "_"): key for key in ALL_STAGES}
    result = {key: StageStatus(StageState.DONE, "") for key in keys.values()}
    for name, state in states.items():
        result[keys[name]] = StageStatus(state, "")
    return result


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({}, None),
        ({"Setup": StageState.NOT_RUN}, STAGE_SETUP),
        ({"Setup": StageState.NOT_RUN, "Editor": StageState.NOT_RUN}, STAGE_SETUP),
        ({"Editor": StageState.NOT_RUN}, STAGE_EDITOR),
        ({"Profiling": StageState.NOT_RUN, "Hotspot_Detection": StageState.NOT_RUN}, STAGE_HOTSPOT),
        # stale hotspots are optional: not worth a detour
        ({"Profiling": StageState.NOT_RUN, "Hotspot_Detection": StageState.STALE}, STAGE_PROFILING),
        ({"Profiling": StageState.NOT_RUN, "Hotspot_Detection": StageState.DONE}, STAGE_PROFILING),
        ({"Profiling": StageState.STALE, "Hotspot_Detection": StageState.DONE}, STAGE_PROFILING),
        # a finished profiling is not sent back to the hotspots
        ({"Hotspot_Detection": StageState.NOT_RUN, "Pattern_Detection": StageState.NOT_RUN}, STAGE_PATTERN_DETECTION),
        ({"Pattern_Detection": StageState.STALE}, STAGE_PATTERN_DETECTION),
        ({"Autotuning": StageState.NOT_RUN}, STAGE_AUTOTUNING),
        # the autotuner needs suggestions; without them the program is only measured
        ({"Autotuning": StageState.LOCKED, "Execute": StageState.NOT_RUN}, STAGE_EXECUTE),
        ({"Autotuning": StageState.LOCKED}, None),
        # the autotuner records measurements itself
        ({"Execute": StageState.NOT_RUN}, None),
        # the expert stages and Build are never recommended
        (
            {"Blocker_Resolution": StageState.NOT_RUN, "Patch_Repair": StageState.NOT_RUN, "Build": StageState.NOT_RUN},
            None,
        ),
    ],
)
def test_recommended_next_stage(overrides: Dict[str, StageState], expected: Optional[str]) -> None:
    assert workflow_status.recommended_next_stage(_states(**overrides)) == expected


def test_recommended_next_stage_of_an_empty_project(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    assert workflow_status.recommended_next_stage(statuses(arguments)) == STAGE_SETUP


def test_recommended_next_stage_follows_a_real_project(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    configs = arguments.project_config_dir
    for name in ("compile.sh", "seq_settings.json", "dp_settings.json"):
        touch(os.path.join(configs, name))
    assert workflow_status.recommended_next_stage(statuses(arguments, "c")) == STAGE_EDITOR
    touch(os.path.join(configs, "c", "execute.sh"))
    assert workflow_status.recommended_next_stage(statuses(arguments, "c")) == STAGE_HOTSPOT
    profile(arguments.dot_dp)
    assert workflow_status.recommended_next_stage(statuses(arguments, "c")) == STAGE_PATTERN_DETECTION


def test_expert_stages_are_hidden_without_a_reason() -> None:
    everything = _states(Blocker_Resolution=StageState.LOCKED, Patch_Repair=StageState.LOCKED)
    assert workflow_status.expert_stages_to_show(everything, False) == set()
    assert workflow_status.expert_stages_to_show(everything, True) == set(workflow_status.EXPERT_STAGES)


def test_blocked_loops_show_the_blocker_resolution() -> None:
    unlocked = _states(Blocker_Resolution=StageState.NOT_RUN, Patch_Repair=StageState.LOCKED)
    assert workflow_status.expert_stages_to_show(unlocked, False) == {STAGE_BLOCKER_RESOLUTION}


def test_expert_stages_with_results_are_not_hidden() -> None:
    results = _states(Blocker_Resolution=StageState.STALE, Patch_Repair=StageState.DONE)
    assert workflow_status.expert_stages_to_show(results, False) == set(workflow_status.EXPERT_STAGES)


def test_a_leftover_unsure_file_counts_no_blocked_loops(tmp_path: Path) -> None:
    arguments = make_arguments(tmp_path)
    dot_dp = arguments.dot_dp
    unsure = os.path.join(dot_dp, "explorer", "unsure_suggestions.json")
    touch(unsure, json.dumps({"suggestions": [{"pattern_id": 1}]}), mtime=1000.0)
    # no patterns.json: nothing to compare with
    assert workflow_status.count_blocked_loops(dot_dp) == 1
    # a later detection (without --unsure-suggestions) left the file behind
    touch(os.path.join(dot_dp, "explorer", "patterns.json"), "[]", mtime=2000.0)
    assert workflow_status.count_blocked_loops(dot_dp) == 0
    assert statuses(arguments)[STAGE_BLOCKER_RESOLUTION] == StageStatus(StageState.LOCKED, "no blocked loops")
    # the detection that wrote it is the last one
    os.utime(unsure, (2000.0, 2000.0))
    assert workflow_status.count_blocked_loops(dot_dp) == 1
