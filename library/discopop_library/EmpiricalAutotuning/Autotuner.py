# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import logging
from logging import Logger
import os
import random
import time
from contextlib import closing
from dataclasses import replace
from typing import Callable, List, Optional, Tuple, cast

from discopop_library.EmpiricalAutotuning import search_clock
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import CodeConfiguration
from discopop_library.EmpiricalAutotuning.Classes.ExecutionResult import ExecutionResult
from discopop_library.BlockerResolution.modes import parse_modes
from discopop_library.EmpiricalAutotuning.agent_approved import add_published_approvals
from discopop_library.EmpiricalAutotuning.Statistics.StatisticsGraph import NodeShape, StatisticsGraph
from discopop_library.EmpiricalAutotuning.Types import SUGGESTION_ID
from discopop_library.EmpiricalAutotuning.optimization.check_single_combination import check_single_combination
from discopop_library.EmpiricalAutotuning.optimization.coordinate_descent_combination import (
    execute_coordinate_descent_combination,
)
from discopop_library.EmpiricalAutotuning.optimization.ceiling_guided_combination import (
    CeilingOutcome,
    execute_ceiling_guided_combination,
)
from discopop_library.EmpiricalAutotuning.optimization.evolutionary_combination import execute_evolutionary_combination
from discopop_library.EmpiricalAutotuning.optimization.greedy_combination import execute_greedy_combination
from discopop_library.EmpiricalAutotuning.optimization.hotspot_guided_combination import (
    execute_hotspot_guided_combination,
)
from discopop_library.EmpiricalAutotuning.optimization.linear_hotspot_combination import (
    execute_linear_hotspot_combination,
)

from discopop_library.EmpiricalAutotuning.optimization.measure_only import execute_measure_only

from discopop_library.EmpiricalAutotuning.optimization.parallel_region_combination_with_refinement import (  # noqa: F401  used by the commented-out code
    execute_parallel_region_combination_with_refinement,
)
from discopop_library.EmpiricalAutotuning.executor import (
    Executor,
    JobResult,
    LocalExecutor,
    Stage,
    candidate_job,
    configuration_of,
)
from discopop_library.EmpiricalAutotuning.leaving import SearchLeft, is_leaving, recorded_stop
from discopop_library.EmpiricalAutotuning.output.intermediate import show_info_stats
from discopop_library.EmpiricalAutotuning.output.progress import (
    DebugStatEntry,
    ProgressList,
    ProgressReporter,
    StoppedSlowEntry,
    count_outcomes,
    set_active_reporter,
)
from discopop_library.EmpiricalAutotuning.run_file import ResumeError, RunFile
from discopop_library.PatchApplicator.PatchApplicationResult import clear_application_result
from discopop_library.EmpiricalAutotuning.utils import exclude_outside_project_patterns, restrict_patterns_to_ids
from discopop_library.FolderStructure.setup import setup_auto_tuner
from discopop_library.HostpotLoader.HotspotLoaderArguments import HotspotLoaderArguments
from discopop_library.HostpotLoader.HotspotType import HotspotType
from discopop_library.HostpotLoader.hostpot_loader import run as load_hotspots
from discopop_library.HostpotLoader.detailed_hotspot_loader import load_detailed_hotspots
from discopop_library.Amdahl.regions import build_regions
from discopop_library.result_classes.DetectionResult import DetectionResult
from discopop_library.result_classes.loading import load_detection_result

logger = logging.getLogger("Autotuner")

configuration_counter = 1

# the keys -A 7 adds to a configuration's entry in results.json (absent for every other algorithm)
CEILING_RESULT_KEYS = ("search_complete", "stop_reason", "time_budget_s", "tuning_time_s")


def get_unique_configuration_id() -> int:
    global configuration_counter
    buffer = configuration_counter
    configuration_counter += 1
    return buffer


