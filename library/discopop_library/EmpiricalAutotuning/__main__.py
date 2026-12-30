# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from argparse import ArgumentParser, Namespace
import os
import shlex
import shutil
import sys
from contextlib import closing
from dataclasses import replace
from typing import Optional

from discopop_library.Cluster.connection import Connection
from discopop_library.Cluster.project import RemoteProject
from discopop_library.Cluster.settings import (
    CLEANUPS,
    ClusterError,
    cluster_directory,
    cluster_names,
    load_cluster,
)
from discopop_library.EmpiricalAutotuning.ArgumentClasses import (
    DEFAULT_MAX_PACKAGES,
    DEFAULT_MAX_PARALLEL,
    AutotunerArguments,
)
from discopop_library.GlobalLogger.setup import setup_logger
from discopop_library.EmpiricalAutotuning.Autotuner import ReferenceConfigurationFailed, discard_unfinished, run
from discopop_library.EmpiricalAutotuning.executor import print_at_end
from discopop_library.EmpiricalAutotuning.leaving import SearchLeft, handle_signals
from discopop_library.EmpiricalAutotuning.run_file import ResumeError, RunFile
from discopop_library.EmpiricalAutotuning.slurm import SlurmError, slurm_status
from discopop_library.EmpiricalAutotuning.slurm_header import (
    SlurmHeader,
    header_problems,
    load_header,
    parse_options,
    read_header,
    read_text,
    required_options,
    with_setup,
)
from discopop_library.ProjectManager.configurations.execution_time import (
    DEFAULT_EXECUTION_TIME_REGEX,
    DEFAULT_EXECUTION_TIME_TAG,
    EXECUTION_TIME_DISABLED,
    validate_execution_time_regex,
)
from discopop_library.ProjectManager.configurations.repetitions import (
    DEFAULT_TUNING_REPETITIONS,
    validate_repetitions,
)
from discopop_library.ProjectManager.services.unfinished_search import unfinished_search


