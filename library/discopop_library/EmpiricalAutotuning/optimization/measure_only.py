# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from logging import Logger
from typing import Dict, List, Set, Tuple

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.output.progress import DebugStatEntry
from discopop_library.EmpiricalAutotuning.output.intermediate import show_info_stats
from discopop_library.EmpiricalAutotuning.executor import Executor, JobResult, Stage, candidate_job
from discopop_library.EmpiricalAutotuning.output.intermediate import show_debug_stats
from discopop_library.HostpotLoader.utilities import applicable_on_its_own, get_patterns_by_hotspot_type
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType
from discopop_library.HostpotLoader.hostpot_loader import AVERAGE_RUNTIME, FILEID, NAME, STARTLINE
from discopop_library.result_classes.DetectionResult import DetectionResult


def execute_measure_only(
    detection_result: DetectionResult,
    hotspot_information: Dict[HotspotType, List[Tuple[FILEID, STARTLINE, HotspotNodeType, NAME, AVERAGE_RUNTIME]]],
    logger: Logger,
    arguments: AutotunerArguments,
    timeout_after: float,
    debug_stats: List[DebugStatEntry],
    executor: Executor,
) -> None:
    """Measure every suggestion on its own: one stage, as no measurement depends on another one."""
    patterns_by_hotspot_type = get_patterns_by_hotspot_type(detection_result, hotspot_information)
    logger.debug("Patterns by hotspot type")
    logger.debug(str(patterns_by_hotspot_type))

    # initialize with all YES and MAYBE hotspot suggestions
    configuration: List[int] = []
    if "yes" in arguments.hotspot_types:
        configuration += patterns_by_hotspot_type[HotspotType.YES]
    if "maybe" in arguments.hotspot_types:
        configuration += patterns_by_hotspot_type[HotspotType.MAYBE]
    if "no" in arguments.hotspot_types:
        configuration += patterns_by_hotspot_type[HotspotType.NO]
    if arguments.search_space is not None:
        # Ids named in --search-space are measured even when the hotspot loader put them
        # in no bucket: the caller asked for exactly these, and without this step an
        # unclassified one would be dropped silently, leaving it out of every result.
        # (The pattern storage was already restricted to the search space.)
        classified = {sid for ids in patterns_by_hotspot_type.values() for sid in ids}
        configuration += sorted(
            sid
            for sid in detection_result.patterns.get_pattern_ids()
            if sid not in classified and applicable_on_its_own(detection_result.patterns.get_pattern_from_id(sid))
        )

    valid: Set[int] = set()

    def record(result: JobResult) -> None:
        debug_stats.append(result.stat_entry())
        if result.valid:
            valid.update(result.job.suggestions)
            show_debug_stats(debug_stats, logger)

    logger.info("Press CTRL+C to manually stop the search.")
    jobs = [candidate_job(arguments, [suggestion], timeout_after) for suggestion in configuration]
    try:
        executor.run(Stage("Measuring suggestions", jobs), on_result=record)
    except KeyboardInterrupt:
        logger.info("Manually stopped search for valid suggestions.")
        show_info_stats(debug_stats, logger)

    logger.info("Valid: " + str(valid))
