---
layout: default
title: GUI walk-through
parent: Examples
nav_order: 3
---

# GUI walk-through
This walk-through takes the example program from a first configuration to an autotuned, parallelized version with the graphical user interface `discopop_gui`. Each stage of the workflow sidebar runs the matching DiscoPoP tool for you; the same steps on the command line are shown in [Project manager on the command line](project_manager_cli.md).

The labels below are taken from the source code of the GUI (`library/discopop_library/ProjectManager/qt_gui`, the default Qt version).

{: .note }
The screenshots are placeholders; they will be replaced by real ones.

## Prerequisites
- DiscoPoP is [installed](../setup/discopop.md), the virtual environment is active, and a display is available.
- Work on a copy of the example: `cp -r example /tmp/dp_example`.

## Step 1: Start the GUI
Start the GUI in the project directory, or select the project with `-p`:

```bash
cd /tmp/dp_example
discopop_gui
```

`discopop_project_manager --gui` does the same. If the project has no `.discopop/project/configs` folder yet, the GUI creates it and shows a message, "Project Initialized". The window "DiscoPoP Project Manager" opens.

![Main window of the GUI](../assets/screenshots/gui_main_window.svg)

The stages that work on one configuration (Configuration Setup, Build, Profiling, Patch Repair, Autotuning, Execute) show the execution configurations as tabs at the top of their page; the selected one is highlighted, and a click on another tab switches to it. The path of the `.discopop` folder is at the right end of the status line at the bottom. The left column is the workflow sidebar with the stages, grouped into "Setup" (Project Setup, Configuration Setup), "Pipeline" (Build, Hotspots, Profiling, Pattern Detection, Patch Repair, Autotuning, Execute) and "Results" (Report). Each stage shows a badge (✓ done, ! stale, ○ not run yet, ⊘ locked) and a line of detail. The selected stage is shown on the right, and the output of all jobs is in the output pane at the bottom.

## Step 2: Create a configuration with the wizard
If the project has no real configuration yet, the "Configuration Assistant" opens on its own. It has four pages:

1. **Build**: edit `compile.sh`. It is executed from the project root and has to use `$CC`/`$CXX` and `$CFLAGS`/`$CXXFLAGS`. For the example, replace the placeholder with `$CXX $CXXFLAGS example.cpp -o prog`. Below it are the fields "C compiler (CC)", "C++ compiler (CXX)", "C flags (CFLAGS)" and "C++ flags (CXXFLAGS)"; the defaults are `clang` and `clang++`. A warning appears only if DiscoPoP cannot copy the project into its parent folder (executions are then limited to the "in-place" mode). The collapsed parts "Incremental build script" and "Project directories" are optional; leave them for the example.
2. **Test Compilation**: click "Run Test Compilation"; the status shows "Success" or "Failed" and the output appears below. The settings for the other modes (`dp_settings.json`, `hd_settings.json`, `par_settings.json`) are derived and saved when you leave the page; "Advanced: derived settings" shows them for editing.
3. **Run**: enter a "Configuration name" (default `default`) and the `execute.sh`. For the example: `./prog`. The collapsed "Validation" part is optional (`validate.sh` checks the program output; a run counts as correct only if `execute.sh` and `validate.sh` both succeed); leave it empty for the example.
4. **Done**: a summary of what is written.

"Next >" moves on, "< Back" goes back, "Cancel" asks for confirmation, "Finish" creates the configuration, selects it and opens the Profiling stage, the first one of the pipeline.

![Configuration Assistant, first page (Build)](../assets/screenshots/gui_wizard.svg)

You can edit the wizard's results later: the stage **Project Setup** at the top of the sidebar shows `compile.sh` and the settings files, with the buttons "Save (Ctrl+S)", "Test Compilation" (its output appears in the output pane) and "Derive" (derives the settings of the other modes from `seq_settings.json`). "+" next to the configuration tabs adds a further configuration; the "⋯" menu next to them offers "New with Wizard…" and "Copy", "Rename" and "Delete" of the selected one (right-clicking a tab offers them for its configuration).

