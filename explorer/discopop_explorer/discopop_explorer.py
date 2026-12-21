# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import cProfile
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Deprecated
# from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

# if TYPE_CHECKING:
#     from PySide6.QtWidgets import QWidget

import pstats2  # type: ignore
from pluginbase import PluginBase  # type: ignore
from termcolor import colored
from discopop_explorer.functions.PEGraph.output.json import dump_to_pickled_json
from discopop_explorer.functions.PEGraph.output.gephi import dump_to_gephi_file
from discopop_explorer.utilities.statistics.collect_statistics import collect_statistics
from discopop_library.ArgumentClasses.GeneralArguments import GeneralArguments  # type: ignore
from discopop_library.FolderStructure.setup import setup_explorer
from discopop_library.HostpotLoader.HotspotLoaderArguments import HotspotLoaderArguments
from discopop_library.HostpotLoader.HotspotNodeType import HotspotNodeType
from discopop_library.HostpotLoader.HotspotType import HotspotType  # type: ignore

from discopop_library.PathManagement.PathManagement import get_path  # noqa: F401  used by the commented-out code
from discopop_library.Viewer.ViewerArguments import ViewerArguments
from discopop_library.Viewer.suggestions_view import print_suggestions_overview

# from discopop_library.discopop_optimizer.Microbench.ExtrapInterpolatedMicrobench import (
#    ExtrapInterpolatedMicrobench,
# )
from discopop_library.result_classes.DetectionResult import DetectionResult
from discopop_library.Amdahl.regions import suggestion_extents, write_suggestion_extents
from discopop_library.StatusReporting.console import banner, stage, success, warn
from discopop_explorer.classes.PEGraph.PEGraphX import PEGraphX
from discopop_explorer.json_serializer import PatternBaseSerializer
from discopop_explorer.utilities.PEGraphConstruction.parser import parse_inputs
from discopop_explorer.utilities.callpath_states import add_runtime_states, read_callpath_tree, RUNTIME_STATES_FILE
from discopop_explorer.pattern_detection import PatternDetectorX
from discopop_explorer.classes.TaskGraph.loopstate_positions import LOOPSTATE_POSITIONS_FILE
from discopop_explorer.functions.PEGraph.collapsing import assign_hotspot_types, collapse_cold_regions

# used by the commented-out DEBUG call in __run
from discopop_explorer.functions.PEGraph.output.hotspot_plot import show_hotspots  # noqa: F401
from discopop_explorer.classes.patterns.UnsureSuggestions import DEFAULT_MAX_BLOCKERS, UnsureSuggestions
from discopop_explorer.classes.patterns.PatternDecisions import PatternDecisionLog

from discopop_library.HostpotLoader.hostpot_loader import run as load_hotspots


