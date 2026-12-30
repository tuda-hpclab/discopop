# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from dataclasses import dataclass
import logging
import os
from pathlib import Path
from typing import Optional
from discopop_library.ArgumentClasses.GeneralArguments import GeneralArguments
from discopop_library.BlockerResolution.modes import parse_modes
from discopop_library.ProjectManager.configurations.compile_script import resolve_compile_script_path
from discopop_library.ProjectManager.configurations.repetitions import DEFAULT_TUNING_REPETITIONS

logger = logging.getLogger("AutotunerArguments")


# Slurm jobs per stage, and how many of them run at the same time if the candidates per Slurm job are given
DEFAULT_MAX_PACKAGES = 4
DEFAULT_MAX_PARALLEL = 4


@dataclass
class AutotunerArguments(GeneralArguments):
    """Container Class for the arguments passed to the discopop autotuner"""

    dot_dp_path: str
    skip_cleanup: bool
    sanitize: bool
    configuration: str
    suggestions: Optional[str]
    allow_plots: bool
    thread_count: int
    project_path: str = ""
    configuration_path: str = ""
    hotspot_types: str = ""
    algorithm: int = 0
    search_space: Optional[str] = None
    # also search the suggestions an LLM agent approved and published (discopop_blocker_resolution, which publishes its
    # approvals unless told not to): published means the user has not withdrawn them, so they are searched by default
    include_agent_approved: bool = True
    # of those, only the approvals of these modes (comma separated: accurate, rounding, relaxed; the mode their
    # declared result differences fit in, BlockerResolution/modes.py); empty: all
    agent_approved_modes: str = ""
    # Build every candidate but run none of them: the search then answers "does this
    # configuration compile?" instead of "how fast is it?". Nothing is measured, so no
    # candidate can be ranked -- the mode exists for callers that only care about
    # compilability, above all discopop_patch_repair, which needs the compiler's
    # diagnostics for a single suggestion and would otherwise pay a full program run
    # per invocation.
    compile_only: bool = False
    # Compile the seq / par candidates one after the other in the kept build tree of their mode (incrementally, if
    # the configuration has a compile_incremental.sh) instead of in a copy of the project each; see
    # EmpiricalAutotuning/Classes/CodeConfiguration.uses_kept_build_trees.
    kept_build_trees: bool = True
    # How many candidates of a stage are built at the same time (executor.LocalExecutor); they are run one by one
    local_workers: int = 1
    # Where the stages are executed: "local", "slurm" (slurm_executor.py) or "cluster" (cluster_site.py). A stage is
    # divided into at most ``max_packages`` Slurm jobs or, if it is set, into Slurm jobs of at most
    # ``jobs_per_package`` candidates, of which ``max_parallel`` run at the same time (0: no limit). Candidates are
    # built on shared nodes first, each in a copy of the project, and exclusive nodes only run them; without
    # ``shared_builds`` they are built there as well, one after the other in the same build tree.
    executor: str = "local"
    max_packages: int = DEFAULT_MAX_PACKAGES
    jobs_per_package: Optional[int] = None
    max_parallel: int = DEFAULT_MAX_PARALLEL
    slurm_options: str = ""
    shared_builds: bool = True
    slurm_build_options: str = ""
    # the header of the Slurm jobs (slurm_header.SlurmHeader)
    slurm_header: str = ""
    slurm_build_header: Optional[str] = None
    # it is the stored one, which a resumed search reads again (e.g. with a higher memory limit)
    slurm_header_stored: bool = False
    # the name of the cluster, and what is kept there instead of what its settings say (Cluster/settings.py)
    cluster: str = ""
    cluster_cleanup: Optional[str] = None
    # do not ask before the first transfer of the project
    confirm_transfer: bool = False
    # ProjectManagerArguments.execution_records, set for a package
    execution_records: Optional[str] = None
    # Tuning knobs of the hotspot-guided region descent (-A 6). Defaults are chosen so
    # the algorithm can be run without any of them.
    noise_threshold: float = 0.02
    hs_min_share: float = 0.01
    max_measurements: int = 0
    skip_removal_pass: bool = False
    # with a given selection: only its speedup is of interest, validate.sh is not run
    skip_validation: bool = False
    # with a given selection: it is run with these numbers of threads as well (comma separated)
    scaling_threads: Optional[str] = None
    # Overrides every configuration's stored "read the execution time from the
    # program's output" setting; see
    # discopop_library.ProjectManager.configurations.execution_time. The tuner
    # ranks candidates by measured runtime, so which of the two times is measured
    # decides what it optimizes for.
    execution_time_regex: Optional[str] = None
    # How often each candidate's execute.sh is run before its time is decided; the
    # median of the repetitions is what the candidate is ranked by. Separate from
    # the count used for the final measurements on purpose: the search runs one
    # program execution per candidate and repeating every one of them multiplies
    # the tuning time, while the noise a repetition removes only has to be smaller
    # than the improvement the search is asked to detect (--noise-threshold).
    execution_repetitions: int = DEFAULT_TUNING_REPETITIONS
    # Knobs of the ceiling-guided batch search (-A 7), see optimization/ceiling_guided_combination.py.
    # Wall clock budget (seconds) of the whole tuner run (from the start of Autotuner.run), 0 = unlimited.
    time_budget: float = 0.0
    # The (smaller) configuration the compile checks and correctness runs use; None = the tuning configuration.
    correctness_config: Optional[str] = None
    # A batch that realized less than this share of the gain its ceiling promised is accepted with a warning.
    gain_warning_share: float = 0.5
    # Whether the Amdahl ceilings cap a loop's speedup by its iteration count (from the dependence profiling input).
    iteration_cap: bool = True
    # go on with the unfinished search these arguments are from (run_file.py)
    resume: bool = False
    # Seconds after which -A 3 and -A 6 end their search, 0: never. None: the default of the executor, one hour on
    # this computer and none with Slurm, where the time in the queue counts as well.
    search_time_limit: Optional[int] = None
    # seed of the random numbers of -A 3; None: drawn by Autotuner.run
    seed: Optional[int] = None

    def __post_init__(self) -> None:
        if self.search_time_limit is None:
            self.search_time_limit = 3600 if self.executor == "local" else 0
        self.project_path = str(Path(self.dot_dp_path).parent.absolute())
        self.configuration_path = os.path.join(self.dot_dp_path, "project", "configs", self.configuration)
        if self.agent_approved_modes:
            # raises ValueError for an unknown mode
            parse_modes(self.agent_approved_modes)
        self.__validate()
        if self.correctness_config is not None:
            self.__validate_correctness_config(self.correctness_config)

    def log(self) -> None:
        logger.debug("Arguments:")
        for entry in self.__dict__:
            logger.debug("-- " + str(entry) + ": " + str(self.__dict__[entry]))

    def __validate(self) -> None:
        """Validate the arguments passed to the discopop autotuner, e.g check if given files exist"""

        required_files = [
            self.project_path,
            self.dot_dp_path,
            os.path.join(self.dot_dp_path, "FileMapping.txt"),
            os.path.join(self.dot_dp_path, "profiler"),
            os.path.join(self.dot_dp_path, "explorer"),
            os.path.join(self.dot_dp_path, "patch_generator"),
            os.path.join(self.dot_dp_path, "line_mapping.json"),
            os.path.join(self.dot_dp_path, "project"),
            os.path.join(self.dot_dp_path, "project", "configs"),
            os.path.join(self.dot_dp_path, "project", "configs", self.configuration),
            os.path.join(self.dot_dp_path, "project", "configs", "seq_settings.json"),
            resolve_compile_script_path(os.path.join(self.dot_dp_path, "project", "configs"), self.configuration),
            os.path.join(self.dot_dp_path, "project", "configs", self.configuration, "execute.sh"),
        ]
        for file in required_files:
            if not os.path.exists(file):
                raise FileNotFoundError(file)

    def __validate_correctness_config(self, name: str) -> None:
        """The correctness configuration needs what any configuration needs to be compiled and run."""
        configs_dir = os.path.join(self.dot_dp_path, "project", "configs")
        for file in [
            os.path.join(configs_dir, name),
            resolve_compile_script_path(configs_dir, name),
            os.path.join(configs_dir, name, "execute.sh"),
        ]:
            if not os.path.exists(file):
                raise FileNotFoundError(file)