def report_compile_only_results(
    auto_tuner_dir: str,
    debug_stats: List[DebugStatEntry],
    optimization_time_s: float,
    progress_reporter: ProgressReporter,
    logger: Logger,
) -> None:
    """Summarize a --compile-only run and write compile_results.json.

    The reference configuration is reported alongside the candidates: when it is the
    one that does not build, no candidate's failure says anything about its patches,
    and a consumer (discopop_patch_repair above all) has to stop rather than ask an
    agent to repair patches for a project that never compiled.
    """
    built: List[List[SUGGESTION_ID]] = []
    failed: List[List[SUGGESTION_ID]] = []
    not_applied: List[List[SUGGESTION_ID]] = []
    reference_built = True
    for entry in debug_stats:
        suggestions, _, return_code, _, _, _, failed_suggestions = entry
        if failed_suggestions:
            not_applied.append(suggestions)
        elif return_code == 0:
            built.append(suggestions)
        else:
            failed.append(suggestions)
            if not suggestions:
                reference_built = False

    print("##############################")
    print("Compile-only run. No configuration was executed.")
    if not reference_built:
        print("The reference configuration itself does not build -- fix the project first.")
    print("Built: " + str(len(built)))
    print("Failed to build: " + str(len(failed)))
    if not_applied:
        print("Patches not applicable: " + str(len(not_applied)))
    for suggestions in failed:
        print("  does not build: " + (str(suggestions) if suggestions else "<reference configuration>"))
    print("Time: " + str(round(optimization_time_s, 1)) + "s")
    print("##############################")

    if not reference_built:
        logger.error("The reference configuration does not build; candidate build failures are inconclusive.")

    with open(os.path.join(auto_tuner_dir, "compile_results.json"), "w+") as f:
        json.dump(
            {
                "reference_built": reference_built,
                "built": [[int(s) for s in entry] for entry in built],
                "failed": [[int(s) for s in entry] for entry in failed],
                "not_applied": [[int(s) for s in entry] for entry in not_applied],
            },
            f,
            sort_keys=True,
            indent=4,
        )

    progress_reporter.compile_summary(built, failed, not_applied, optimization_time_s)


def write_measurements(auto_tuner_dir: str, debug_stats: List[DebugStatEntry]) -> None:
    """Persist the full measurement trace so the GUI can redraw a run without repeating it."""
    with open(os.path.join(auto_tuner_dir, "measurements.json"), "w+") as f:
        json.dump(
            [
                {
                    "suggestions": [int(s) for s in entry[0]],
                    "runtime": entry[1],
                    "return_code": entry[2],
                    "result_valid": entry[3],
                    "thread_sanitizer": entry[4],
                    # a run stopped for being slower than the accepted set: ``runtime`` is only a lower bound
                    **({"stopped_slow": True} if isinstance(entry, StoppedSlowEntry) else {}),
                }
                for entry in debug_stats
            ],
            f,
            indent=4,
        )


class ReferenceConfigurationFailed(Exception):
    """The reference configuration (no suggestions applied) did not build or run successfully.

    Every candidate is measured against it, so without it the search has no baseline: its runtime would be a
    placeholder, every timeout derived from it would be meaningless, and a failure of the project itself would be
    reported as the failure of every candidate.
    """


def reference_failure_reason(result: ExecutionResult) -> Optional[str]:
    """Why the reference configuration is unusable as the baseline of a search, or None if it is usable."""
    if result.compilation_failed:
        return "it does not build (see the compiler output above)"
    if result.return_code != 0:
        return "its execute.sh failed with return code " + str(result.return_code)
    if not result.result_valid:
        return "its result is invalid (validate.sh failed)"
    return None


def run(arguments: AutotunerArguments, resume: bool = False) -> None:
    """Start a search or, with ``resume``, go on with the unfinished one, whose arguments ``arguments`` have to be."""
    search_clock.start()
    # before the arguments are recorded: with the seed in them, they repeat the search
    if arguments.seed is None:
        arguments.seed = random.SystemRandom().randrange(2**32)
    if arguments.compile_only:
        # short, and discopop_patch_repair checks its patches this way: no reason to touch an unfinished search
        if arguments.executor == "cluster":
            # a search on a cluster starts with an empty directory there
            with closing(RunFile(arguments.dot_dp_path)) as run_file:
                _refuse_unfinished(run_file)
        with closing(create_executor(arguments)) as executor:
            _run(arguments, executor)
        return
    with closing(RunFile(arguments.dot_dp_path)) as run_file:
        if resume:
            if not run_file.unfinished:
                raise ResumeError("there is no unfinished search")
            run_file.check_inputs(arguments)
            run_file.drop_lost_copies()
            print("Resuming the search: " + str(run_file.result_count) + " results are recorded.")
        else:
            _refuse_unfinished(run_file)
            if run_file.unfinished:
                _discard(run_file, arguments.dot_dp_path)
            run_file.start(arguments)
            if arguments.executor != "local":
                run_file.use_exchange(time.strftime("%Y-%m-%d_%H-%M-%S_") + str(os.getpid()))
        _run_recorded(arguments, run_file, resume)


