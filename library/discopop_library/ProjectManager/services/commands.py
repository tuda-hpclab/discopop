# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Command lines of the tools the ProjectManager runs as subprocesses (pure functions, easy to test)."""

import os
import sys
from typing import Dict, List, Mapping, Optional

from discopop_library.ProjectManager.services.requests import (
    AutotunerRequest,
    ExplorerRequest,
    PatchRepairRequest,
    BlockerResolutionRequest,
)


def explorer_command(request: ExplorerRequest, python: Optional[str] = None) -> List[str]:
    command = [
        python or sys.executable,
        "-m",
        "discopop_explorer",
        #            "--path",
        #            project_path,
        "--enable-patterns",
        request.enable_patterns,
    ]
    command += ["--log", "WARNING"]
    if request.jobs != "auto":
        command += ["-j", request.jobs]
    if request.ignore_dependency_states:
        command.append("--ignore-dependency-states")
    if request.gui_dump:
        command.append("--gui-dump")
    # Deprecated
    # if request.visualize:
    #     command.append("--visualize")
    if request.unsure_suggestions:
        command.append("--unsure-suggestions")
    return command


def optimizer_command(python: Optional[str] = None) -> List[str]:
    """Predicts the most beneficial combination of the suggestions; runs in the .discopop directory, for
    OMP_NUM_THREADS threads."""
    return [python or sys.executable, "-m", "discopop_library.discopop_optimizer", "-o", "1", "--progress-events"]


def autotuner_command(request: AutotunerRequest, dot_dp_path: str, python: Optional[str] = None) -> List[str]:
    command = [
        python or sys.executable,
        "-m",
        "discopop_library.EmpiricalAutotuning",
        "--dot-dp-path",
        dot_dp_path,
        "-c",
        request.configuration,
        "-ht",
        request.hotspot_types,
        "-A",
        request.algorithm,
        "--log",
        request.log_level,
    ]
    if request.threads != "auto":
        command += ["-t", request.threads]
    # Emitted only when it changes something, so a default tuning run is the command it was before the
    # repetition option existed.
    if request.repetitions > 1:
        command += ["-xr", str(request.repetitions)]
    if not request.kept_build_trees:
        command.append("--no-kept-build-trees")
    if request.local_workers > 1:
        command += ["--local-workers", str(request.local_workers)]
    if request.slurm is not None:
        if request.slurm.cluster:
            # the GUI has asked before
            command += ["--executor", "cluster", "--cluster", request.slurm.cluster, "--confirm-transfer"]
        else:
            command += ["--executor", "slurm"]
        if request.slurm.jobs_per_package is None:
            command += ["--max-packages", str(request.slurm.max_packages)]
        else:
            command += ["--jobs-per-package", str(request.slurm.jobs_per_package)]
            command += ["--max-parallel", str(request.slurm.max_parallel)]
        if not request.slurm.shared_builds:
            command.append("--no-shared-builds")
    # the ceiling-guided batch search (7) only; unset options keep the autotuner's defaults
    if request.algorithm == "7":
        if request.time_budget_s > 0:
            command += ["--time-budget", f"{request.time_budget_s:g}"]
        if request.correctness_config:
            command += ["--correctness-config", request.correctness_config]
    if request.mode == "evaluate":
        if request.evaluate_ids:
            command += ["-s", ",".join(request.evaluate_ids)]
            if request.exact_combination:
                command += ["--skip-removal-pass", "--skip-validation"]
            if request.scaling_threads:
                command += ["--scaling-threads", ",".join(str(count) for count in request.scaling_threads)]
    elif request.search_space_ids is not None:
        command += ["--search-space", ",".join(request.search_space_ids)]
    return command


def patch_repair_command(request: PatchRepairRequest, dot_dp_path: str, python: Optional[str] = None) -> List[str]:
    command = [
        python or sys.executable,
        "-m",
        "discopop_library.PatchRepair",
        "--dot-dp-path",
        dot_dp_path,
        "-c",
        request.configuration,
        "-ht",
        request.hotspot_types,
        "--prompts",
        str(request.prompts),
        "--retries",
        str(request.retries),
        "--agent-timeout",
        str(request.agent_timeout),
        "--agent-jobs",
        str(request.agent_jobs),
        "--log",
        request.log_level,
    ]
    if request.connection:
        # the connection decides the backend and the model
        command += ["--connection", request.connection]
    else:
        if request.backend:
            command += ["--backend", request.backend]
        if request.model:
            command += ["--model", request.model]
    if request.dry_run:
        command.append("--dry-run")
    if request.suggestion_ids is not None:
        command += ["-s", ",".join(request.suggestion_ids)]
    return command


def blocker_resolution_command(
    request: BlockerResolutionRequest, dot_dp_path: str, python: Optional[str] = None
) -> List[str]:
    """``discopop_blocker_resolution`` for the request; the project root is the default, the directory holding
    ``.discopop``, and the prompts are the project's own (as edited under Settings > Blocker resolution prompts)."""
    command = [
        python or sys.executable,
        "-m",
        "discopop_library.BlockerResolution",
        "--dot-dp-path",
        dot_dp_path,
        "--prompts",
        str(request.prompts),
        "--retries",
        str(request.retries),
        "--agent-timeout",
        str(request.agent_timeout),
        "--log",
        request.log_level,
        "--hotspot-types",
        request.hotspot_types,
        "--modes",
        ",".join(request.modes),
        "--agent-jobs",
        str(request.agent_jobs),
    ]
    if request.connection:
        # the connection decides the backend and the model
        command += ["--connection", request.connection]
    else:
        if request.backend:
            command += ["--backend", request.backend]
        if request.model:
            command += ["--model", request.model]
    if not request.review:
        command.append("--no-review")
    if not request.escalate_yes:
        command.append("--no-escalate-yes")
    if not request.discopop_tools:
        command.append("--no-discopop-tools")
    if not request.use_approved:
        command.append("--no-use-approved")
    if request.max_suggestions > 0:
        command += ["--max-suggestions", str(request.max_suggestions)]
    if request.suggestion_ids is not None:
        command += ["-s", ",".join(request.suggestion_ids)]
    return command


def hotspot_analyzer_command(analyzer_executable: str, input_dir: str) -> List[str]:
    return [analyzer_executable, "--input-dir", input_dir]


def environment_with_interpreter_on_path(environment: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """A copy of ``environment`` (default: the process's) whose PATH starts with the running interpreter's bin
    directory, so that the DiscoPoP tools installed next to it are found."""
    result: Dict[str, str] = dict(os.environ if environment is None else environment)
    interpreter_bin = os.path.dirname(sys.executable)
    if interpreter_bin not in result.get("PATH", ""):
        result["PATH"] = interpreter_bin + os.pathsep + result.get("PATH", "")
    return result