def parse_args() -> AutotunerArguments:
    """Parse the arguments passed to the discopop autotuner"""
    parser = ArgumentParser(description="DiscoPoP Autotuner")

    cpu_count = os.cpu_count()
    if cpu_count is None:
        non_null_default_core_count = 2
    else:
        non_null_default_core_count = int(cpu_count / 2)

    # fmt: off
    parser.add_argument("--dot-dp-path", type=str, default=os.getcwd(), help="Path to the .discopop folder. Default: "
    "$(cwd)")
    parser.add_argument("-c", "--config", default="tiny", help="Configurations to be used for the autotuning. Default: "
    "tiny")
    parser.add_argument("-s", "--suggestions", help="If specified, the comma separated list of suggestions will be "
    "applied and compared to the baseline.")
    parser.add_argument("--no-agent-approved", dest="include_agent_approved", action="store_false", help="Do not "
    "search the suggestions an LLM agent approved and published (discopop_blocker_resolution). By default they are "
    "searched like DiscoPoP's own: they rest on the agent's assumption, not on DiscoPoP's analysis, and the search "
    "keeps them only if they pay off. discopop_blocker_resolution --withdraw-published takes them back for good.")
    parser.add_argument("--agent-approved-modes", default="", help="Search only the agent-approved suggestions of "
    "these modes, comma separated: accurate (identical results), rounding (identical up to rounding), relaxed (also "
    "other random numbers, another order, other ties). Use relaxed only with a validate.sh that accepts such results. "
    "Default: all published.")
    parser.add_argument("--search-space", dest="search_space", default=None, help="If specified, restrict the "
    "optimization algorithm's search space to this comma separated list of suggestion ids (and ranges are NOT expanded "
    "here; pass explicit ids). With -A 0, a listed id the hotspot loader could not classify is measured as well. "
    "Ignored when -s/--suggestions is given.")
    parser.add_argument("-t", "--threads", type=int, default=None, help="Value of "
    "OMP_NUM_THREADS used during execution. Default: os.cpu_count()/2 = " + str(non_null_default_core_count) + "; has "
    "to be given with --executor cluster")
    parser.add_argument("-ht", "--hotspot-types", type=str, default="yes,no,maybe", help="Hotspot types to be "
    "considered. If no hotspot information exists, all suggestions will be classified as 'yes'. Options: yes,no,maybe. "
    "Default: yes,no,maybe")
    parser.add_argument("--log", type=str, default="WARNING", help="Specify log level: DEBUG, INFO, WARNING, ERROR, "
    "CRITICAL")
    parser.add_argument("--write-log", action="store_true", help="Create Logfile.")
    parser.add_argument("-p", "--plot", action="store_true", help="Allow the creation of interactive plots.")
    parser.add_argument("-A", "--algorithm", type=int, default=0, help="Optimization algorithm. Values: 0: no "
    "combination of suggestions. 1: linear combination. 3: evolutionary combination. 4: greedy forward search (O(N) "
    "evaluations). 5: coordinate descent / bit-flip local search. 6: hotspot-guided region descent (deterministic, "
    "requires hotspot detection results). 7: ceiling-guided batch search: ranks suggestions by their Amdahl ceiling, "
    "checks correctness on --correctness-config, times only promising batches on -c, within --time-budget (requires "
    "hotspot detection results). Default: 0.")
    parser.add_argument("--noise-threshold", dest="noise_threshold", type=float, default=0.02, help="[-A 6, 7] "
    "Relative runtime improvement a suggestion must achieve to be accepted, e.g. 0.02 for 2 percent. Larger values "
    "make the search more robust against measurement noise. Default: 0.02")
    parser.add_argument("--hs-min-share", dest="hs_min_share", type=float, default=0.01, help="[-A 6] Ignore hot loops "
    "whose longest measured run is below this fraction of the hottest loop's. Default: 0.01")
    parser.add_argument("--max-measurements", dest="max_measurements", type=int, default=0, help="[-A 6, 7] Stop the "
    "search after this many compile-and-execute cycles (-A 7: timed runs on -c). 0 disables the limit. Note that a "
    "search stopped by this limit is no longer reproducible. Default: 0")
    parser.add_argument("--skip-removal-pass", dest="skip_removal_pass", action="store_true", help="[-A 6] Skip the "
    "final pass that checks whether an accepted suggestion can be removed again. [-s] Measure exactly the given "
    "suggestions, without the refinement that removes the ones slowing their code region down.")
    parser.add_argument("--skip-validation", action="store_true", help="[-s] Only compare the runtimes: validate.sh "
                        "is not run, so a wrong output is not noticed.")
    parser.add_argument("--scaling-threads", default=None, metavar="COUNTS", help="[-s] Run the given suggestions with "
                        "these numbers of threads as well (comma separated), in the same build. The runs only show how "
                        "the program scales: they do not change the result, and nothing is compiled for them.")
    parser.add_argument("--time-budget", dest="time_budget", type=float, default=0.0, help="[-A 7] Hard wall clock "
    "budget of the whole tuner run in seconds, measured from its start (the reference runs, compile checks, "
    "correctness runs and timed runs all count). Steps whose estimate does not fit into what is left are not started "
    "and running ones are stopped at the deadline; the best result so far is reported if that ends the search "
    "(search_complete: false in results.json). 0 = unlimited. Default: 0")
    parser.add_argument("--search-time-limit", dest="search_time_limit", type=int, default=None, metavar="SECONDS",
    help="[-A 3, 6] End the search after this time and keep the best result so far. It is checked between "
    "generations resp. measurements, so the search may overshoot it. 0: no limit. Default: 3600 with "
    "--executor local, 0 with slurm and cluster, where the time in the queue counts as well. -A 7 has "
    "--time-budget instead.")
    parser.add_argument("--correctness-config", dest="correctness_config", default=None, help="[-A 7] Configuration "
    "(e.g. a small input) on which suggestions are compile-checked and checked for correctness, so that only "
    "promising and correct combinations are timed on -c. Default: -c itself (nothing is saved then).")
    parser.add_argument("--gain-warning-share", dest="gain_warning_share", type=float, default=0.5, help="[-A 7] A "
    "batch of several suggestions that realized less than this share of the gain its Amdahl ceiling promised is "
    "accepted with a warning naming the suspected members. Default: 0.5")
    parser.add_argument("--no-iteration-cap", dest="iteration_cap", action="store_false", help="Amdahl ceilings: do "
    "not limit a loop's speedup by its iteration count. The counts come from the dependence profiling input; a loop "
    "whose trip count grows with the input is under-counted when profiled on a small input, which lowers its "
    "ceiling. Default: the cap is on.")
