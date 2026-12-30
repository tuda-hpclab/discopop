# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
import sys
import cProfile
import os.path
import pstats
import warnings
from pathlib import Path

import jsonpickle  # type: ignore

from discopop_library.FolderStructure.setup import setup_optimizer
from discopop_library.HostpotLoader.HotspotLoaderArguments import HotspotLoaderArguments
from discopop_library.JSONHandler.JSONHandler import read_patterns_from_json_to_json
from discopop_library.PathManagement.PathManagement import load_file_mapping
from discopop_library.discopop_optimizer.DataTransfers.NewDataTransfers import new_calculate_data_transfers
from discopop_library.discopop_optimizer.DataTransfers.calculate_configuration_data_movement import (
    calculate_data_movement,
)
from discopop_library.discopop_optimizer.DataTransfers.prepare_forced_data_movement import prepare_forced_data_movement
from discopop_library.discopop_optimizer.OptimizerArguments import OptimizerArguments
from discopop_library.discopop_optimizer.UpdateOptimization.main import optimize_updates
from discopop_library.discopop_optimizer.Variables.ExperimentUtils import (
    create_optimization_graph,
    export_detection_result_to_json,
    export_patterns_to_json,
    export_to_json,
    initialize_free_symbol_ranges_and_distributions,
)
from discopop_library.discopop_optimizer.classes.system.calibration import prepare_system_configuration
from discopop_library.discopop_optimizer.interactive.interactive_optimizer import run_interactive_optimizer
from discopop_library.discopop_optimizer.optimization.evaluate_all_decision_combinations import (
    evaluate_all_decision_combinations,
)
from discopop_library.discopop_optimizer.optimization.evolutionary_algorithm import perform_evolutionary_search
from discopop_library.discopop_optimizer.optimization.greedy import get_optimizer_output_pattern, greedy_search
from discopop_library.discopop_optimizer.optimization.cost_tree import COST_TREE_FILE, write_cost_tree
from discopop_library.discopop_optimizer.optimization.measured_selection import (
    SELECTION_FILE,
    load_measurements,
    select_by_measurements,
)
from discopop_library.discopop_optimizer.suggestions.optimizers.main import optimize_suggestions
from discopop_library.discopop_optimizer.utilities.insert_device_switch_nodes import (  # noqa: F401  used by the commented-out code
    insert_device_switch_nodes,
)
from discopop_library.discopop_optimizer.utilities.simple_utilities import data_at
from discopop_library.discopop_optimizer.optimization.symbolic_evaluation import SymbolicEvaluator
from discopop_library.discopop_optimizer.utilities.visualization.cost_model_plots import CostModelPlotter
from discopop_library.global_data.version.utils import get_version
from discopop_library.result_classes.DetectionResult import DetectionResult
from discopop_library.discopop_optimizer.classes.system.System import System
from discopop_library.discopop_optimizer.Microbench.model_loader import BENCH_TYPES, load_parallel_loop_model
from discopop_library.discopop_optimizer.Variables.Experiment import Experiment
from discopop_library.discopop_optimizer.utilities import progress
from discopop_library.discopop_optimizer.utilities.MOGUtilities import (
    get_available_decisions_for_functions,
    show,
)
from discopop_library.discopop_optimizer.suggestions.importers.main import import_suggestions

from discopop_library.HostpotLoader.hostpot_loader import run as load_hotspots


def run(arguments: OptimizerArguments) -> None:
    # the cost models are created by recursive functions, which descend once per node of a function
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 100000))
    if arguments.interactive:
        run_interactive_optimizer(arguments)
    else:
        run_passive_optimizer(arguments)


def _load_parallel_loop_models(system: System, arguments: OptimizerArguments) -> None:
    """The formulas of the given files replace the ones stored with the system."""
    host = system.get_device(system.get_host_device_id())
    threads = int(host.get_thread_count())
    paths = {"do_all": arguments.doall_microbench_file, "reduction": arguments.reduction_microbench_file}
    for suggestion_type, path in paths.items():
        if path != "None":
            model = load_parallel_loop_model(path, BENCH_TYPES[suggestion_type])
            if threads <= model.max_threads:
                system.set_parallel_loop_model(host, suggestion_type, model)
            else:
                warnings.warn(
                    f"{path} is not used: it was measured with up to {model.max_threads} threads, not with {threads}."
                )
        if system.get_parallel_loop_model(host, suggestion_type) is not None:
            source = "formula of the microbenchmarks"
        else:
            source = f"speedup {float(host.get_measured_speedup()):g} and start-up delay"
        print(f"Costs of parallel loops ({suggestion_type}, {threads} threads): {source}")


