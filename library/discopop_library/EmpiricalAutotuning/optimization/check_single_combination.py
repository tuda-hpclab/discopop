# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from dataclasses import replace
from logging import Logger
import os
import subprocess
from typing import Dict, List, Tuple
from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.output.progress import DebugStatEntry, get_active_reporter
from discopop_library.EmpiricalAutotuning.output.intermediate import show_info_stats
from discopop_library.EmpiricalAutotuning.Classes.CodeConfiguration import CodeConfiguration
from discopop_library.EmpiricalAutotuning.executor import Executor, Job, JobResult, Stage, candidate_job, delete_tree
from discopop_library.EmpiricalAutotuning.output.intermediate import show_debug_stats
from discopop_library.HostpotLoader.utilities import get_patterns_by_hotspot_type
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType
from discopop_library.HostpotLoader.hostpot_loader import AVERAGE_RUNTIME, FILEID, NAME, STARTLINE
from discopop_library.result_classes.DetectionResult import DetectionResult


def check_single_combination(
    detection_result: DetectionResult,
    hotspot_information: Dict[HotspotType, List[Tuple[FILEID, STARTLINE, HotspotNodeType, NAME, AVERAGE_RUNTIME]]],
    logger: Logger,
    time_limit_s: int,
    reference_configuration: CodeConfiguration,
    arguments: AutotunerArguments,
    timeout_after: float,
    debug_stats: List[DebugStatEntry],
    executor: Executor,
    applied_suggestions: list[int],
) -> None:
    # time limited reverse greedy search in hotspot parallelizations
    patterns_by_hotspot_type = get_patterns_by_hotspot_type(detection_result, hotspot_information)
    logger.debug("Patterns by hotspot type")
    logger.debug(str(patterns_by_hotspot_type))

    # initialize with all hotspot suggestions

    # step 1: identify valid suggestions
    logger.info("Checking applied suggestions: " + str(applied_suggestions))
    logger.info("Press CTRL+C to manually stop.")
    try:
        # execute current and check validity
        result = executor.run(
            Stage("Selected suggestions", [candidate_job(arguments, applied_suggestions, timeout_after)])
        )[0]
        debug_stats.append(result.stat_entry())
        if result.valid and arguments.scaling_threads is not None:
            _measure_scaling(result.job, arguments.scaling_threads, executor)

        show_debug_stats(debug_stats, logger)
    except KeyboardInterrupt:
        logger.info("Manually stopped search for valid suggestions.")
        show_info_stats(debug_stats, logger)
        pass

    show_debug_stats(debug_stats, logger)

    # The refinement below measures more than the selection that was asked for: it
    # profiles the selection with hotspot instrumentation and drops the suggestions
    # that slowed their region down. A caller that wants exactly the named selection
    # measured -- and nothing else compiled or run -- skips it.
    if arguments.skip_removal_pass:
        logger.info("Skipping the refinement of the checked suggestions (--skip-removal-pass).")
        return

    # step 2: refinement

    # hotspot measurements of the selection and of the unmodified code; the comparison reads them from the copies
    jobs = [
        replace(candidate_job(arguments, suggestions, None), settings="hd_settings.json", keep_tree=True)
        for suggestions in (applied_suggestions, [])
    ]
    kept: List[JobResult] = []
    try:
        selection, baseline = executor.run(Stage("Hotspot comparison", jobs), on_result=kept.append)
        if selection.lost or baseline.lost:
            logger.warning("Nothing to compare: the refinement of the selection is skipped.")
            return
        slow_suggestions = _compare_hotspots(baseline, selection, arguments, logger)
    finally:
        for result in kept:
            delete_tree(result)
    logger.info("Slow suggestions: " + str(slow_suggestions))

    # measure the selection without them
    refined = [id for id in applied_suggestions if id not in slow_suggestions]
    result = executor.run(Stage("Refined selection", [candidate_job(arguments, refined, timeout_after)]))[0]
    debug_stats.append(result.stat_entry())

    logger.info("DEBUG STATS AFTER REFINEMENT")
    show_debug_stats(debug_stats, logger)


def _measure_scaling(job: Job, threads: str, executor: Executor) -> None:
    """Not part of ``debug_stats``: the search ranks its candidates for one number of threads."""

    def report(result: JobResult) -> None:
        reporter = get_active_reporter()
        if reporter is not None and result.job.threads is not None and not result.lost:
            reporter.scaling(result.job.threads, result.execution)

    jobs = [replace(job, threads=int(count)) for count in threads.split(",")]
    executor.run(Stage("Scaling", jobs), on_result=report)


def _compare_hotspots(
    baseline: JobResult, selection: JobResult, arguments: AutotunerArguments, logger: Logger
) -> List[int]:
    """The suggestions whose region became slower than in the unmodified code."""
    cmd = (
        "hotspot_comparator -b "
        + os.path.join(baseline.root_path, ".discopop")
        + " -u "
        + os.path.join(selection.root_path, ".discopop")
    )
    if arguments.allow_plots:
        cmd += " --plot"

    logger.debug("CMD: " + cmd)

    raw_slow_suggestions = subprocess.run(cmd, executable="/bin/bash", shell=True, capture_output=True)
    logger.getChild("hotspotComparatorReturnCode").info(str(raw_slow_suggestions.returncode))
    logger.getChild("hotspotComparatorOutput").info(str(raw_slow_suggestions.stdout.decode("utf-8")))
    logger.getChild("hotspotComparatorError").info(str(raw_slow_suggestions.stderr.decode("utf-8")))
    raw_slow_suggestions_str = raw_slow_suggestions.stdout.decode("utf-8")
    raw_slow_suggestions_str = (
        raw_slow_suggestions_str.replace(" ", "").replace("[", "").replace("]", "").replace("\n", "")
    )
    return [int(id_str) for id_str in raw_slow_suggestions_str.split(",") if len(id_str) > 0]