def _refuse_unfinished(run_file: RunFile) -> None:
    if run_file.worth_resuming:
        raise ResumeError(
            "this project has an unfinished search with "
            + str(run_file.result_count)
            + " results. Use --resume to go on with it or --discard-unfinished to give it up"
        )


def _run_recorded(arguments: AutotunerArguments, run_file: RunFile, resumed: bool) -> None:
    global configuration_counter
    configuration_counter = max([configuration_counter - 1, *run_file.copy_ids]) + 1

    def get_copy_id() -> int:
        copy_id = get_unique_configuration_id()
        run_file.copy(copy_id)
        return copy_id

    try:
        executor = create_executor(arguments, get_copy_id, run_file.exchange, resumed)
    except KeyboardInterrupt:
        if is_leaving():
            raise SearchLeft
        raise
    executor.run_file = run_file
    closed = False
    try:
        executor.remove_leftovers()
        with recorded_stop():
            _run(arguments, executor)
        # if this is interrupted, a resumed search only replays and cleans up
        executor.close()
        closed = True
        run_file.end("finished")
    except ReferenceConfigurationFailed:
        run_file.end("failed")
        raise
    except KeyboardInterrupt:
        if is_leaving():
            raise SearchLeft
        run_file.end("stopped")
        raise
    except BrokenPipeError:
        # the GUI was closed. If the user ended the search with it, there is nothing to resume.
        if run_file.interrupted and not is_leaving():
            run_file.end("stopped")
        raise
    finally:
        if run_file.unfinished:
            executor.leave()
        elif not closed:
            executor.close()


def discard_unfinished(dot_dp_path: str) -> None:
    with closing(RunFile(dot_dp_path)) as run_file:
        if not run_file.unfinished:
            raise ResumeError("there is no unfinished search")
        _discard(run_file, dot_dp_path)


def _discard(run_file: RunFile, dot_dp_path: str) -> None:
    arguments = run_file.resumed_arguments(dot_dp_path)
    if arguments.executor == "cluster":
        if run_file.submitted:
            from discopop_library.Cluster.connection import Connection
            from discopop_library.Cluster.project import RemoteProject
            from discopop_library.Cluster.settings import load_cluster
            from discopop_library.EmpiricalAutotuning.cluster_site import change_project

            connection = Connection(load_cluster(arguments.cluster))
            connection.login()
            change_project(RemoteProject(connection, arguments.project_path), connection, lambda: None, discard=True)
    else:
        executor = create_executor(arguments, run=run_file.exchange)
        executor.run_file = run_file
        executor.discard()
    run_file.end("discarded")


def create_executor(
    arguments: AutotunerArguments,
    get_unique_configuration_id: Callable[[], int] = get_unique_configuration_id,
    run: str = "",
    resumed: bool = False,
) -> Executor:
    """``run`` names the directory for the exchange with Slurm jobs; ``resumed``: it is there already."""
    if arguments.executor == "slurm":
        from discopop_library.EmpiricalAutotuning.slurm_executor import SlurmExecutor

        return SlurmExecutor(arguments, get_unique_configuration_id, run=run)
    elif arguments.executor == "cluster":
        from discopop_library.Cluster.settings import load_cluster
        from discopop_library.EmpiricalAutotuning.cluster_site import ClusterSite
        from discopop_library.EmpiricalAutotuning.slurm_executor import SlurmExecutor

        cluster = load_cluster(arguments.cluster)
        cluster = replace(cluster, cleanup=arguments.cluster_cleanup or cluster.cleanup)
        return SlurmExecutor(arguments, get_unique_configuration_id, ClusterSite(arguments, cluster, run, resumed))
    return LocalExecutor(arguments, get_unique_configuration_id)