#    parser.add_argument("--project-path", type=str, default=os.getcwd(), help="Root path of the project to be tuned. \
#                        Important: Project root will be copied multiple times! It has to contain the executable scripts
#                        DP_COMPILER.sh and DP_EXECUTE.sh! \
#                        DP_COMPILER.sh must allow the inclusion of OpenMP pragmas into the code. \
#                        DP_EXECUTE.sh may return not 0, if either the execution or validation of the result failed. \
#                        A third script DP_VALIDATE.sh might be added to add a validation step, where return code 0 is
#                        interpreted as a success, i.e. a valid result.")
    parser.add_argument("--compile-only", dest="compile_only", action="store_true", help="Build every candidate but "
    "execute none of them. Nothing is measured, so no candidate is ranked and no speedup is reported; the run only "
    "answers whether each configuration compiles. Intended for checking the applicability of suggestions, e.g. by "
    "discopop_patch_repair.")
    parser.add_argument("--no-kept-build-trees", dest="kept_build_trees", action="store_false", help="Compile every "
    "candidate in a copy of the project of its own (deleted after its run) instead of one after the other in the "
    "kept build tree of its mode, which the project manager's builds use as well and which compile_incremental.sh "
    "compiles incrementally. Needs a copy of the project per candidate at a time.")
    parser.add_argument("--local-workers", type=int, default=1, metavar="N", help="Build up to N candidates at the "
    "same time, for searches that try several independent ones (-A 0, -A 3, --compile-only). Runs are never parallel, "
    "so the measurements are not affected. Needs a build tree per worker (deleted at the end) and the memory of N "
    "compilations: if compile.sh already uses all cores (make -j), a larger N gains little. Default: 1")
    parser.add_argument("--executor", choices=["local", "slurm", "cluster"], default="local", help="Where the "
    "candidates are built and run: on this computer, one after the other, or as jobs of a Slurm cluster, several at "
    "a time. Useful "
    "for searches that try several independent candidates (-A 0, -A 3, --compile-only); for the others, submit the "
    "whole tuner as one Slurm job instead. The project's parent directory must be on a file system the nodes share. "
    "cluster: the same on a cluster this computer reaches via SSH (discopop_cluster add); the project is copied there, "
    "while the search itself stays here. Default: local")
    parser.add_argument("--cluster", default=None, metavar="NAME", help="[cluster] The cluster, as described "
    "with discopop_cluster add. Default: the only one")
    parser.add_argument("--cluster-cleanup", choices=CLEANUPS, default=None, help="[cluster] What is kept of "
    "the project on the cluster, instead of what its settings say")
    parser.add_argument("--confirm-transfer", action="store_true", help="[cluster] Do not ask before the project is "
    "transferred to the cluster for the first time")
    division = parser.add_mutually_exclusive_group()
    division.add_argument("--max-packages", type=int, default=None, metavar="M", help="[slurm, cluster] Divide the "
    "candidates of a stage into at most M Slurm jobs. Default: 4")
    division.add_argument("--jobs-per-package", type=int, default=None, metavar="N", help="[slurm, cluster] Divide "
    "the candidates of a stage into Slurm jobs of at most N candidates.")
    parser.add_argument("--max-parallel", type=int, default=None, metavar="P", help="[--jobs-per-package] Run at most "
    "P of the Slurm jobs at the same time; 0: no limit. Default: 4")
    parser.add_argument("--slurm-options", default="", metavar="OPTIONS", help="[slurm, cluster] Options for sbatch "
    "in one argument, e.g. --slurm-options=\"-p partition -t 1:00:00\". The time limit applies to a Slurm job, i.e. to "
    "all of its candidates.")
    parser.add_argument("--slurm-build-options", default="", metavar="OPTIONS", help="[slurm, cluster] Further "
    "options for the Slurm jobs that build candidates, which share their nodes with other jobs, e.g. "
    "--slurm-build-options=\"-c 4\" for builds with make -j")
    parser.add_argument("--slurm-header", default=None, metavar="FILE", help="[slurm, cluster] Use the #SBATCH lines "
    "and commands (module load) of FILE as the header of the job files instead of the stored header, which is that of "
    "the project (.discopop/project/slurm/header.sh, header_build.sh) or else the default in ~/.discopop_config/slurm")
    parser.add_argument("--slurm-build-header", default=None, metavar="FILE", help="[slurm, cluster] Lines to add to "
    "the header for the Slurm jobs that build candidates; the same option replaces the one in the header")
    parser.add_argument("--print-slurm-job", action="store_true", help="[slurm, cluster] Print the job files and "
    "exit. Nothing is submitted.")
    parser.add_argument("--no-shared-builds", dest="shared_builds", action="store_false", help="[slurm, cluster] "
    "Build the candidates on the exclusive nodes that run them, one after the other in the same build tree, instead of "
    "in Slurm jobs of their own on shared nodes. Waits only once per stage in the queue and uses "
    "compile_incremental.sh, but reserves whole nodes for the builds as well.")
    parser.add_argument("--skip-cleanup", action="store_true", help="Disable the deletion of created code variants. "
    "May require a lot of disk space.")
    parser.add_argument("--sanitize", action="store_true", help="Enable the invocation of ThreadSanitizer if "
    "DP_COMPILE_SANITIZE.sh and DP_EXECUTE_SANITIZE.sh are provided.")
    parser.add_argument("-xr", "--execution-repetitions", type=int, default=DEFAULT_TUNING_REPETITIONS,
                        help="Run each candidate this many times and rank it by the median of the measured times, so "
                        "that a single noisy run cannot decide the search. Note that this multiplies the tuning time: "
                        "the search performs one program execution per candidate. Repeating the final measurements "
                        "instead (discopop_project_manager --execution-repetitions) keeps the search cheap while still "
                        "reporting a stable runtime. Default: "
                        "" + str(DEFAULT_TUNING_REPETITIONS) + " (measure each candidate once); the measured runs are "
                        "repeated by default instead.")

    parser.add_argument("-etr", "--execution-time-regex", nargs="?", const=DEFAULT_EXECUTION_TIME_REGEX, default=None,
                        help="Rank candidates by the execution time reported in the console output of execute.sh "
                        "instead of its wall clock time. Expects a regular expression whose first capture group holds "
                        "the value, e.g. 'Total time:\\s*([0-9.]+)'. Given without a value, the tag "
                        "'<" + DEFAULT_EXECUTION_TIME_TAG + ">value</" + DEFAULT_EXECUTION_TIME_TAG + ">' is searched "
                        "for. Overrides the per configuration setting stored in execution_time.json; pass an empty "
                        "string to disable the search even where a configuration enables it. If omitted, the "
                        "configuration's own setting applies.")

    parser.add_argument("--resume", action="store_true", help="Go on with the search of this project that was left "
    "or killed. What was measured already is not measured again. The search keeps its own options.")
    parser.add_argument("--discard-unfinished", action="store_true", help="Give up the unfinished search of this "
    "project and delete what it left behind.")

    # fmt:  is provided.

    arguments = parser.parse_args()
    if arguments.resume or arguments.discard_unfinished:
        return _unfinished_search(arguments, parser)

    # Reject an unusable pattern here rather than letting the whole search run on
    # wall clock times it was told not to use.
    if arguments.execution_time_regex not in (None, EXECUTION_TIME_DISABLED):
        regex_error = validate_execution_time_regex(arguments.execution_time_regex)
        if regex_error is not None:
            print("ERROR: --execution-time-regex: " + regex_error)
            sys.exit(1)

    # A count of zero would leave every candidate unmeasured and therefore unrankable.
    repetitions_error = validate_repetitions(arguments.execution_repetitions)
    if repetitions_error is not None:
        print("ERROR: --execution-repetitions: " + repetitions_error)
        sys.exit(1)

    if arguments.skip_validation and arguments.suggestions is None:
        print("ERROR: --skip-validation needs a selection (-s): a search has to know which results are correct")
        sys.exit(1)

    if arguments.scaling_threads is not None:
        counts = arguments.scaling_threads.split(",")
        if arguments.suggestions is None or arguments.compile_only:
            print("ERROR: --scaling-threads needs a selection (-s) that is run")
            sys.exit(1)
        if not all(count.isdecimal() and int(count) > 0 for count in counts):
            print("ERROR: --scaling-threads needs a comma separated list of positive numbers")
            sys.exit(1)

    if arguments.local_workers < 1:
        print("ERROR: --local-workers must be at least 1")
        sys.exit(1)

    slurm_error = _check_slurm_options(arguments) or _check_cluster_options(arguments)
    if slurm_error is not None:
        print("ERROR: " + slurm_error)
        sys.exit(1)
    if arguments.threads is None:
        arguments.threads = non_null_default_core_count
    try:
        header = _slurm_header(arguments)
    except (OSError, ValueError) as error:
        print("ERROR: the header of the Slurm jobs cannot be used: " + str(error))
        sys.exit(1)

    if arguments.time_budget < 0:
        print("ERROR: --time-budget must not be negative")
        sys.exit(1)

    if arguments.search_time_limit is not None and arguments.search_time_limit < 0:
        print("ERROR: --search-time-limit must not be negative")
        sys.exit(1)

    tuner_arguments = AutotunerArguments(
        log_level=arguments.log.upper(),
        write_log=arguments.write_log,
        dot_dp_path=arguments.dot_dp_path,
        configuration=arguments.config,
        skip_cleanup=arguments.skip_cleanup,
        sanitize=arguments.sanitize,
        suggestions=arguments.suggestions,
        search_space=arguments.search_space,
        include_agent_approved=arguments.include_agent_approved,
        agent_approved_modes=arguments.agent_approved_modes,
        allow_plots=arguments.plot,
        thread_count=arguments.threads,
        hotspot_types=arguments.hotspot_types,
        algorithm=arguments.algorithm,
        compile_only=arguments.compile_only,
        kept_build_trees=arguments.kept_build_trees,
        local_workers=arguments.local_workers,
        executor=arguments.executor,
        max_packages=DEFAULT_MAX_PACKAGES if arguments.max_packages is None else arguments.max_packages,
        jobs_per_package=arguments.jobs_per_package,
        max_parallel=DEFAULT_MAX_PARALLEL if arguments.max_parallel is None else arguments.max_parallel,
        slurm_options=arguments.slurm_options,
        shared_builds=arguments.shared_builds,
        slurm_build_options=arguments.slurm_build_options,
        slurm_header=header.measurement,
        slurm_build_header=header.build,
        slurm_header_stored=arguments.slurm_header is None and arguments.slurm_build_header is None,
        cluster=arguments.cluster or "",
        cluster_cleanup=arguments.cluster_cleanup,
        confirm_transfer=arguments.confirm_transfer,
        noise_threshold=arguments.noise_threshold,
        hs_min_share=arguments.hs_min_share,
        max_measurements=arguments.max_measurements,
        # the refinement of a selection (-s) needs the hotspot detection, which the cluster does not have
        skip_removal_pass=arguments.skip_removal_pass
        or (arguments.executor == "cluster" and arguments.suggestions is not None),
        skip_validation=arguments.skip_validation,
        scaling_threads=arguments.scaling_threads,
        execution_time_regex=arguments.execution_time_regex,
        execution_repetitions=arguments.execution_repetitions,
        time_budget=arguments.time_budget,
        correctness_config=arguments.correctness_config,
        gain_warning_share=arguments.gain_warning_share,
        iteration_cap=arguments.iteration_cap,
        search_time_limit=arguments.search_time_limit,
    )
    if arguments.print_slurm_job:
        _print_slurm_jobs(tuner_arguments)
        sys.exit(0)
    return tuner_arguments