## Step 3: Edit the scripts
The stage **Configuration Setup** shows the files of the selected configuration in the sub-tabs `execute.sh`, `compile.sh (override)`, `validate.sh` and `compile_validate.sh (override)`. "Help" explains each script; "Add Override" and "Add validate.sh" create the optional ones. Save with "Save (Ctrl+S)".

![Configuration Setup stage with execute.sh and the Execution time setting](../assets/screenshots/gui_editor_execute_sh.svg)

The box **Execution time** below `execute.sh` sets what is measured. Off (default), the wall clock time of `execute.sh` is used. If your program prints its own time, tick "Read the execution time from the program's console output" and enter a regular expression whose first capture group holds the value, e.g. `Total time:\s*([0-9.]+)`. "Test" matches the pattern against the output of the last recorded run and shows "Matched in the last recorded run: ... s" or a failure. The setting is stored per configuration; see [Project manager](../tools/Project_manager.md).

The example prints no time, so keep the default.

### Optional: compile in advance (Build)
The stage **Build** (the first of the pipeline) compiles the configuration in the selected mode (seq, dp, hd) into a *build*, a copy of the project that is kept, without running it. Profiling, Hotspots and Execute run in that build and compile only if there is no current one, so a long compilation is done once. "Build" compiles if needed, "Rebuild" always; the table lists the builds (mode, suggestions, time, size) and checks or deletes them. Nothing is deleted automatically.

![Build stage with the kept builds of the configuration](../assets/screenshots/gui_build.svg)

## Step 4: Execute
Open the stage **Execute** (the last one of the pipeline).

![Execute stage after sequential and parallel runs](../assets/screenshots/gui_execute.svg)

| Card | Settings |
|---|---|
| Modes | "Sequential (seq)", "DiscoPoP Instrumented (dp)", "Hotspot Detection (hd)", "Parallel (par)". A mode is selectable once its settings file, the compile script and `execute.sh` exist. |
| Run | "Threads", "Repetitions" (the median is reported; only seq and par are repeated), "Label prefix" |
| Apply suggestions | "None (apply no suggestions)", "Apply manually selected suggestions" (select ids, "Browse / Edit →" opens the patches), "Apply autotuner-selected suggestions" |
| Advanced (collapsed) | "Execution timeout (s)", "Compilation timeout (s)", "Validation timeout (s)"; 3600 by default, 0 disables. "Log level"; "Execute in-place (no build is kept)"; "Keep the copies of failed builds"; "Build" (compile if there is no current build / always compile / never compile) and "Only compile, do not run" |

It measures the configuration, with or without the suggestions found by the later steps. Measure the original program first: select `seq`, `dp`, `hd` and `par` and click "Run". The output pane shows the compilations and runs; the button turns into "■ Stop" while the run lasts, and cancels it.

## Step 5: Profiling
Open the stage **Profiling** and click "Profile for Pattern Detection". It compiles the configuration in `dp` mode in a *build* (a copy of the project that is kept and reused by later profiling runs as long as nothing changed, so a long compilation is not repeated), runs it in a run directory of its own and puts the result into `.discopop/profiler` of the project, which creates the profiling data that the Pattern Detection stage needs. The collapsed section "Runs" lists the profiling runs and deletes them (the builds are listed and checked in the stage **Build**); which run the pattern detection is based on is chosen in the stage **Pattern Detection**. Nothing is deleted automatically. The card "Profiling data" shows when the last profiling run happened; "Advanced" holds the timeouts. The button turns into "■ Stop" while the run lasts; Profiling and Execute do not run at the same time.

## Step 6: Report
The stage **Report** shows all stored measurements.

![Report stage with the table of the measured runs](../assets/screenshots/gui_report.svg)