def _run(arguments: AutotunerArguments, executor: Executor) -> None:
    # the time budget of -A 7 counts from here: the reference run is part of it
    run_start_time = search_clock.now()
    logger.info("Starting discopop autotuner.")
    # ``ProgressList`` emits a structured "measurement" progress event on every
    # append, so all step-based algorithms report progress without any change.
    debug_stats: List[DebugStatEntry] = ProgressList()
    statistics_graph = StatisticsGraph()

    # not the current directory: if that is the project, the files would count as sources
    setup_auto_tuner(arguments.dot_dp_path)
    auto_tuner_dir = os.path.join(arguments.dot_dp_path, "auto_tuner")
    # a result left over from an earlier apply must not be attributed to this run's
    # reference measurement, which applies no suggestions at all
    clear_application_result(os.path.join(arguments.dot_dp_path, "patch_applicator"))

    # structured progress channel (stdout @@AT_PROGRESS lines + progress.jsonl)
    progress_reporter = ProgressReporter(arguments.configuration, os.path.join(auto_tuner_dir, "progress.jsonl"))
    set_active_reporter(progress_reporter)

    # get untuned reference result
    # compiled and run like a candidate (kept build tree or a copy), never in the project: a build there would rewrite
    # its outputs, which count in the fingerprints of the project's builds in a project without git (every file outside
    # .discopop does), and the GUI would report the hd and dp builds as stale after every search
    reference = executor.run(Stage("Reference", [candidate_job(arguments, [], None)]))[0]
    reference_configuration = configuration_of(arguments, reference)
    reference_result = cast(ExecutionResult, reference_configuration.execution_result)
    # In compile-only mode a reference that does not build is reported with the candidates' build results
    # (report_compile_only_results); a search, however, measures nothing meaningful without it.
    failure_reason = None if arguments.compile_only else reference_failure_reason(reference_result)
    if reference.lost:
        failure_reason = "its Slurm job ended without a result (see the logs named above)"
    if failure_reason is not None:
        progress_reporter.close()
        set_active_reporter(None)
        raise ReferenceConfigurationFailed(
            "The reference configuration (the project with "
            + reference_configuration.settings_name
            + ", no suggestions applied) cannot be used as the baseline: "
            + failure_reason
            + ". No candidate was measured; fix the configuration "
            + arguments.configuration
            + " first."
        )
    progress_reporter.baseline(
        reference_result.runtime,
        reference_result.return_code == 0 and reference_result.result_valid and reference_result.thread_sanitizer,
        arguments.thread_count,
    )
    statistics_graph.set_root(
        reference_configuration.get_statistics_graph_label(),
        color=reference_configuration.get_statistics_graph_color(),
        shape=NodeShape.BOX,
    )
    # Derived from the wall clock duration, never from the runtime the candidates
    # are ranked by: those differ as soon as a configuration reads its execution
    # time from the program's own output, and a timeout scaled to the *reported*
    # time would kill every candidate before the part the program does not time
    # (setup, teardown, file I/O) is even done.
    timeout_after = max(3.0, cast(ExecutionResult, reference_configuration.execution_result).wall_clock_runtime * 2)
    debug_stats.append(reference.stat_entry())

    # load hotspots
    hsl_arguments = HotspotLoaderArguments(
        "WARNING", arguments.write_log, False, arguments.dot_dp_path, True, False, True, True, True
    )
    hotspot_information = load_hotspots(hsl_arguments)
    logger.debug("loaded hotspots")
    # load suggestions
    # without the callpath tree of the PET, which the search does not need and which can be most of the dump; the
    # result must not be used for the task detection (its tree fails on any use, see result_classes/loading.py)
    detection_result: DetectionResult = load_detection_result(
        os.path.join(arguments.dot_dp_path, "explorer", "detection_result_dump.json")
    )
    logger.debug("loaded suggestions")
    if arguments.include_agent_approved:
        add_published_approvals(
            detection_result,
            arguments.dot_dp_path,
            logger,
            parse_modes(arguments.agent_approved_modes) if arguments.agent_approved_modes else None,
        )
    # suggestions that patch files outside the project cannot be tried in isolated copies: skipped, and logged
    skipped_outside_project = exclude_outside_project_patterns(detection_result, arguments.dot_dp_path, logger)
    # Amdahl bounds for the progress events; never allowed to disturb the search
    try:
        progress_reporter.set_regions(
            build_regions(
                detection_result,
                load_detailed_hotspots(arguments.dot_dp_path),
                iteration_cap=arguments.iteration_cap,
            )
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Amdahl bounds unavailable: " + str(e))

    # get metadata: highest average runtime in hotspot information. Used to filter relevant loops (1% runtime
    # contribution)
    max_avg_runtime = 0.0
    for hotspot_type in [HotspotType.YES, HotspotType.MAYBE, HotspotType.NO]:
        if hotspot_information:
            if hotspot_type not in hotspot_information:
                continue
            for info in hotspot_information[hotspot_type]:
                if info[4] > max_avg_runtime:
                    max_avg_runtime = info[4]

    # identify the best suggestion
    best_suggestion_configuration: Tuple[List[SUGGESTION_ID], CodeConfiguration] = ([], reference_configuration)

    time_limit_s = cast(int, arguments.search_time_limit)  # seconds, 0: none

    ceiling_outcome: Optional[CeilingOutcome] = None
    optimization_start_time = search_clock.elapsed()
    if arguments.suggestions is None:
        if arguments.search_space is not None:
            allowed_ids = {int(s) for s in arguments.search_space.split(",") if s.strip()}
            kept = restrict_patterns_to_ids(detection_result, allowed_ids)
            logger.info("Restricted optimization search space to suggestion ids: " + str(kept))
        if arguments.algorithm == 1:
            execute_linear_hotspot_combination(
                detection_result,
                hotspot_information,
                logger,
                time_limit_s,
                reference_configuration,
                arguments,
                timeout_after,
                debug_stats,
                executor,
            )
        #        elif parallel_region_combination_with_refinement:
        #            execute_parallel_region_combination_with_refinement(
        #                detection_result,
        #                hotspot_information,
        #                logger,
        #                time_limit_s,
        #                reference_configuration,
        #                arguments,
        #                timeout_after,
        #                debug_stats,
        #                get_unique_configuration_id,
        #            )
        elif arguments.algorithm == 3:
            execute_evolutionary_combination(
                detection_result,
                hotspot_information,
                logger,
                time_limit_s,
                reference_configuration,
                arguments,
                timeout_after,
                debug_stats,
                executor,
            )
        elif arguments.algorithm == 4:
            execute_greedy_combination(
                detection_result,
                hotspot_information,
                logger,
                time_limit_s,
                reference_configuration,
                arguments,
                timeout_after,
                debug_stats,
                executor,
            )
        elif arguments.algorithm == 5:
            execute_coordinate_descent_combination(
                detection_result,
                hotspot_information,
                logger,
                time_limit_s,
                reference_configuration,
                arguments,
                timeout_after,
                debug_stats,
                executor,
            )
        elif arguments.algorithm == 6:
            execute_hotspot_guided_combination(
                detection_result,
                hotspot_information,
                logger,
                time_limit_s,
                reference_configuration,
                arguments,
                timeout_after,
                debug_stats,
                executor,
            )
        elif arguments.algorithm == 7:
            ceiling_outcome = execute_ceiling_guided_combination(
                detection_result,
                hotspot_information,
                logger,
                time_limit_s,
                reference_configuration,
                arguments,
                timeout_after,
                debug_stats,
                executor,
                start_time=run_start_time,
            )
        else:
            execute_measure_only(
                detection_result,
                hotspot_information,
                logger,
                arguments,
                timeout_after,
                debug_stats,
                executor,
            )
    else:
        check_single_combination(
            detection_result,
            hotspot_information,
            logger,
            time_limit_s,
            reference_configuration,
            arguments,
            timeout_after,
            debug_stats,
            executor,
            [int(s) for s in arguments.suggestions.split(",") if s not in skipped_outside_project],
        )

    optimization_time_s = search_clock.elapsed() - optimization_start_time

    if arguments.compile_only:
        # Nothing was measured, so there is no best configuration to pick, no speedup to
        # report and nothing to write to results.json -- which is what "apply the
        # tuner's result" reads, and which must never name a configuration that was
        # only ever compiled. The build outcomes are the entire result of this mode.
        report_compile_only_results(auto_tuner_dir, debug_stats, optimization_time_s, progress_reporter, logger)
        write_measurements(auto_tuner_dir, debug_stats)
        progress_reporter.close()
        set_active_reporter(None)
        return

    # select best option and create code folder
    if ceiling_outcome is not None:
        # -A 7: the search timed its accepted set itself (within the budget); that measurement is the result, there
        # is no re-run
        best_suggestion_configuration = (ceiling_outcome.accepted, ceiling_outcome.configuration)
    else:
        # the linear combination does not ask for a speedup: its result is the largest valid combination
        ranked = (
            sorted(debug_stats, key=lambda x: len(x[0]), reverse=True)
            if arguments.algorithm == 1
            else sorted(debug_stats, key=lambda x: x[1])
        )
        for stat_entry in ranked:
            if len(stat_entry[0]) != 0 and stat_entry[2] == 0 and stat_entry[3] and stat_entry[4]:
                job = candidate_job(arguments, stat_entry[0], timeout_after)
                in_kept_tree = reference_configuration.kept_key is not None
                # what the search measured: the result if it is not measured again
                measured = JobResult(job, ExecutionResult(stat_entry[1], 0, True, True), stat_entry[5], in_kept_tree)
                try:
                    best = executor.run(Stage("Best combination", [job]))[0]
                except KeyboardInterrupt:
                    print("Interrupted: the result is the measurement of the search.")
                    best = measured
                if best.lost:
                    best = measured
                if best.execution.application_failed:
                    # re-applying the winning combination failed, so the code measured would have been the unmodified
                    # one; reporting it as the result would claim a parallelization that is not in the code
                    logger.error(
                        "Could not re-apply the best combination "
                        + str(stat_entry[0])
                        + ". Not applied: "
                        + str(best.execution.failed_suggestions)
                    )
                    continue
                best_suggestion_configuration = (stat_entry[0], configuration_of(arguments, best))
                break

    show_info_stats(debug_stats, logger)

    # export measurements for pdf creation
    if False:  # export all measurements
        with open("measurements.csv", "w+") as f:
            f.write("ID; time; return_code; thread_sanitizer\n")
            for stats in sorted(debug_stats, key=lambda x: x[1], reverse=True):
                f.write(str(stats[0]) + "; " + str(round(stats[1], 3)) + "; " + str(stats[2]) + ";" + "\n")
    else:  # export only sequential and best measurement
        with open("measurements.csv", "w+") as f:
            f.write("ID; time; return_code; thread_sanitizer\n")
            # write sequential measurement
            for stats in sorted(debug_stats, key=lambda x: x[1], reverse=True):
                if str(stats[0]) == "[]":
                    f.write(str(stats[0]) + "; " + str(round(stats[1], 3)) + "; " + str(stats[2]) + ";" + "\n")
            # write best measurement
            if ceiling_outcome is not None:
                # -A 7: the result is the accepted set with the search's own measurement of it
                chosen = cast(ExecutionResult, ceiling_outcome.configuration.execution_result)
                f.write(
                    str(list(ceiling_outcome.accepted))
                    + "; "
                    + str(round(chosen.runtime, 3))
                    + "; "
                    + str(chosen.return_code)
                    + ";"
                    + "\n"
                )
            for stats in [] if ceiling_outcome is not None else sorted(debug_stats, key=lambda x: x[1], reverse=False):
                if str(stats[2]) != "0":
                    continue
                if not stats[3]:  # skip invalid results
                    continue
                f.write(str(stats[0]) + "; " + str(round(stats[1], 3)) + "; " + str(stats[2]) + ";" + "\n")
                break

    # calculate result statistics
    best_runtime = cast(ExecutionResult, best_suggestion_configuration[1].execution_result).runtime
    if best_runtime > 0:
        speedup = cast(ExecutionResult, reference_configuration.execution_result).runtime / best_runtime
    else:
        # no measurement exists (e.g. every candidate's patches failed to apply)
        speedup = 1.0
    parallel_efficiency = speedup * (1 / arguments.thread_count)
    amdahl = progress_reporter.amdahl_bounds(best_suggestion_configuration[0])

    # show result and statistics
    if best_suggestion_configuration[1] is None:
        print("No valid configuration found!")
    else:
        print("##############################")
        if best_suggestion_configuration[1].kept_key is None:
            # a copy is deleted after its run unless --skip-cleanup is given
            if os.path.isdir(best_suggestion_configuration[1].root_path):
                print("Best configuration located at: " + best_suggestion_configuration[1].root_path)
        else:
            # the kept build tree held every candidate in turn; it does not keep the best one
            print("Best configuration measured in the build tree: " + best_suggestion_configuration[1].root_path)
        print("Applied suggestions: " + str(best_suggestion_configuration[0]))
        print("Speedup: ", round(speedup, 3))
        print("Parallel efficiency: ", round(parallel_efficiency, 3))
        if amdahl["amdahl_ceiling"] is not None:
            print(
                "Amdahl ceiling: ",
                amdahl["amdahl_ceiling"],
                "(" + str(arguments.thread_count) + " threads),",
                amdahl["amdahl_limit"] if amdahl["amdahl_limit"] is not None else "unbounded",
                "(unlimited threads); parallel fraction",
                amdahl["parallel_fraction"],
            )
        print("Optimization time: ", str(round(optimization_time_s, 1)) + "s")
        print("##############################")

        # export results to result.json
        results_json_path = os.path.join(auto_tuner_dir, "results.json")
        if os.path.exists(results_json_path):
            with open(results_json_path, "r") as f:
                results_dict = json.load(f)
        else:
            results_dict = dict()

        if arguments.configuration not in results_dict:
            results_dict[arguments.configuration] = dict()
        results_dict[arguments.configuration]["applied_suggestions"] = [
            str(s) for s in best_suggestion_configuration[0]
        ]
        # where the times are from: a cluster, or (missing) this computer
        results_dict[arguments.configuration].pop("machine", None)
        if arguments.executor == "cluster":
            results_dict[arguments.configuration]["machine"] = arguments.cluster
        results_dict[arguments.configuration]["speedup"] = round(speedup, 3)
        results_dict[arguments.configuration]["efficiency"] = round(parallel_efficiency, 3)
        results_dict[arguments.configuration]["time"] = cast(
            ExecutionResult, best_suggestion_configuration[1].execution_result
        ).runtime
        results_dict[arguments.configuration]["not_applied_count"] = count_outcomes(debug_stats)[3]
        # estimates from the hotspot runtimes; null where unknown
        results_dict[arguments.configuration].update(amdahl)
        # the regions that count after nesting: the ceiling at any other thread count follows from them
        amdahl_regions = progress_reporter.amdahl_regions(best_suggestion_configuration[0])
        if amdahl_regions is None:
            results_dict[arguments.configuration].pop("amdahl_regions", None)
        else:
            results_dict[arguments.configuration]["amdahl_regions"] = amdahl_regions
        for key in CEILING_RESULT_KEYS:
            results_dict[arguments.configuration].pop(key, None)  # none of an earlier run
        if ceiling_outcome is not None:
            # -A 7: whether the search looked at everything it could have, or this is the best result so far
            results_dict[arguments.configuration].update(
                {
                    "search_complete": ceiling_outcome.complete,
                    "stop_reason": ceiling_outcome.stop_reason,
                    "time_budget_s": ceiling_outcome.budget_s,
                    "tuning_time_s": round(search_clock.elapsed() - run_start_time, 2),
                }
            )

        with open(results_json_path, "w+") as f:
            json.dump(results_dict, f, sort_keys=True, indent=4)

    # output statistics graph
    statistics_graph.output()

    # emit the final result and persist the full measurement trace so the GUI can
    # (re-)draw the search without re-running the autotuner.
    valid_count, invalid_count, failed_count, not_applied_count = count_outcomes(debug_stats)
    if not_applied_count:
        logger.error(
            str(not_applied_count)
            + " of "
            + str(len(debug_stats))
            + " configurations could not be patched and were therefore not measured."
        )
    progress_reporter.result(
        best_suggestion_configuration[0],
        speedup,
        parallel_efficiency,
        cast(ExecutionResult, best_suggestion_configuration[1].execution_result).runtime,
        valid_count,
        invalid_count,
        failed_count,
        optimization_time_s,
        not_applied_count=not_applied_count,
    )
    write_measurements(auto_tuner_dir, debug_stats)
    progress_reporter.close()
    set_active_reporter(None)