@dataclass
class ExplorerArguments(GeneralArguments):
    """Container Class for the arguments passed to the discopop_explorer"""

    # input files and configuration
    discopop_build_path: str
    project_path: str
    cu_xml_file: str
    dep_file: str
    loop_counter_file: str
    reduction_file: str
    file_mapping_file: str
    plugins: List[str]
    jobs: Optional[int]
    hotspot_types: List[HotspotType]  # which hotspot classifications restrict the analysis
    # output and formatting
    enable_json_file: Optional[str]
    enable_profiling_dump_file: Optional[str]  # None means no dump, otherwise the path
    enable_pet_dump_file: Optional[str]  # None means no dump, otherwise the path
    enable_detection_result_dump_file: Optional[str]  # None means no dump, otherwise the path
    enable_patterns: str
    # experimental features:
    detect_scheduling_clauses: bool
    generate_data_cu_inst: Optional[str]  # none: generate Data_CUInst.txt & exit
    microbench_file: Optional[str]
    load_existing_doall_and_reduction_patterns: bool
    ignore_dependency_states: bool
    collect_statistics: bool
    enable_pet_plot_file: Optional[str]  # None means no dump, otherwise the path
    gui_dump: bool
    # Deprecated
    # enable_task_graph_plot: bool
    # enable_context_graph_plot: bool
    # enable_visualizer: bool
    # visualize_on: Optional["QWidget"]
    # None means no file, otherwise the path. Why candidates were (not) suggested, see PatternDecisions
    enable_pattern_decisions_file: Optional[str] = None
    # add default(none) to the pragmas of the do-all and reduction suggestions
    doall_default_none: bool = True
    # record every dependency preventing a do-all loop in the pattern decisions, not only the first one
    all_blocking_dependencies: bool = False
    # None means no file, otherwise the path. Loops which are parallelizable only if a few dependencies between their
    # iterations are harmless, see design/blocker_resolution.md
    enable_unsure_suggestions_file: Optional[str] = None
    unsure_max_blockers: int = DEFAULT_MAX_BLOCKERS
    # collapse cold regions of the PET before the pattern detection, see functions/PEGraph/collapsing.py
    collapse_cold_regions: bool = False
    collapse_max_steps: Optional[int] = None  # None means no limit
    collapse_until: HotspotType = HotspotType.MAYBE  # collapse up to code of this hotspot type
    collapse_keep_unclassified: bool = False  # keep code without an entry in Hotspots.json

    def __post_init__(self) -> None:
        self.__validate()

    def __validate(self) -> None:
        """Validate the arguments passed to the discopop_explorer, e.g check if given files exist"""
        validation_failure = False

        # check for missing files
        missing_files = []
        for file in [
            self.cu_xml_file,
            self.dep_file,
            self.loop_counter_file,
            self.reduction_file,
            self.file_mapping_file,
        ]:  # TODO more files?
            if not os.path.isfile(file):
                missing_files.append(file)
        if missing_files:
            validation_failure = True
            print("The following files are missing:")
            for file in missing_files:
                print(file)

        # validate discopop build path
        # TODO validate discopop build path

        if validation_failure:
            print("Exiting...")
            sys.exit()


