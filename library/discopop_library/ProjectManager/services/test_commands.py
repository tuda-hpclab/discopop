# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import os
import sys

from discopop_library.ProjectManager.services.commands import (
    autotuner_command,
    environment_with_interpreter_on_path,
    explorer_command,
    hotspot_analyzer_command,
    patch_repair_command,
    blocker_resolution_command,
)
from discopop_library.ProjectManager.services.requests import (
    AutotunerRequest,
    SlurmRequest,
    ExplorerRequest,
    PatchRepairRequest,
    BlockerResolutionRequest,
)


def _autotuner(**changes: object) -> AutotunerRequest:
    defaults = dict(
        configuration="tiny",
        hotspot_types="yes,maybe",
        threads="auto",
        repetitions=1,
        repetitions_warning=None,
        algorithm="0",
        log_level="INFO",
        mode="search",
        evaluate_ids=(),
        search_space_ids=None,
    )
    defaults.update(changes)
    return AutotunerRequest(**defaults)  # type: ignore[arg-type]


def test_explorer_command() -> None:
    plain = explorer_command(ExplorerRequest("doall", "auto", False), "py")
    assert plain == ["py", "-m", "discopop_explorer", "--enable-patterns", "doall", "--log", "WARNING"]
    full = explorer_command(ExplorerRequest("doall,reduction", "4", True), "py")
    assert full[-3:] == ["-j", "4", "--ignore-dependency-states"]
    gui_dump = explorer_command(ExplorerRequest("doall", "auto", False, gui_dump=True), "py")
    assert gui_dump == plain + ["--gui-dump"]
    # Deprecated
    # visualized = explorer_command(ExplorerRequest("doall", "auto", False, visualize=True), "py")
    # assert visualized == plain + ["--visualize"]
    unsure = explorer_command(ExplorerRequest("doall", "auto", False, unsure_suggestions=True), "py")
    assert unsure == plain + ["--unsure-suggestions"]


def test_default_autotuner_command_has_no_optional_flags() -> None:
    assert autotuner_command(_autotuner(), "/p/.discopop", "py") == [
        "py",
        "-m",
        "discopop_library.EmpiricalAutotuning",
        "--dot-dp-path",
        "/p/.discopop",
        "-c",
        "tiny",
        "-ht",
        "yes,maybe",
        "-A",
        "0",
        "--log",
        "INFO",
    ]


def test_autotuner_options() -> None:
    command = autotuner_command(_autotuner(threads="8", repetitions=3, search_space_ids=("1", "4")), "d", "py")
    assert command[-6:] == ["-t", "8", "-xr", "3", "--search-space", "1,4"]
    evaluate = autotuner_command(
        _autotuner(mode="evaluate", evaluate_ids=("2", "3"), search_space_ids=("9",)), "d", "py"
    )
    assert evaluate[-2:] == ["-s", "2,3"]
    assert "--search-space" not in evaluate
    exact = autotuner_command(_autotuner(mode="evaluate", evaluate_ids=("2",), exact_combination=True), "d", "py")
    assert exact[-4:] == ["-s", "2", "--skip-removal-pass", "--skip-validation"]
    scaling = _autotuner(mode="evaluate", evaluate_ids=("2",), exact_combination=True, scaling_threads=(2, 8))
    assert autotuner_command(scaling, "d", "py")[-2:] == ["--scaling-threads", "2,8"]
    # nothing selected to evaluate: the search algorithm runs instead
    assert "-s" not in autotuner_command(_autotuner(mode="evaluate"), "d", "py")


def test_patch_repair_command() -> None:
    request = PatchRepairRequest("tiny", "yes", 2, 1, 300, "INFO", "claude", "m", True, ("3",))
    command = patch_repair_command(request, "d", "py")
    assert command[:5] == ["py", "-m", "discopop_library.PatchRepair", "--dot-dp-path", "d"]
    assert command[-7:] == ["--backend", "claude", "--model", "m", "--dry-run", "-s", "3"]
    assert command[command.index("--agent-jobs") + 1] == "4"
    bare = patch_repair_command(PatchRepairRequest("tiny", "yes", 2, 1, 300, "INFO", "", "", False, None), "d", "py")
    assert bare[-2:] == ["--log", "INFO"]
    # a stored connection decides the backend and the model
    stored = PatchRepairRequest("tiny", "yes", 2, 1, 300, "INFO", "claude", "m", False, None, "fast", agent_jobs=0)
    command = patch_repair_command(stored, "d", "py")
    assert command[command.index("--agent-jobs") + 1] == "0"
    assert command[-2:] == ["--connection", "fast"]
    assert "--backend" not in command and "--model" not in command


def _check(**changes: object) -> BlockerResolutionRequest:
    defaults = dict(
        connection="",
        prompts=2,
        retries=1,
        agent_timeout=600,
        log_level="WARNING",
        backend="claude",
        model="sonnet",
        review=True,
        modes=("accurate", "rounding", "relaxed"),
        discopop_tools=True,
        max_suggestions=0,
        suggestion_ids=None,
    )
    defaults.update(changes)
    return BlockerResolutionRequest(**defaults)  # type: ignore[arg-type]