def run_passive_optimizer(arguments: OptimizerArguments) -> None:
    progress.enable(arguments.progress_events)
    progress.report_phase(progress.LOADING)

    # check prerequisites and setup folder structure
    if arguments.verbose:
        print("Started DiscoPoP Optimizer...")
        print("Creating optimizer directory...")

    setup_optimizer(os.getcwd())

    optimizer_dir = os.path.join(os.getcwd(), "optimizer")
    # never leave the selection of an earlier run
    Path(optimizer_dir, SELECTION_FILE).unlink(missing_ok=True)
    Path(optimizer_dir, COST_TREE_FILE).unlink(missing_ok=True)
    explorer_dir = os.path.join(os.getcwd(), "explorer")
    profiler_dir = os.path.join(os.getcwd(), "profiler")
    pattern_file_path = os.path.join(explorer_dir, "patterns.json")
    if not os.path.exists(pattern_file_path):
        raise FileNotFoundError(
            "No pattern file found. Please execute the discopop_explorer in advance."
            + "\nExpected pattern file: "
            + pattern_file_path
        )
    file_mapping_path = os.path.join(os.getcwd(), "FileMapping.txt")
    if not os.path.exists(file_mapping_path):
        raise FileNotFoundError(
            "No file mapping found. Please execute the discopop_explorer in advance."
            + "\nExpected file: "
            + file_mapping_path
        )
    prepare_system_configuration(arguments)

    # create a new session, load data from previous steps)
    if arguments.verbose:
        print("Loading file mapping...", end="")
    file_mapping = load_file_mapping(file_mapping_path)
    if arguments.verbose:
        print("Done.")

    if arguments.verbose:
        print("Loading Hotspots...")
    hotspot_functions = load_hotspots(
        HotspotLoaderArguments(
            verbose=arguments.verbose,
            dot_discopop_path=os.getcwd(),
            get_loops=False,
            get_functions=True,
            get_YES=True,
            get_MAYBE=False,
            get_NO=False,
            log_level=arguments.log_level,
            write_log=arguments.write_log,
        )
    )

    if arguments.verbose:
        print("Done.")

    if arguments.verbose:
        print("Loading patterns...", end="")
    read_patterns_from_json_to_json(pattern_file_path, [])
    if arguments.verbose:
        print("Done.")

    if arguments.verbose:
        print("Loading detection result and PET...", end="")
    detection_result_dump_str = ""
    with open(os.path.join(explorer_dir, "detection_result_dump.json")) as f:
        detection_result_dump_str = f.read()
    detection_result: DetectionResult = jsonpickle.decode(detection_result_dump_str, keys=True)

    if "version" in detection_result.__dict__:  # for backwards compatibility
        if detection_result.version != get_version():
            warnings.warn(
                "Restored DetectionResult was created using different DiscoPoP version: "
                + detection_result.version
                + "; current: "
                + get_version()
            )
    else:
        warnings.warn("Restored DetectionResult does not contain version information and might be outdated!")

    if arguments.verbose:
        print("Done")

    # define System
    system = System(arguments)

    # todo connections between devices might happen as update to host + update to second device.
    #  As of right now, connections between two devices are implemented in this manner.
    # todo check if OpenMP allows direct data transfers between devices

    # load overhead measurements into system if existent
    _load_parallel_loop_models(system, arguments)

    # define Experiment
    experiment = Experiment(file_mapping, system, detection_result, profiler_dir, arguments, hotspot_functions)

    if arguments.profiling:
        experiment.profile = cProfile.Profile()  # type: ignore
        experiment.profile.enable()  # type: ignore

    # build optimization graph
    progress.report_phase(progress.GRAPH)
    if arguments.verbose:
        print("Creating optimization graph...")
    create_optimization_graph(experiment, arguments)

    # prepare forcing of data movement at branch end
    experiment.optimization_graph = prepare_forced_data_movement(experiment)

    if arguments.verbose:
        print("Done.")
    # import parallelization suggestions
    experiment.optimization_graph = import_suggestions(experiment)
    # optimize parallelization suggestions
    experiment.optimization_graph = optimize_suggestions(experiment)

    # insert device switch nodes
    # experiment.optimization_graph = insert_device_switch_nodes(experiment)

    if arguments.plot:
        show(experiment.optimization_graph, show_dataflow=True, show_mutex_edges=False)

    if arguments.verbose:
        print("# SUGGESTION ID -> NODE ID MAPPING")
        for suggestion_id in experiment.suggestion_to_node_ids_dict:
            print("#", suggestion_id, "->", experiment.suggestion_to_node_ids_dict[suggestion_id])
        print()

    # safety precaution: make sure the correct node ids are used everywhere
    for node_id in experiment.optimization_graph.nodes:
        node_data = data_at(experiment.optimization_graph, node_id)
        if node_id != node_data.node_id:
            node_data.node_id = node_id

    # get values for free symbols
    initialize_free_symbol_ranges_and_distributions(experiment, arguments, system)

    if arguments.verbose:
        print("# SUBSTITUTIONS:")
        for key in experiment.substitutions:
            print("#", key, " ->", experiment.substitutions[key])
        print()

    # calculate necessary updates for all created (i.e. mapped or collapsed) suggestions
    # this can get quite expensive for large software, so it should only be calculated upon request
    if arguments.single_suggestions:
        calculate_data_movement(experiment)

    evaluator = SymbolicEvaluator(experiment, arguments)
    plotter = CostModelPlotter(evaluator)

    # apply optimization steps if requested
    progress.report_phase(progress.SELECTION)
    best_configuration = None
    if arguments.optimization_level != 0:
        # calculate options for easy access
        available_decisions = get_available_decisions_for_functions(experiment.optimization_graph, arguments)

        if arguments.optimization_level == 1:
            measurements = load_measurements(os.getcwd())
            if measurements is not None:
                configuration = select_by_measurements(evaluator, measurements, optimizer_dir)
                best_configuration = get_optimizer_output_pattern(
                    configuration, evaluator.evaluate(configuration)[1], optimizer_dir, experiment
                )
            else:
                if hotspot_functions:
                    print(
                        "The hotspot data does not hold how often the loops were entered (measured by an older "
                        "version). Measure again to select the loops by their behavior in the measured runs."
                    )
                best_configuration = greedy_search(
                    experiment, available_decisions, arguments, optimizer_dir, evaluator, plotter
                )
        elif arguments.optimization_level == 2:
            # perform evolutionary search
            best_configuration = perform_evolutionary_search(
                experiment,
                available_decisions,
                arguments,
                optimizer_dir,
            )
        # calculate costs for all combinations of decisions
        elif arguments.optimization_level == 3:
            best_configuration = evaluate_all_decision_combinations(
                experiment, available_decisions, arguments, optimizer_dir
            )
        else:
            raise ValueError("No valid optimization method specified: " + str(arguments.optimization_level))

        print("BEST CONFIGURATION: ", best_configuration)

    progress.report_phase(progress.COSTS)
    write_cost_tree(evaluator, best_configuration.decisions if best_configuration is not None else [], optimizer_dir)
    progress.report_phase(progress.TRANSFERS)
    if best_configuration is not None:
        # calculate updates for best_configuration
        updates = new_calculate_data_transfers(experiment.optimization_graph, best_configuration.decisions, experiment)
        # register updates
        best_configuration.data_movement = []
        for u in updates:
            best_configuration.add_data_movement(u)

        best_configuration = optimize_updates(experiment, best_configuration, arguments)
        # append the configuration to the list of patterns
        experiment.detection_result.patterns.optimizer_output.append(best_configuration)

    if arguments.profiling:
        experiment.profile.disable()  # type: ignore
        if os.path.exists("optimizer_profile.txt"):
            os.remove("optimizer_profile.txt")
        with open("optimizer_profile.txt", "w+") as f:
            stats = pstats.Stats(experiment.profile, stream=f).sort_stats("time").reverse_order()  # type: ignore
            stats.print_stats()
        del experiment.profile  # type: ignore

    progress.report_phase(progress.SAVING)
    # save full experiment to disk
    export_to_json(experiment, optimizer_dir)
    # save updated patterns.json to disk
    export_patterns_to_json(experiment, os.path.join(optimizer_dir, "patterns.json"))
    # save updated detection_result to disk
    export_detection_result_to_json(experiment, os.path.join(optimizer_dir, "detection_result_dump.json"))

    # show the predicted execution times. The results are saved already, so this can be interrupted
    plotter.print_summary(best_configuration.decisions if best_configuration is not None else [])
    progress.save_times(optimizer_dir)