def __run(
    project_path: str,
    cu_xml: str,
    dep_file: str,
    loop_counter_file: str,  # TODO we should be able to read all info from the _dep.txt file (?)
    reduction_file: str,
    plugins: List[str],
    file_mapping: Optional[str] = None,
    discopop_build_path: Optional[str] = None,
    enable_patterns: str = "*",
    enable_detection_of_scheduling_clauses: bool = False,
    hotspot_functions: Optional[Dict[HotspotType, List[Tuple[int, int, HotspotNodeType, str, float]]]] = None,
    load_existing_doall_and_reduction_patterns: bool = False,
    jobs: Optional[int] = None,
    gui_dump: bool = False,
    # Deprecated
    # enable_task_graph_plot: bool = False,
    # enable_context_graph_plot: bool = False,
    # enable_visualizer: bool = False,
    # visualize_on: Optional["QWidget"] = None,
    ignore_dependency_states: bool = False,
    pattern_decisions: Optional[PatternDecisionLog] = None,
    doall_default_none: bool = True,
    all_blocking_dependencies: bool = False,
    unsure_suggestions: Optional[UnsureSuggestions] = None,
    collapsing_hotspots: Optional[Dict[HotspotType, List[Tuple[int, int, HotspotNodeType, str, float]]]] = None,
    collapse_max_steps: Optional[int] = None,
    collapse_until: HotspotType = HotspotType.MAYBE,
    collapse_keep_unclassified: bool = False,
) -> DetectionResult:
    """pattern_decisions, if given, receives which candidates the pattern detection considered and
    why it rejected them. It stays empty when existing patterns are loaded."""
    # Deprecated
    # visualizer = None

    #     visualizer = Visualizer(visualize_on)

    with stage("Constructing PET graph"):
        pet = PEGraphX.from_parsed_input(*parse_inputs(cu_xml, dep_file, reduction_file, file_mapping))  # type: ignore  # noqa: E501
        # Deprecated
        # pet = PEGraphX.from_parsed_input(*parse_inputs(cu_xml, dep_file, reduction_file, file_mapping), visualizer=visualizer)  # type: ignore  # noqa: E501
        pet.callpath_tree = read_callpath_tree(
            os.path.join(os.path.dirname(dep_file), "stateID_to_callpath_mapping.txt")
        )
        add_runtime_states(pet.callpath_tree, os.path.join(os.path.dirname(dep_file), RUNTIME_STATES_FILE))
        pet.validate()

    if collapsing_hotspots is not None:
        if not collapsing_hotspots:
            warn("No hotspot information (hotspot_detection/Hotspots.json): cold regions are not collapsed")
        elif not os.path.exists(os.path.join(os.path.dirname(dep_file), LOOPSTATE_POSITIONS_FILE)):
            # without it, the TaskGraph numbers the loops of a function in source order, which removed loops would
            # shift: dependences would be attributed to the wrong loops
            warn(f"No {LOOPSTATE_POSITIONS_FILE} next to {dep_file}: cold regions are not collapsed")
        else:
            with stage("Assigning hotspot classes to the PET"):
                assign_hotspot_types(pet, collapsing_hotspots)
            # DEBUG
            # show_hotspots(pet)
            # !DEBUG
            with stage("Collapsing cold regions"):
                collapse_cold_regions(pet, collapse_until, collapse_max_steps, collapse_keep_unclassified)

    # pet.show()
    # TODO add visualization

    plugin_base = PluginBase(package="plugins")

    plugin_source = plugin_base.make_plugin_source(searchpath=[Path(__file__).parent / "plugins"])

    for plugin_name in plugins:
        p = plugin_source.load_plugin(plugin_name)
        with stage(f"Running plugin: {plugin_name}"):
            pet = p.run_before(pet)

    pattern_detector = PatternDetectorX(pet, pattern_decisions, unsure_suggestions)

    if load_existing_doall_and_reduction_patterns:
        res: DetectionResult = pattern_detector.load_existing_doall_and_reduction_patterns(
            project_path,
            cu_xml,
            dep_file,
            loop_counter_file,
            reduction_file,
            file_mapping,
            discopop_build_path,
            enable_patterns,
            enable_detection_of_scheduling_clauses,
            hotspot_functions,
        )
    else:
        res = pattern_detector.detect_patterns(
            project_path,
            cu_xml,
            dep_file,
            loop_counter_file,
            reduction_file,
            file_mapping,
            discopop_build_path,
            enable_patterns,
            enable_detection_of_scheduling_clauses,
            hotspot_functions,
            jobs,
            gui_dump,
            # Deprecated
            # enable_task_graph_plot,
            # enable_context_graph_plot,
            # visualizer,
            ignore_dependency_states=ignore_dependency_states,
            doall_default_none=doall_default_none,
            all_blocking_dependencies=all_blocking_dependencies,
        )

    for plugin_name in plugins:
        p = plugin_source.load_plugin(plugin_name)
        # print("executing plugin after: " + plugin_name)
        pet = p.run_after(pet)

    return res


def _load_hotspots(
    arguments: ExplorerArguments, hotspot_types: List[HotspotType]
) -> Dict[HotspotType, List[Tuple[int, int, HotspotNodeType, str, float]]]:
    return load_hotspots(
        HotspotLoaderArguments(
            verbose=True,
            dot_discopop_path=os.getcwd(),
            get_loops=True,
            get_functions=True,
            get_YES=HotspotType.YES in hotspot_types,
            get_MAYBE=HotspotType.MAYBE in hotspot_types,
            get_NO=HotspotType.NO in hotspot_types,
            log_level=arguments.log_level,
            write_log=arguments.write_log,
        )
    )