def _slurm_header(arguments: Namespace) -> SlurmHeader:
    """The header for this run; raises OSError or ValueError if it cannot be used."""
    if arguments.executor == "local":
        return SlurmHeader()
    if arguments.slurm_header is not None:
        header = SlurmHeader(read_text(arguments.slurm_header))
    elif arguments.executor == "cluster":
        header = read_header(cluster_directory(arguments.cluster)) or SlurmHeader()
    else:
        header = load_header(os.path.join(arguments.dot_dp_path, "project"))[0]
    if arguments.slurm_build_header is not None:
        header = replace(header, build=read_text(arguments.slurm_build_header))
    problems = header_problems(header)
    if problems:
        raise ValueError(os.linesep.join(["", *problems]))
    return with_setup(header, load_cluster(arguments.cluster).setup) if arguments.executor == "cluster" else header


def _print_slurm_jobs(arguments: AutotunerArguments) -> None:
    from discopop_library.EmpiricalAutotuning.slurm_site import job_file_of

    root = ""
    if arguments.executor == "cluster":
        root = RemoteProject(Connection(load_cluster(arguments.cluster)), arguments.project_path).project
    for title, exclusive in (("Build jobs", False), ("Measurement jobs", True)):
        file = job_file_of(arguments, exclusive, required_options(exclusive, 4, 4), "<directory>", "<program>", root)
        print("# ---- " + title + " (as for a stage with 4 Slurm jobs) ----")
        for note in file.notes + file.warnings:
            print("# NOTE: " + note)
        print(file.text)