- The tab "Table" lists Config, Script, Setting, Label, Applied Suggestions, Not Applied, Threads, Status, Time, Speedup and Efficiency. Missing values are shown as "—", and applied suggestions as their IDs.
- The "+" button adds charts: "Trade-off scatter", "Thread scaling", "Speedup / efficiency bars" and "Runtime bars". Click a point or bar to see its details in the bar at the side.
- "Generate PDF Report" and "View Report PDF" create and open `full_report.pdf` (written to `.discopop/project/reports/<timestamp>/`); "Reload" refreshes the view.
- The resets are in the "⋯" menu of the stage Project Setup: "Reset Execution Results…" deletes the measurements and reports, "Reset Project…" everything in `.discopop` except the configuration files. Both ask for confirmation.

## Step 7: Hotspot detection (optional)
The stage **Hotspots** measures which code regions take the most time. Pattern detection and the hotspot-guided autotuning use the result.

![Hotspots stage after three measured runs, with the status chip and the regions](../assets/screenshots/gui_hotspot_detection.svg)

Check the configurations to measure in the card "Execution configurations" (at first only the selected one) and click "Run Measurements", with the "Repetitions" set below. It measures the checked configurations one after another: it instruments the program in `hd` mode (if the build is not current), runs each configuration and records its runs, and analyzes all runs at the end. The list shows the state of each configuration (queued, measuring, measured, failed, stopped). The status chip shows the build state, and the column shows the accumulated runs and the number of code regions classified YES / MAYBE / NO. The "⋯" menu offers "Re-instrument" (rebuilds), "Re-run Analysis" (analyzes the recorded runs again) and "Clear Measurements…" (deletes them).

The hotness of a region combines its average runtime with how strongly the runtime varies between runs. With a single run every ratio is 0.5, so check a second configuration with another input size for a meaningful result; both are measured with one click. The tabs "Runs" and "Regions" list the recorded runs and the regions (Hotness, Kind, Location, Name, Avg, Share, Min, Max, Ratio, Runs). The "+" button adds the charts "Hotness quadrant", "Top-N runtime bars" and "Per-region run profile". "Show in VSCode" in the detail bar opens a region in VS Code, if the `code` command is available.

For the example, which has a single configuration and runs only a few milliseconds, you can skip this step.

## Step 8: Pattern detection
Open the stage **Pattern Detection**. It is enabled after profiling data exists in `.discopop/profiler`. Without it, the stage is locked and "Go to Profiling" opens the stage that creates it. Without hotspot results, a card "Hotspots" suggests to run the hotspot detection first ("Go to Hotspot Detection").

![Pattern Detection stage after a detection run, with the table of suggestions and the details and patch of the selected suggestion](../assets/screenshots/gui_pattern_detection.svg)

- **Pattern Types**: `reduction` and `doall` are selected, `task` (experimental) is not.
- **Threads**: `auto` or a number.
- In "Advanced", **Dependency Data**: "default (full states)" or "no_states (states ignored)".
- In "Advanced", "Dump GUI data" runs the explorer with `--gui-dump`, which writes TaskGraph data under `.discopop/explorer/dumps/task_graph/`. The Explorer does not display graphs; load a dump in `discopop-gui` to render it.
<!-- Deprecated -->
<!-- - In "Advanced", "Dump GUI data" runs the explorer with `--gui-dump`, which writes TaskGraph data under `.discopop/explorer/dumps/task_graph/`. The Explorer does not display graphs; load a dump in `discopop-gui` to render it. -->