def run(arguments: ExplorerArguments) -> None:
    """Run the discopop_explorer with the given arguments"""

    setup_explorer(arguments.project_path)

    if arguments.enable_profiling_dump_file is not None:
        profile = cProfile.Profile()
        profile.enable()

    try:
        if arguments.generate_data_cu_inst is not None:
            # start generation of Data_CUInst and stop execution afterwards
            from discopop_explorer.utilities.general.generate_Data_CUInst import wrapper as generate_data_cuinst_wrapper

            generate_data_cuinst_wrapper(
                arguments.cu_xml_file,
                arguments.dep_file,
                arguments.loop_counter_file,
                arguments.reduction_file,
                arguments.generate_data_cu_inst,
            )
            sys.exit(0)

        with stage("Loading hotspots"):
            hotspots = _load_hotspots(arguments, arguments.hotspot_types)
            # the collapsing tells NO from code without an entry: all classes, whatever --hotspot-types selects
            collapsing_hotspots = (
                _load_hotspots(arguments, list(HotspotType)) if arguments.collapse_cold_regions else None
            )

        start = time.time()
        pattern_decisions = PatternDecisionLog() if arguments.enable_pattern_decisions_file is not None else None
        unsure_suggestions = (
            UnsureSuggestions(arguments.unsure_max_blockers)
            if arguments.enable_unsure_suggestions_file is not None
            and not arguments.load_existing_doall_and_reduction_patterns
            else None
        )

        with stage("Detecting patterns"):
            res = __run(
                arguments.project_path,
                arguments.cu_xml_file,
                arguments.dep_file,
                arguments.loop_counter_file,
                arguments.reduction_file,
                arguments.plugins,
                file_mapping=arguments.file_mapping_file,
                discopop_build_path=arguments.discopop_build_path,
                enable_patterns=arguments.enable_patterns,
                enable_detection_of_scheduling_clauses=arguments.detect_scheduling_clauses,
                hotspot_functions=hotspots,
                load_existing_doall_and_reduction_patterns=arguments.load_existing_doall_and_reduction_patterns,
                jobs=arguments.jobs,
                gui_dump=arguments.gui_dump,
                # Deprecated
                # enable_task_graph_plot=arguments.enable_task_graph_plot,
                # enable_context_graph_plot=arguments.enable_context_graph_plot,
                # enable_visualizer=arguments.enable_visualizer,
                # visualize_on=arguments.visualize_on,
                ignore_dependency_states=arguments.ignore_dependency_states,
                pattern_decisions=pattern_decisions,
                doall_default_none=arguments.doall_default_none,
                all_blocking_dependencies=arguments.all_blocking_dependencies,
                unsure_suggestions=unsure_suggestions,
                collapsing_hotspots=collapsing_hotspots,
                collapse_max_steps=arguments.collapse_max_steps,
                collapse_until=arguments.collapse_until,
                collapse_keep_unclassified=arguments.collapse_keep_unclassified,
            )

        end = time.time()

        # collect code and suggestions statistics, if requested
        if arguments.collect_statistics:
            collect_statistics(arguments, res)

        if arguments.enable_pet_dump_file is not None:
            with open(arguments.enable_pet_dump_file, "w+") as f:
                f.write(dump_to_pickled_json(res.pet))
                f.flush()
                f.close()

        # experimental
        # dumps gexf plot of pet
        if arguments.enable_pet_plot_file is not None:
            dump_to_gephi_file(res.pet, arguments.enable_pet_plot_file)

        if arguments.enable_detection_result_dump_file is not None:
            with stage("Writing the detection result dump"):
                with open(arguments.enable_detection_result_dump_file, "w+") as f:
                    f.write(res.dump_to_pickled_json())
                    f.flush()
                    f.close()
            # the source ranges of the suggestions (Amdahl ceilings), so that readers need not decode the dump
            with stage("Writing the suggestion extents"):
                try:
                    write_suggestion_extents(arguments.enable_detection_result_dump_file, suggestion_extents(res))
                except Exception as e:  # noqa: BLE001 -- optional data, must not fail the detection
                    warn("Could not write the suggestion extents: " + str(e))

        if arguments.enable_json_file is None:
            print(str(res))
        else:
            # todo re-enable?
            # print(str(res))
            # since PETGraphX is not JSON Serializable, delete the field prior to executing the serialization
            del res.pet
            with stage("Writing the patterns"):
                with open(arguments.enable_json_file, "w+") as f:
                    json.dump(res, f, indent=2, cls=PatternBaseSerializer)

        # Written after the patterns, so that a decision file older than the patterns reveals
        # patterns it does not describe. Left alone when existing patterns are loaded instead
        # of detected, since nothing was decided then.
        decisions_file = arguments.enable_pattern_decisions_file
        if pattern_decisions is not None and decisions_file is not None:
            if not arguments.load_existing_doall_and_reduction_patterns:
                pattern_decisions.save(decisions_file)

        # read by the patch generator below, so written before it runs
        if unsure_suggestions is not None and arguments.enable_unsure_suggestions_file is not None:
            unsure_suggestions.save(arguments.enable_unsure_suggestions_file)

        # create applicable patch files from the found suggestions
        # The patch generator reports its own stages and progress bars on the console. They are not captured, and
        # no spinner of this process is active meanwhile (both would draw on the same lines of the terminal).
        print("Generating parallelization patches...", flush=True)
        patches_started = time.perf_counter()
        subprocess.run(["discopop_patch_generator"], cwd=arguments.project_path, check=True)
        print(colored(f"✓ Generated parallelization patches ({time.perf_counter() - patches_started:.1f}s)", "green"))

        # print suggestions overview for users
        with stage("Printing suggestions overview"):
            print_suggestions_overview(
                ViewerArguments(
                    log_level="WARNING", write_log=False, path=arguments.project_path, print_suggestions_overview=True
                )
            )

        banner("To browse the created parallelization suggestions")
        print(
            "1. Open the DiscoPoP VSCode extension tab in VSCode\n"
            "2. Open the project configuration\n"
            "  - A new Configuration should have been created automatically,\n"
            "    if the .discopop folder was newly created.\n"
            "  - You can add a configuration manually via the following steps:\n"
            "    - Configurations -> '+' -> ViewOnly\n"
            "    - Select a name for the Configuration\n"
            "    - Provide the following path to the .discopop folder\n"
            f"      {colored(arguments.project_path, 'cyan', attrs=['bold'])}\n"
            "3. Load results (clock-like icon)"
        )

        success(f"Time taken for pattern detection: {end - start:.2f}s")

        #        # demonstration of Microbenchmark possibilities
        #        if arguments.microbench_file is not None:
        #            microbench_file = get_path(
        #                arguments.project_path, arguments.microbench_file
        #            )  # NOTE: the json file is not usually located in the project, this is just for demonstration purposes  # noqa: E501
        #            if not os.path.isfile(microbench_file):
        #                raise FileNotFoundError(f"Microbenchmark file not found: {microbench_file}")
        #            extrapBench = ExtrapInterpolatedMicrobench(microbench_file)
        #            sympyExpr = extrapBench.getFunctionSympy()
        #            print(sympyExpr)
        #            print(sympyExpr.free_symbols)

        # print profiling results
        if arguments.enable_profiling_dump_file is not None:
            profile.disable()
            if os.path.exists(arguments.enable_profiling_dump_file):
                os.remove(arguments.enable_profiling_dump_file)
            with open(arguments.enable_profiling_dump_file, "w+") as f:
                stats = pstats2.Stats(profile, stream=f).sort_stats("tottime").reverse_order()
                stats.print_stats()

    except BaseException as be:
        # required to correctly write profiling data if the program terminates
        # print profiling results
        if arguments.enable_profiling_dump_file is not None:
            profile.disable()
            if os.path.exists(arguments.enable_profiling_dump_file):
                os.remove(arguments.enable_profiling_dump_file)
            with open(arguments.enable_profiling_dump_file, "w+") as f:
                stats = pstats2.Stats(profile, stream=f).sort_stats("tottime").reverse_order()
                stats.print_stats()
        raise be