def _check_slurm_options(arguments: Namespace) -> Optional[str]:
    """What is wrong with the options for the execution on a cluster, or None."""
    if arguments.executor == "local":
        given = [arguments.max_packages, arguments.jobs_per_package, arguments.max_parallel]
        texts = arguments.slurm_options + arguments.slurm_build_options
        given += [arguments.slurm_header, arguments.slurm_build_header]
        others = texts or not arguments.shared_builds or arguments.print_slurm_job
        if any(value is not None for value in given) or others:
            return "the options for Slurm need --executor slurm or cluster"
        return None
    if arguments.max_packages is not None and arguments.max_packages < 1:
        return "--max-packages must be at least 1"
    if arguments.jobs_per_package is not None and arguments.jobs_per_package < 1:
        return "--jobs-per-package must be at least 1"
    if arguments.max_parallel is not None and arguments.jobs_per_package is None:
        return "--max-parallel needs --jobs-per-package"
    if arguments.max_parallel is not None and arguments.max_parallel < 0:
        return "--max-parallel must not be negative"
    if arguments.time_budget > 0:
        text = " does not work with --executor " + str(arguments.executor) + ", as the time in the queue would count."
        whole = " Submit the whole tuner as one Slurm job instead" if arguments.executor == "slurm" else ""
        return "--time-budget" + text + whole
    if arguments.local_workers > 1:
        return "--local-workers does not work with --executor " + str(arguments.executor)
    try:
        parse_options(shlex.split(arguments.slurm_options) + shlex.split(arguments.slurm_build_options))
    except ValueError as error:
        return "--slurm-options / --slurm-build-options: " + str(error)
    if arguments.print_slurm_job or arguments.executor == "cluster":
        return None
    status = slurm_status()
    return None if status.available else "--executor slurm: " + status.text