The card "Profiling run" names the profiling run the detection reads (or says that the data is not a kept run, e.g. because the program was profiled in place); "Choose another run" lists the profiling runs and uses the selected one. Click "Run Pattern Detection". The output of the [explorer](../tools/Explorer.md) appears in the output pane. Afterwards the stage shows the suggestions as a table with the columns ID, Type, Location, Function, Hotness and Pragma (the chip shows their number, or "No suggestions found"). Select a row to see its details and its patch with the changes highlighted on the right. For the example you see suggestion 0 (`#pragma omp parallel for firstprivate(N)`) and 1 (`... reduction(+:sum)`). You can edit a patch and save it with "Save File" in the window "Browse Parallelization Suggestions" (opened with "Browse / Edit →"). "Open in VSCode" opens the source file of the selected suggestion; "Show suggestions in VSCode" in the "⋯" menu opens the project in VS Code for the [extension](walk_through_vscode.md).

To select suggestions, use the selectors that appear in the Execute and Autotuning stages: tables with a check box per suggestion (ID, Type, Location, Hotness), with "Select all"/"Deselect all" and an entry "Select IDs" that takes lists and ranges such as `1,3,5-8`.

## Step 9: Patch repair (optional)
Some patches do not compile in a real project. The stage **Patch Repair** asks a large language model to fix them; see [Patch repair](../tools/Patch_repair.md). It is not needed for the example.

![Patch Repair stage after a run in which all considered patches compile](../assets/screenshots/gui_patch_repair.svg)

Choose the "Hotspot Types" to consider (YES, MAYBE, NO; NO is off by default) in the card "Settings", the "LLM Agent" ("Backend", "Model"), restrict the "Suggestion Scope", tick "Dry run (do not modify the patches)" to leave the patches as they are, and, in "Advanced", set the "Agent timeout (s)", the "Prompts / retries" and the log level. Then click "Run Patch Repair". The result appears in the tabs "Results" (one row per suggestion: Repaired, Compiles, Not repaired, Patch not applicable, ...) and "Patch" (the patch before and after the repair). The chip summarizes the run; its "Details" toggle shows the rest.

## Step 10: Autotuning
The stage **Autotuning** measures which suggestions, or which combination of them, really speed the program up.

Click "Predict Selection" first: the [optimizer](../tools/Optimizer.md) predicts the best selection from the hotspot data. "Measure Speedup" compares its run time with the sequential program, and "Apply" takes it to the stage Apply Suggestions. The tab "Selected Suggestions" lists it. To let the autotuner search among all suggestions instead, click "Show Settings" next to "Run Autotuning", which shows the following settings, and then "Run Autotuning":

![Autotuning stage with the live plot](../assets/screenshots/gui_autotuning.svg)

- In the cards "Execution" and "Measurement": where the programs run, "Threads" and "Repetitions" (runs per candidate; the median decides). They also apply to "Measure Speedup".
- In the card "Settings": "Hotspot types" (YES by default) and the "Algorithm": "No combination (measure only)", "Linear combination", "Evolutionary combination", "Greedy combination", "Coordinate descent combination" and "Hotspot-guided region descent" (default; needs hotspot results, a red hint tells when they are missing).
- In the card "Suggestion Selection": "Search for best combination" (with the suggestions the algorithm may explore) or "Evaluate a specific combination" (apply the chosen ids together and compare them to the baseline).
- In "Advanced": "Log Level".

For the example, choose "No combination (measure only)", which measures each suggestion alone, and click "Run Autotuning". The live plot shows the candidates as they are measured, the output pane shows the output of `discopop_auto_tuner`, and the chip shows the winner as "Best combination: ...". The status bar reports "Autotuning completed successfully". The example runs for milliseconds, so expect a speedup below 1; use a realistic workload for a real result.

To apply the result, go to the Execute stage, select "Apply autotuner-selected suggestions" and run the `par` mode: the suggestions are applied in the project copy that is executed. The Report stage then shows the speedup. To change your sources permanently, use the [patch applicator](../tools/Patch_applicator.md).

## Where to go next
- [GUI](../tools/GUI.md) describes each stage in detail.
- [Project manager](../tools/Project_manager.md) and [Autotuner](../tools/Autotuner.md) explain the underlying tools.