def test_blocker_resolution_command() -> None:
    command = blocker_resolution_command(_check(), "d", "py")
    assert command == [
        "py",
        "-m",
        "discopop_library.BlockerResolution",
        "--dot-dp-path",
        "d",
        "--prompts",
        "2",
        "--retries",
        "1",
        "--agent-timeout",
        "600",
        "--log",
        "WARNING",
        "--hotspot-types",
        "yes,maybe",
        "--modes",
        "accurate,rounding,relaxed",
        "--agent-jobs",
        "4",
        "--backend",
        "claude",
        "--model",
        "sonnet",
    ]
    # the project root and the prompts are the check's defaults: never passed
    assert "--project-root" not in command and "--prompt-dir" not in command
    off = blocker_resolution_command(
        _check(
            backend="",
            model="",
            review=False,
            modes=("accurate", "optimistic"),
            escalate_yes=False,
            discopop_tools=False,
            use_approved=False,
            max_suggestions=3,
            suggestion_ids=("4", "12"),
            hotspot_types="no",
            agent_jobs=0,
        ),
        "d",
        "py",
    )
    assert off[off.index("WARNING") + 1 :] == [
        "--hotspot-types",
        "no",
        "--modes",
        "accurate,optimistic",
        "--agent-jobs",
        "0",
        "--no-review",
        "--no-escalate-yes",
        "--no-discopop-tools",
        "--no-use-approved",
        "--max-suggestions",
        "3",
        "-s",
        "4,12",
    ]
    assert "--backend" not in off and "--model" not in off


def test_a_stored_connection_decides_the_backend_and_the_model() -> None:
    command = blocker_resolution_command(_check(connection="fast"), "d", "py")
    assert command[-2:] == ["--connection", "fast"]
    assert "--backend" not in command and "--model" not in command


def test_hotspot_analyzer_command() -> None:
    assert hotspot_analyzer_command("/bin/a", "merged") == ["/bin/a", "--input-dir", "merged"]


def test_the_interpreter_bin_is_put_on_the_path_once() -> None:
    interpreter_bin = os.path.dirname(sys.executable)
    environment = environment_with_interpreter_on_path({"PATH": "/usr/bin"})
    assert environment["PATH"] == interpreter_bin + os.pathsep + "/usr/bin"
    assert environment_with_interpreter_on_path(environment)["PATH"] == environment["PATH"]


def test_autotuner_command_with_parallel_builds() -> None:
    assert "--local-workers" not in autotuner_command(_autotuner(), "d", "py")
    command = autotuner_command(_autotuner(local_workers=3), "d", "py")
    assert command[command.index("--local-workers") + 1] == "3"


def test_autotuner_command_for_slurm() -> None:
    assert "--executor" not in autotuner_command(_autotuner(), "d", "py")
    jobs = SlurmRequest(max_packages=3, jobs_per_package=None, max_parallel=4)
    command = autotuner_command(_autotuner(slurm=jobs), "d", "py")
    assert command[-4:] == ["--executor", "slurm", "--max-packages", "3"]
    candidates = SlurmRequest(max_packages=3, jobs_per_package=2, max_parallel=0, shared_builds=False)
    command = autotuner_command(_autotuner(slurm=candidates), "d", "py")
    assert command[-5:] == ["--jobs-per-package", "2", "--max-parallel", "0", "--no-shared-builds"]


def test_autotuner_command_for_a_cluster() -> None:
    jobs = SlurmRequest(max_packages=3, jobs_per_package=None, max_parallel=4, cluster="lab")
    command = autotuner_command(_autotuner(slurm=jobs), "d", "py")
    expected = ["--executor", "cluster", "--cluster", "lab", "--confirm-transfer", "--max-packages", "3"]
    assert command[-7:] == expected


def test_autotuner_command_without_kept_build_trees() -> None:
    assert "--no-kept-build-trees" not in autotuner_command(_autotuner(), "d", "py")
    assert "--no-kept-build-trees" in autotuner_command(_autotuner(kept_build_trees=False), "d", "py")


def test_ceiling_search_options_are_passed_for_algorithm_7_only_when_set() -> None:
    default = autotuner_command(_autotuner(algorithm="7"), "d", "py")
    assert "--time-budget" not in default and "--correctness-config" not in default
    command = autotuner_command(
        _autotuner(algorithm="7", time_budget_s=1800.0, correctness_config="tiny", configuration="large"), "d", "py"
    )
    assert command[command.index("--time-budget") + 1] == "1800"
    assert command[command.index("--correctness-config") + 1] == "tiny"
    assert command[command.index("-A") + 1] == "7"


def test_ceiling_search_options_are_ignored_for_other_algorithms() -> None:
    command = autotuner_command(_autotuner(algorithm="6", time_budget_s=60.0, correctness_config="tiny"), "d", "py")
    assert "--time-budget" not in command and "--correctness-config" not in command