def _check_cluster_options(arguments: Namespace) -> Optional[str]:
    if arguments.executor != "cluster":
        if arguments.cluster is not None or arguments.cluster_cleanup is not None or arguments.confirm_transfer:
            return "--cluster, --cluster-cleanup and --confirm-transfer need --executor cluster"
        return None
    if arguments.cluster is None:
        if len(cluster_names()) != 1:
            return "--executor cluster needs --cluster NAME (known: " + (", ".join(cluster_names()) or "none") + ")"
        arguments.cluster = cluster_names()[0]
    if arguments.threads is None:
        return "--executor cluster needs the number of threads (-t), as the nodes differ from this computer"
    if arguments.skip_cleanup:
        return "--skip-cleanup does not work with --executor cluster"
    try:
        load_cluster(arguments.cluster)
    except ClusterError as error:
        return str(error)
    return None


def _slurm_hint(arguments: AutotunerArguments) -> Optional[str]:
    """What the user may want to know about the choice of the executor."""
    independent = arguments.suggestions is None and (arguments.algorithm in (0, 3) or arguments.compile_only)
    if arguments.executor == "slurm" and not independent:
        return (
            "This search tries one candidate after the other, and each waits in the queue of Slurm. It is faster to "
            'submit the whole tuner as one Slurm job: sbatch --nodes=1 --exclusive --wrap "discopop_auto_tuner ..."'
        )
    if arguments.executor == "cluster" and arguments.suggestions is not None:
        return "The selection is measured without its refinement, which needs the hotspot detection on the cluster."
    if arguments.executor == "cluster" and not independent:
        return (
            "This search tries one candidate after the other, and each waits in the queue of Slurm. -A 0 and -A 3 try "
            "several at a time."
        )
    # inside a Slurm job, the choice was made already
    if arguments.executor == "local" and independent and shutil.which("sbatch") and "SLURM_JOB_ID" not in os.environ:
        return "Slurm was found: --executor slurm runs the candidates as jobs of the cluster."
    return None


# the exit status of a process ended by Ctrl+C (128 + SIGINT), as a shell reports it
INTERRUPTED_EXIT_CODE = 130


# the same for the end by SIGTERM
LEFT_EXIT_CODE = 143

# what can be given together with --resume and --discard-unfinished
_OPTIONS_OF_RESUME = ("resume", "discard_unfinished", "dot_dp_path", "log", "write_log")


def _unfinished_search(arguments: Namespace, parser: ArgumentParser) -> AutotunerArguments:
    """--discard-unfinished, or the arguments of the search to resume."""
    others = [
        name
        for name, value in vars(arguments).items()
        if name not in _OPTIONS_OF_RESUME and value != parser.get_default(name)
    ]
    if others:
        print("ERROR: an unfinished search has its own options; not usable here: " + ", ".join(sorted(others)))
        sys.exit(1)
    try:
        if arguments.discard_unfinished:
            discard_unfinished(arguments.dot_dp_path)
            print("The unfinished search was discarded.")
            sys.exit(0)
        with closing(RunFile(arguments.dot_dp_path)) as run_file:
            if not run_file.unfinished:
                raise ResumeError("there is no unfinished search")
            recorded = run_file.resumed_arguments(arguments.dot_dp_path)
        if recorded.slurm_header_stored:
            arguments.executor, arguments.cluster = recorded.executor, recorded.cluster
            header = _slurm_header(arguments)
            recorded = replace(recorded, slurm_header=header.measurement, slurm_build_header=header.build)
    except (ResumeError, ClusterError, SlurmError, OSError, ValueError) as error:
        print("ERROR: " + str(error))
        sys.exit(1)
    return replace(recorded, log_level=arguments.log.upper(), write_log=arguments.write_log, resume=True)


def main() -> None:
    arguments = parse_args()
    setup_logger(arguments)
    arguments.log()
    hint = _slurm_hint(arguments)
    if hint is not None:
        print(hint)
    handle_signals()
    try:
        run(arguments, arguments.resume)
    except SearchLeft:
        print_at_end("The search was left. discopop_auto_tuner --resume goes on with it.")
        sys.exit(LEFT_EXIT_CODE)
    except ResumeError as e:
        sys.stdout.flush()
        print("ERROR: " + str(e), file=sys.stderr)
        sys.exit(1)
    except ReferenceConfigurationFailed as e:
        # the compiler output it refers to is on stdout: make it precede the error in a combined log
        sys.stdout.flush()
        print("ERROR: " + str(e), file=sys.stderr)
        sys.exit(1)
    except (ClusterError, SlurmError) as e:
        sys.stdout.flush()
        print("ERROR: " + str(e), file=sys.stderr)
        if not arguments.compile_only and unfinished_search(arguments.dot_dp_path) is not None:
            print("What was measured is kept: discopop_auto_tuner --resume goes on.", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        # The search loops end on Ctrl+C (or the GUI's Stop) and keep what they measured; an interrupt outside them,
        # e.g. during the baseline measurement, has nothing to keep and is no error worth a traceback.
        print("Autotuning interrupted.", file=sys.stderr)
        sys.exit(INTERRUPTED_EXIT_CODE)


if __name__ == "__main__":
    main()
