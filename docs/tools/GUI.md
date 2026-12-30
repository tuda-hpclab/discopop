---
layout: default
title: Graphical user interface
parent: Tools
nav_order: 1
---

# Graphical user interface
`discopop_gui` opens a desktop window around the [project manager](Project_manager.md). It guides you from a first compile and execute script to measurements, hotspots, pattern detection, repair of generated patches and empirical autotuning. Each stage of the workflow sidebar runs the matching DiscoPoP tool for you and shows its result. Everything the GUI does is also available on the command line and through the [MCP server](MCP_server.md).

For a guided example, see the [GUI walk-through](../examples/walk_through_gui.md).

## Starting the GUI
Start the GUI in the root directory of your project:

```bash
cd <your project>
discopop_gui
```

| Command | Effect |
|---|---|
| `discopop_gui` | Opens the GUI for the project in the current directory |
| `discopop_gui -p <dir>` | Opens the GUI for the project in `<dir>` |
| `discopop_project_manager --gui` | Same as `discopop_gui` |
| `discopop_gui --gui-toolkit tk` | Opens the old Tk version of the GUI (see below) |

`discopop_gui` accepts the arguments of `discopop_project_manager`, but only `-p/--project` and the logging options matter for the GUI. A `.discopop` directory is created in the project if it does not exist yet; you do not need `--init`.

The GUI is being moved from Tk to Qt (PySide6). Both versions offer the same functions; the Qt version is the default, `--gui-toolkit tk` selects the Tk version until it is removed. The Tk version needs `tkinter` (Debian/Ubuntu: `python3-tk`), the Qt version comes with its Python package (`PySide6-Essentials`, a dependency of DiscoPoP); both need a display. Without a display (`$DISPLAY` and `$WAYLAND_DISPLAY` unset), the command prints

```text
ERROR: this command opens a graphical window, but no display is available (neither $DISPLAY nor $WAYLAND_DISPLAY is set).
-> For non-interactive use, see: discopop_project_manager --help
```

and exits with code 1. On such a machine, use the [project manager](Project_manager.md) or the [MCP server](MCP_server.md).

On a remote machine, e.g. an HPC login node, the GUI works over X forwarding (`ssh -X`). The Qt version responds noticeably faster there than the Tk version: it draws the window locally and sends the changed pixels, while Tk needs many round trips to the X server. If the Qt version reports that it cannot load the platform plugin "xcb", the remote machine lacks X libraries (usually `libxcb-cursor0`); `QT_DEBUG_PLUGINS=1` names the missing one.

{: .note }
Up to DiscoPoP 5.0, the bare `discopop` command opened the GUI. It is now the command line project manager.

## Window layout
![Main window with the workflow sidebar on the left and the output pane below the stage](../assets/screenshots/gui_main_window.svg)

The window has a workflow sidebar, the stage that is selected and an output pane. The sidebar and the status line form the frame of the window, in a darker shade than the page of the stage. The colors follow the light or dark color scheme of the desktop; **◐ Theme** at the bottom of the sidebar switches to *Light* (gray pages and off-white views, with more contrast than most light desktop schemes) or *Dark* (and back to *System*), and the choice is kept for the next start. The charts stay light. The status line at the bottom shows messages on the left and the path of the `.discopop` directory on the right (shortened in the middle; its tooltip shows all of it); when a new DiscoPoP version is available, **● Update available** appears next to the path, see [Updates](#updates). The menu bar has *View* (**Reset** undoes manual changes of the layout, **Show expert stages**), *Settings* (**Updates**) and *Help* (**Version**, **Check for updates**).

- **Configuration selector** (a card, the first content below the header of the stages that work on the selected configuration: *Configuration Setup*, *Profiling*, *Patch Repair*, *Autotuning*, *Execute* and *Apply Suggestions*; the other stages do not show it): the execution configurations of the project (the directories below `.discopop/project/configs/`) as tabs; the selected one is filled in the highlight color like the selected stage of the sidebar. A click on a tab switches to it, and the stage stays in front. The selection is the same on all these stages. When there are more configurations than fit, arrows at the end of the tabs (or the mouse wheel over them) scroll them. **+** creates an empty configuration (you enter a name; its `execute.sh` is a placeholder you have to edit). The **⋯** menu at the right end offers *New Configuration…*, *New with Wizard…*, *Copy*, *Rename* and *Delete* of the selected configuration; right-clicking a tab offers *Copy*, *Rename* and *Delete* of its configuration. A configuration created or copied here is selected and opens in *Configuration Setup* (after the question about unsaved changes); one created by the wizard still opens *Profiling*.
- **Next step**: the sidebar marks the recommended next stage with a quiet **NEXT** pill: Project Setup and Configuration Setup until they are complete, then Hotspots (only while there are no hotspot results; they are optional) and Profiling until profiling data exists, Pattern Detection while its result is missing or older than the profiling data, then Autotuning (Execute if there are no suggestions to tune). After a successful run (not a stopped or failed one), the header of the stage offers **Next: <stage> →**, which opens it; the button goes when the stage runs again, is no longer done or another configuration is selected. *Build* and the expert stages are never recommended.
- **Expert stages**: *Blocker Resolution* and *Patch Repair* need an LLM connection and are hidden from the sidebar by default. *View > Show expert stages* shows them (the choice is kept for the next start). *Blocker Resolution* appears anyway, with a **CHECK** pill and the number of blocked loops, when the pattern detection recorded at least one blocked loop (an empty `unsure_suggestions.json` does not count); a stage that already has results is never hidden, and a link to a hidden stage opens it.
- **Menu bar** (top of the window): *View > Reset* undoes manual changes of the layout (box heights, splitters, the output pane). *Settings > LLM connections…* and *Settings > LLM backends…* edit the LLM configuration that [patch repair](Patch_repair.md#choosing-a-model) and the blocker resolution share (`.discopop/patch_repair/llm_config.json`). A connection has a description, a backend (the coding agent, `opencode` or `claude`; the line below it says whether it can be run), a model (the list is what the backend reports, queried in the background; any model can be typed, empty is the backend's default), an optional timeout per call (empty: the agent timeout of the run), extra arguments, environment variables and the settings only its backend understands; **Add**, **Copy** and **Remove** manage the list. An empty backend setting is not stored and inherits the backend's default, named below the field. *LLM backends* sets per backend the executable (empty: the name on `PATH`; whether it can be run is shown after editing), arguments and environment added to every call, and the defaults of its settings for all connections. Both dialogs check the input on **Save**, write only their own section of the file and ask about unsaved edits on **Close**, Esc and when the window closes; a saved connection is offered by the *Blocker Resolution* and *Patch Repair* stages at once, and both query a backend with the executable set here. *Settings > Reload LLM configuration from disk* reads a file edited outside the GUI (both stages read their connections and the backend's executable again). *Settings > Blocker resolution prompts…* edits the prompts the [blocker resolution](Blocker_resolution.md) sends to the LLM agent (check, review, follow-up): the exact text, with the placeholders DiscoPoP fills in. A saved prompt is the project's own version (`.discopop/project/prompts/blocker_resolution/`, kept by *Reset Project*) and is used from the next run on; **Restore default** brings back the text shipped with DiscoPoP. Removing a placeholder, or adding one DiscoPoP does not fill in, is confirmed before saving. Unsaved edits are asked about when switching prompts or closing. *Settings > Blocker resolution modes…* chooses the modes the blocker resolution checks in by default for the project ([Modes](Blocker_resolution.md#modes); *accurate*, *rounding* and *relaxed* unless chosen otherwise, *optimistic* off, with the hint that it may enable additional speedups): the check boxes of the *Blocker Resolution* stage start from them, and so does a run from the command line without `--modes` (`.discopop/project/blocker_resolution_modes.json`; DiscoPoP's defaults are not stored, *Restore default* selects them).
- **Workflow sidebar** (left): the stages of the pipeline, grouped into three sections:
  - **Setup**: *Project Setup*, the build shared by all configurations, and *Configuration Setup*, the scripts of the selected configuration.
  - **Pipeline**: *Hotspots*, *Profiling*, *Pattern Detection*, *Blocker Resolution*, *Patch Repair*, *Autotuning*, *Execute*.
  - **Results**: *Report*, *Apply Suggestions*.

  Each stage shows a badge and a line of detail, for example "3 suggestions" or "sources changed". The badges are: ✓ done; ! stale, the result is out of date (for example "sources changed", "profiling data newer than the results", or "project directories changed" after the [excluded or included directories](Project_manager.md#project-directories) changed); ○ not run yet; ⊘ (a crossed-out circle) locked, the detail line says what is missing (for example "needs profiling data" for *Autotuning*). Locked stages can still be opened: *Pattern Detection* explains what is missing and offers **Go to Profiling**; *Autotuning* shows a warning with the missing prerequisite (profiling data or parallelization suggestions) and a button to the stage that creates it, and **Run Autotuning** is unavailable until then.
- **Stage** (right): the stage that is selected.
- **Output pane** (bottom): the output of all jobs, see [Output pane](#output-pane).

Every stage has the same header: its title, a one-line description, a status chip (a colored label; some chips have a **Details** toggle for the longer explanation) and its actions at the top right. The primary action, for example **Run**, is one button that turns into **■ Stop** while the job runs, at the right edge of the page. Settings are grouped in cards; settings that are rarely changed are in a collapsed **Advanced** section. On *Hotspots*, *Pattern Detection*, *Blocker Resolution*, *Patch Repair* and *Autotuning* the settings are a column at the left and the results take the rest of the page; **◂ Hide Settings** in the header hides the column, so the results take the whole width, and **▸ Show Settings** brings it back.

The Tk version (`--gui-toolkit tk`) keeps the old layout: the configuration list on the left with **+ New** and **Edit Compilation**, and the tabs *Editor*, *Execute*, *Report*, *Hotspot Detection*, *Pattern Detection*, *Patch Repair* and *Autotuning* on the right. The functions of the tabs are the same as those of the stages described below; the *Project Setup* stage is the window opened by **Edit Compilation**, the *Configuration Setup* stage is the *Editor* tab, the *Profiling* stage is the button **Prepare Pattern Detection** of the *Execute* tab.

The stages for later steps explain which prerequisite is missing: the detail line in the sidebar, and on mouse over. For example, *Pattern Detection* needs profiling data and *Autotuning* needs pattern detection results.

### Output pane
The output of all jobs is shown in one pane below the stages, with one tab per stage. Collapsed, the pane is one line that shows the last line any job wrote. It opens when a job starts; the toggle expands and collapses it, and **Clear** empties the shown output. The stages themselves have no consoles.

## Updates
The Qt GUI checks PyPI for newer versions of the installed DiscoPoP packages when it starts (in the background; a failed check, e.g. without network access, is not reported) and on **Help → Check for updates** (which reports the result in any case). **Help → Version** lists the installed DiscoPoP packages, their versions and where they were installed from (PyPI, or a local directory, an editable install or a VCS URL), and the Python interpreter.

An available update shows as **● Update available** in the status line. It opens a window with the packages, the installed and the available versions and the command that installs them (**Copy** copies it). **Update now** runs it with the `pip` of the Python environment the GUI runs in (`uv pip` if the environment has no pip) and shows its output. Packages such as the profiler are built from source while they are installed, which needs clang / LLVM 19-22 with its development files and CMake and can take several minutes. The update cannot start while a job of the GUI runs, and the window blocks the GUI until it is closed. **Restart now** starts the GUI again with the new version.

**Settings → Updates** switches the check at the start on or off and selects the release channel:
- *Automatic* (default): follows the installed version of the meta-package `discopop`. A final release installed means stable updates only; a pre-release installed (`pip install --pre discopop`) means pre-releases are offered as well.
- *Stable releases only* / *Include pre-releases*: one of the two regardless of the installed version.

Every installed package is checked, and the command pins each outdated one to its newest version (`discopop==5.0.3 discopop-library==1.0.1`): `discopop` itself only requires minimum versions of the other packages, so updating it alone would keep older versions that still satisfy them. A package that has no final release at all is offered its pre-releases on either channel, as pip does. Since the command names the exact versions, it needs no `--pre`.

Packages that were not installed from PyPI (an editable or local install from a checkout, or a package managed by conda) are listed but not checked. If `discopop` itself is such an install (a development install), the check at the start is skipped and **Check for updates** says to update the checkout instead. If only some packages come from elsewhere, the window shows the command but no **Update now**, as pip could replace them with the PyPI build.

The settings are stored in `~/.discopop_config/auto_updater/settings.json` (`automatic_check_active`, `release_channel`). The command line tools, the Explorer and the Tk GUI do not check for updates.

## Configuration assistant (wizard)
![First page of the configuration assistant](../assets/screenshots/gui_wizard.svg)

When the project has no usable configuration, the GUI opens the *Configuration Assistant* at start. It has four pages (the Tk version has eight steps); rarely needed parts are collapsed on the page they belong to:

1. **Build**: the shared `compile.sh` (use `$CC`/`$CXX` and `$CFLAGS`/`$CXXFLAGS`; the script must exit with `0`; the assistant asks for confirmation if it contains neither `$CC` nor `$CXX`) and the compilers and flags of the sequential build (`seq_settings.json`). A warning appears only if the parent directory of the project is not writable (then only in-place execution is possible). Collapsed and optional: **Incremental build script** (the shared `compile_incremental.sh`, proposed from `compile.sh`; see [Incremental builds](Project_manager.md#builds); an existing script starts checked, unchecking it asks whether to remove it) and **Project directories** (the excluded and included directories of [Project Setup](Project_manager.md#project-directories); every change is saved at once). The update check at the start (on by default) is switched in **Settings → Updates**, see [Updates](#updates); after the first start it runs once the assistant is closed.
2. **Test Compilation**: **Run Test Compilation** builds the project with the script and settings and shows the status and the output. When you leave the page, `dp_settings.json`, `hd_settings.json` and `par_settings.json` are derived from the sequential settings and saved; **Advanced: derived settings** shows them for editing.
3. **Run**: the name of the configuration (default `default`) and its `execute.sh`, a minimal run of the program. Collapsed and optional: **Validation** (`validate.sh` and, if validation needs another build, `compile_validate.sh`).
4. **Done**: a summary of what Finish writes.

After **Finish**, the new configuration is selected and the *Profiling* stage, the first one of the pipeline, opens. See [Project manager](Project_manager.md) for the meaning of the scripts and settings.

## Project Setup
![Project Setup stage with the shared compile.sh](../assets/screenshots/gui_setup.svg)

The *Project Setup* stage edits what all configurations share: `compile.sh` is shown at first, the other files, each in its own tab (`compile_validate.sh`, `compile_incremental.sh`, `seq_settings.json`, `dp_settings.json`, `hd_settings.json` and `par_settings.json`), are behind **More files** (selecting another file or changing one opens it), and what is project code and the OpenMP flags are in two collapsed sections below, with a one-line summary (e.g. "everything in the project, 2 excluded, 1 included"; "OpenMP flags - kept"). Unsaved changes mark the stage "Project Setup *" in the sidebar.

- **Save (Ctrl+S)** writes the files.
- **Test Compilation** (on the `compile.sh` tab) builds the project with the current script and settings, without recording a result. The output appears in the output pane, the outcome in the status chip.
- **Derive** (on the `seq_settings.json` tab) creates `dp_settings.json`, `hd_settings.json` and `par_settings.json` from `seq_settings.json`: `discopop_cc`/`discopop_cxx` for `dp`, `discopop_hotspot_cc`/`discopop_hotspot_cxx` and `-fopenmp` for `hd`, `-fopenmp` for `par`.
- The shared `compile_validate.sh` is optional (**Add** / **Remove**).
- The shared `compile_incremental.sh` is optional as well: it continues the kept build tree of the modes `seq` and `par` and only rebuilds what changed, for configurations that use the shared `compile.sh` (see [Incremental builds](Project_manager.md#builds)). **Add** shows a script proposed from `compile.sh` as an unsaved draft (**Discard Draft** drops it), which is written when you save; **Remove** asks first (the overrides of single configurations stay). Its Help button explains when it is used.
- **Project code** (collapsed) holds two cards. **Excluded directories**, on the left, shows the folders of the project as a tree (the subfolders of a folder are read when you open it; `.discopop` and `.git` are not shown). Check a folder that is no project code, e.g. the dependencies a CMake build fetches into `build/_deps`: it is neither part of `FileMapping.txt` nor of the AST, and its code is only analyzed for its memory accesses, as library code (see `DP_LIBRARY_ACCESSES` in the [environment variables](../setup/environment_variables.md)); the same holds for anything below it. The subfolders of a checked folder are shown checked and cannot be changed on their own. A toggle is saved at once, in `.discopop/project/excluded_directories.json` (kept by **Reset Project…**), and takes effect with the next build of a configuration; profile again afterwards. The project manager passes the list to every build as `DP_PROJECT_EXCLUDE_DIRS` (see [Environment variables](../setup/environment_variables.md)). The folders are read again when the stage is shown, so a build directory created meanwhile appears.
- **Included directories outside the project** (Qt version only), at the right of the excluded directories in the same section: directories outside the project whose code is project code as well, e.g. sources shared between projects. **Add…** picks one (a directory inside the project is refused, its code is project code anyway), **Remove** drops the selected one. Every change is saved at once, in `.discopop/project/included_directories.json`, and passed to every build as `DP_PROJECT_INCLUDE_DIRS`. These directories are not copied for the runs of a configuration, so their suggestions are only applied after a separate confirmation (see *Execute*).
- **OpenMP flags** (collapsed) removes `-fopenmp` & co. from the instrumented builds, see [OpenMP flags](Project_manager.md#openmp-flags).
- The resets are in the **⋯** menu of the header. Both ask for confirmation, which names what they delete, and are disabled while a run is in progress:
  - **Reset Execution Results…** deletes the measured runs of all configurations and the reports.
  - **Reset Project…** deletes everything below `.discopop` except the configurations, `compile.sh` and the settings: profiling data, suggestions, hotspot measurements, autotuning results, measured runs and reports.

Files without unsaved changes are read again when the stage is shown, so the files written by the configuration assistant or by another program appear.

{: .note }
The GUI does not derive the settings files again when it executes a configuration, so your edits of them are kept. The command line project manager overwrites them from `seq_settings.json` on every run.

## Configuration Setup
![Configuration Setup stage, execute.sh with the execution time setting](../assets/screenshots/gui_editor_execute_sh.svg)

The *Configuration Setup* stage edits the scripts of the selected configuration. Save with **Save (Ctrl+S)**. Every sub-tab has a **Help** button. The sub-tabs are:

| Sub-tab | Content |
|---|---|
| `execute.sh` | The timed run of the program. Contains the *Execution time* setting (see below). |
| `compile.sh (override)` | A build script used instead of the shared `compile.sh` for this configuration only. **Add Override** creates it, the button then removes it. |
| `validate.sh` | Optional correctness check, run separately from `execute.sh`. **Add validate.sh** creates it. |
| `compile_validate.sh (override)` | Optional build used for `validate.sh` only. |
| `compile_incremental.sh (override)` | Optional script that continues the kept build tree (modes `seq` and `par`) instead of building from scratch, see [Incremental builds](Project_manager.md#builds). **Add Override** shows a script proposed from the configuration's `compile.sh` (CMake, make, ninja build lines without configure and clean steps); it is written only when you save it. |

The scripts are executed with the project root as working directory and with the environment variables described in [Project manager](Project_manager.md#configuration-directory).

### Execution time
By default, the runtime of `execute.sh` is its wall clock time. Check *Read the execution time from the program's console output* to measure the time the program prints itself instead. *Pattern* is a regular expression whose first capture group holds the value; the default searches for `<DP_EXEC_TIME>1.234</DP_EXEC_TIME>`. **Test** applies the pattern to the output of the last recorded run without executing anything. The setting is stored in `execution_time.json` next to `execute.sh`. See [Measured runtime](Project_manager.md#measured-runtime).

## Hotspots
![Hotspots stage after two measured runs, with the status chip and the regions](../assets/screenshots/gui_hotspot_detection.svg)

The stage measures which loops and functions dominate the runtime. See [Hotspot detection](Hotspot_detection.md) for the method. Its tabs are *Runs*, *Regions* and the plot tabs added with **+** (*Hotness quadrant*, *Top-N runtime bars*, *Per-region run profile*). The settings column next to these tabs holds the configurations to measure, the measurement settings (*Repetitions*) and the measurements so far: the accumulated runs and the number of code regions per hotness.

The card *Execution configurations* lists the configurations of the project with check boxes (**All** / **None**) and the status of each: how many runs it has, or, during and after a measurement, *queued*, *measuring*, *measured*, *failed* (with the reason) or *stopped*. At first only the selected configuration (see the configuration selector of the other stages) is checked, and the check follows that selection; once you change a check box yourself, your choice stays (a configuration created later starts unchecked).

**Run Measurements** (**■ Stop** while it runs) measures the checked configurations one after another, in `hd` mode in place: it builds the program with `discopop_hotspot_cc`/`discopop_hotspot_cxx` when the build does not serve the configuration (missing, outdated, or another compile script), executes it *Repetitions* times, and at the end calls `discopop_hotspot_analyzer` once on all accumulated runs. A failing configuration does not stop the others; **■ Stop** ends the whole batch, and the configurations not measured yet are marked *stopped*. The status line sums up the batch, e.g. "1 measured, 1 failed ✗". Repeating one configuration only reduces noise. To make the hotness classification meaningful, measure several configurations with different input sizes; the runs of all configurations are combined. The status chip shows the state of the build of the first checked configuration, and the progress ("Measuring 2 of 3: B") while a batch runs.

Further actions are buttons in the settings column:

| Action | Card | Effect |
|---|---|---|
| Re-instrument | *Measurement* | Build the hotspot-instrumented program again |
| Re-run Analysis | *Measurements so far* | Run the analyzer again on the accumulated runs |
| Clear Measurements… | *Measurements so far* | Delete the accumulated runs |

*Runs* lists every recorded run (runs recorded elsewhere, for example in the Execute stage, by the command line or by the MCP server, are marked `(external)`). *Regions* lists the code regions with hotness (`YES`, `MAYBE`, `NO`), kind, location, average, share, minimum, maximum, ratio and number of runs, with filters for hotness and kind. **Show in VSCode** in the detail bar of a region opens it in VS Code.

Results are stored in `.discopop/hotspot_detection/` (`Hotspots.json` and the run log `measurement_runs.json`).

## Build
The *Build* stage compiles the selected configuration into a kept build per mode without running it (see [Builds](Project_manager.md#builds)). Its collapsed *Advanced* section holds project settings that are saved at once: *Call path pruning*, *Thread count in builds* and the paths ignored in build fingerprints; its summary names the settings that are not at their defaults (e.g. "call path pruning on, 2 ignored paths"), and the section opens while one of them shows a notice. The check box *Pass the thread count to compile scripts (OMP_NUM_THREADS)* of the latter is off by default, so that `nproc` in a compile script returns the number of CPUs; when on, it returns the thread count of the run (see [Thread count in builds](Project_manager.md#thread-count-in-builds)).

## Profiling
![Profiling stage with the time of the last profiling run and the timeouts](../assets/screenshots/gui_profiling.svg)

The *Profiling* stage compiles the selected configuration with the DiscoPoP compiler wrappers (`dp_settings.json`) and runs its `execute.sh` once. The compilation happens in a *build*, a copy of the project that is kept: the next profiling run uses it again as long as the project files, the compile script, the settings of the mode and the project directories are unchanged, so a long compilation is not repeated. The profiler records the data dependences that occur in the run; the run keeps them in a directory of its own, and the data of the latest successful run is put into `.discopop/profiler` of the project, where the *Pattern Detection* stage works on it.

The options *Build* (compile if there is no current build / always compile / never compile), *Only compile, do not run* and *Compile and run in the project directory (no build is kept or reused)* select what a profiling run does. The card **Builds and runs** lists the builds and the profiling runs of the project. **Check selected builds** compares the project with a build (this reads the whole project), **Use selected run for pattern detection** puts the data of another run into the project (the pattern detection results derived from the data there before are outdated afterwards), and the delete buttons remove builds and runs. **Builds and runs are never deleted automatically** and may need much disk space; *Calculate sizes* shows how much.

Its header holds **Profile for Pattern Detection** (**■ Stop** while it runs). The cards show the selected configuration and the time of the last profiling run (or which profiling files are missing), and explain the run. The instrumented program runs much slower than the original, so give the configuration a small, but representative input. *Advanced* (collapsed) holds the timeouts for compilation, execution and validation in seconds (0 = disabled).

Without `compile.sh`, `execute.sh` or `dp_settings.json`, the stage says what is missing; **Go to Project Setup** opens the *Project Setup* stage. The *Profiling* and *Execute* stages do not run at the same time.

## Pattern Detection
![Pattern Detection stage after a detection run, with the table of suggestions and the details and patch of the selected suggestion](../assets/screenshots/gui_pattern_detection.svg)

The stage runs `discopop_explorer` in the `.discopop` directory. It needs the profiling data of a `dp` run (run the *Profiling* stage first). Without profiling data, the stage says what is missing and offers **Go to Profiling**.

**Help** in the header explains the stage; the summary of the collapsed *Advanced* card names the settings that are not at their defaults.

The settings are cards:

| Card | Setting |
|---|---|
| Hotspots | Shown while there are no hotspot results: a hint and **Go to Hotspots**. The Explorer restricts its analysis to the hot parts of the program when `Hotspots.json` exists. |
| Detection | Pattern Types: `reduction` and `doall` (default); `task` is experimental. |
| Advanced (collapsed) | Dependency Data: `default (full states)` or `no_states (states ignored)`, i.e. `--ignore-dependency-states`. *Dump GUI data*: passes `--gui-dump` to the Explorer, which saves TaskGraph data under `.discopop/explorer/dumps/task_graph/`. The Explorer does not render graphs or open a window; load a dump in `discopop-gui` to view it. Detection remains cancellable. |
<!-- Deprecated -->
<!-- | Advanced (collapsed) | Dependency Data: `default (full states)` or `no_states (states ignored)`, i.e. `--ignore-dependency-states`. *Show graph visualization*: Tk version: runs the Explorer inside the GUI process and shows its graphs in the *Graph Visualization* tab; the window is unresponsive while it runs. Qt version: runs `discopop_explorer --visualize`, which shows the graphs in a window of its own (needs the package `discopop-gui`); the GUI stays responsive and *Stop* works. | -->

**Run Pattern Detection** (**■ Stop** while it runs) starts the detection. Below the table of suggestions, next to their number, **Browse / Edit Patches…** opens a window in which the patch files of the suggestions can be edited, and **Show Suggestions in VSCode** shows them in VS Code (the `code` command must be on your `PATH`).

Suggestions the [Blocker Resolution](#blocker-resolution) put into use join the table, marked *agent-approved*: their id and type in orange italics, the type with the suffix *(agent-approved, &lt;mode&gt;)* (the [mode](Blocker_resolution.md#modes) their declared result differences fit in: *accurate*, *rounding* or *relaxed*), the mode, the differences and the assumption in the tool tip and the details. Their *Hotness* is classified like that of the other suggestions, by the loop the agent resolved, and agrees with the order in which the autotuner tries them. *Hotspot-guided region descent* skips an approval nested in a loop whose suggestion it accepted, like any nested suggestion (see [Autotuner](Autotuner.md#hotspot-guided-region-descent--a-6)). The status chip counts them (e.g. *15 suggestions (1 agent-approved)*), and a line below the table explains the marker. *Autotuning* and *Execute* offer them like DiscoPoP's own suggestions, with the same marker, until they are withdrawn. A change made outside the GUI (e.g. `discopop_blocker_resolution` in a terminal) shows up when the window is activated again.

Loops that only a few dependencies between their iterations keep from being suggested (the *unsure suggestions* of `explorer/unsure_suggestions.json`, see [Blocker Resolution](#blocker-resolution)) are the *blocked loops*. They are not suggestions and are not in the table by default: the link **N blocked loops – show** below the table (or the choice **Blocked** of the origin filter at the right of the filter line) shows them grayed out instead of the suggestions. Their details list the blockers (type, source → sink, variable, origin) instead of a patch, with **Open Blocker Resolution**, which switches to that stage. The chip counts them (e.g. *170 suggestions, 12 blocked*). Only loops with at most `--unsure-max-blockers` blockers (default 4) are recorded; a loop with more is not listed. A blocked loop has no patch and no check box: *Execute*, the *Autotuning*, **Browse / Edit Patches…** and **Show Suggestions in VSCode** never offer or apply it, and it is never written to `patterns.json` or `patch_generator/`. Whether the detection records them is the setting *Also record unsure suggestions*.

![Pattern Detection on relearn, filtered by origin to the two agent-approved suggestions, whose type names their mode](../assets/screenshots/gui_pattern_detection_origin_filter.svg)

The stage shows its results itself. The table lists the suggestions with ID, type, location, function, hotness and pragma; a filter line, a type filter and, once there are agent-approved suggestions, an origin filter (*DiscoPoP*, *Agent-approved*, or the approvals of one mode) narrow the rows, and the columns can be sorted. The suggestion selections of *Execute*, *Autotuning* and *Patch Repair* use the same table: a filter never changes what is selected, but while it hides rows, the toggle acts on the rows shown (*Select shown* / *Deselect shown*), so that e.g. the *relaxed* approvals leave the autotuner's search space at once. For the selected suggestion, the details and the patch are shown below the table, the patch as a colored diff; **Open in VSCode** opens the source file at the loop of the suggestion. The chip shows the number of suggestions, or that none were found. The patch files are in `.discopop/patch_generator/`.

If the profiling data was instrumented with other [project directories](Project_manager.md#project-directories) than the current ones, the chip says *Project directories changed* (Qt version); run the *Profiling* stage again to update the data. The same holds if the data was pruned with other [call path pruning](Project_manager.md#call-path-pruning) settings or hotspot results (chip *Call path pruning changed*). The chips of the *Profiling* and *Hotspots* stages do the same (the latter for the `hd` data), and the sidebar marks both stages stale.

Results are the files described in [Explorer](Explorer.md): `explorer/patterns.json` and the patches in `patch_generator/`.

## Blocker Resolution
![Blocker Resolution on relearn: the mode check boxes (optimistic off, with its hint), and the results with the Mode column; the two hot Barnes-Hut loops were checked in accurate, rounding and relaxed](../assets/screenshots/gui_blocker_resolution.svg)

The stage runs the [blocker resolution](Blocker_resolution.md) (`discopop_blocker_resolution`): an LLM agent resolves the blockers of the *unsure suggestions*, loops DiscoPoP did not suggest because of a few dependencies between their iterations. It is locked until `explorer/unsure_suggestions.json` exists, i.e. until the pattern detection ran with unsure suggestions (`discopop_explorer --unsure-suggestions`; the *Pattern Detection* tab does this with "Also record unsure suggestions", on by default). The sidebar marks it stale when the pattern detection ran again after the check: the ids may then name other loops, and the approvals cannot be used before the check is run again. The results table lists every unsure suggestion as soon as it exists, with its location and the number of blockers: *Not checked* before a run, *Skipped (cold)* if the hotspot filter skipped it, else the result; *Details* of an unchecked row shows its loop, directive and blockers. The *Hotspot* column is the class (YES, MAYBE, NO) of the hotspot loop that starts in the loop, as the hotspot filter uses it; empty without hotspot results.

The long explanations (what an approval is, the modes) are behind the **Help** button of the header and in tooltips; the collapsed *More options* and *Advanced* sections summarize the settings that are not at their defaults.

**An approval is the agent's judgement, not DiscoPoP's analysis.** It rests on an assumption the agent states, which the stage shows next to every approval and before it is used. Nothing the check approves is used by the other stages until you ask for it.

| Card | Setting |
|---|---|
| LLM Agent | *Connection*: a stored connection of the LLM configuration shared with [patch repair](Patch_repair.md) (`.discopop/patch_repair/llm_config.json`); its backend and model are shown read-only and the run passes `--connection`. With the first entry, *(choose backend and model below)*, *Backend* (the installed agent preselected, with its version or how to install it; queried with the executable set under *Settings > LLM backends*, else the name on `PATH`) and *Model* (an editable list of the models the backend reports; empty: the default) are used. With several stored connections, backend and model alone still work (only the backend's section of the file applies); with exactly one stored connection, they override that connection's. |
| Check | *Modes* are visible; the other check options (below) are behind the collapsed *More options*. *Have every approval reviewed by a second agent call* (off: `--no-review`), *Modes* (one check box per [mode](Blocker_resolution.md#modes), for the next run; they start from the project's default modes, chosen under *Settings > Blocker resolution modes* and kept in `.discopop/project/blocker_resolution_modes.json`: *accurate*, *rounding* and *relaxed* unless chosen otherwise, *optimistic* off, with the hint that it may enable additional speedups and its results need validating; the caption names the widest selected mode, in which every loop is checked; `--modes`), *Check hot loops in each selected mode, the strictest first* (on by default, modes not selected are left out; off: `--no-escalate-yes`), *Give the agent DiscoPoP's data (MCP)* (on by default; off: `--no-discopop-tools`) |
| Suggestion Scope | *Considered Suggestions*: the unsure suggestions to check as ids and ranges (`12,15-18`; empty: all; ids that are not unsure suggestions are left out), the hotspot types (*YES*, *MAYBE*, *NO*; as in *Patch Repair*, `NO` is off by default and without hotspot results every suggestion counts as `YES`; ids named in the scope are checked regardless; `--hotspot-types`), and the maximum number to check |
| Advanced (collapsed) | Parallel agents (how many suggestions are checked at the same time, default 4; `all`: no limit), agent timeout (default 600 s), prompts and retries (with the number of agent calls they allow), log level |

The right side shows *Results*, one row per handled suggestion: id, location, state (*Approved*, *Rejected*, *Unsure*: the agent could not decide, *Error*: no usable answer), the mode (of an approval; for a hot loop checked in several modes the modes tried in order, e.g. *accurate → rounding*: rejected in accurate, approved in rounding), the declared result differences (`none` or the kinds, e.g. `rounding`), the number of tool calls, the review's verdict and the model (a cost column appears if the check records one). The suggestions the last run skipped by the hotspot filter are named below the results (*Skipped (cold)*, with their type) and counted in the chip. *Details* shows the reason of a rejection, or the assumption and the mode of an approval with the justification of every blocker, the outcome of every mode tried, the review and the answers that were sent back; *Patch* the approved patch as a diff; *Transcript* every prompt, answer and tool call list (`*_tools.txt`) of the agent calls (of each mode tried, as `<mode>/<file>`).

![Details of a hot loop checked in all three modes, with the outcome of each](../assets/screenshots/gui_blocker_resolution_modes.svg)

![Transcript of the relaxed check, whose prompt states the rule of the mode](../assets/screenshots/gui_blocker_resolution_transcript.svg)

The run puts its approvals into use when it ends (setting *Use approvals right away*, on by default); read the assumptions in the details and **Withdraw** what you do not accept. Below the table, **Use approved suggestions** puts the approved rows that are selected (or all approved ones, if none is selected) into use, after a confirmation that names their assumptions: their patches are copied to `patch_generator/<id>/` with a marker (`agent_approved.json`), so the patch applicator, the autotuner, the *Execute* stage and the suggestion tables find them; the tables label them *(agent-approved)* in the type and name the assumption in the tooltip and the details. A generated patch is never replaced; the stage says why a suggestion was not used. **Withdraw** removes them again (the selected ones, or all). This is what `discopop_blocker_resolution --publish-approved` and `--withdraw-published` do.

## Patch Repair
![Patch Repair stage after a run in which all considered patches compile](../assets/screenshots/gui_patch_repair.svg)

The stage runs [`discopop_patch_repair`](Patch_repair.md): an LLM agent repairs generated patches that do not compile. Its cards are *Settings* (the hotspot types, `NO` is off by default, and *Dry run (do not modify the patches)*), *LLM Agent* and *Suggestion Scope*. *LLM Agent* is the box of the *Blocker Resolution* stage: *Connection* offers the stored connections of the LLM configuration shared with the blocker resolution (`.discopop/patch_repair/llm_config.json`); a selected one shows its backend and model read-only, and the run passes `--connection`. With the first entry, *(choose backend and model below)*, *Backend* (with its version or how to install it, queried with the executable set under *Settings > LLM backends*) and *Model* (the models the backend reports, editable; empty: the default) are passed as `--backend` / `--model`; with several stored connections only the backend's section of the file applies, and with exactly one they override that connection's. A connection that cannot be resolved, or a configuration that cannot be read, is shown under *Connection* and stops **Run**. The collapsed *Advanced* section holds *Parallel agents* (how many suggestions are repaired at the same time, default 4, `all`: no limit; the builds run one after another), the agent timeout, the number of prompts and retries and the log level. The chip summarizes the outcome of the last run; *Details* shows the rest.

![The Advanced section with the number of parallel agents](../assets/screenshots/gui_patch_repair_advanced.svg)

The right side shows *Results* (one row per suggestion) and *Patch*, the patch of the selected suggestion before and after the repair, as a diff.

![A run that repairs several suggestions at the same time: the chip counts the finished ones](../assets/screenshots/gui_patch_repair_running.svg)

## Autotuning
The stage finds a fast combination of suggestions for the selected configuration in two steps. The card at the top has a row for each of them, with its result and its buttons; the recommended next action is highlighted. **Help** explains how the steps differ.

**1 Prediction**

- **Predict Selection** lets the [optimizer](Optimizer.md) select the most beneficial do-all and reduction loops from the hotspot data; nothing is executed. It needs hotspot data with the number of loop entries; the stage asks for a new measurement if an older version measured it. It assumes this computer with the number of threads of the measurement, also if the measurement runs on a cluster.
- **Measure Speedup** runs the sequential program and the program with exactly this selection, at least three times each. Only the run times are compared: `validate.sh` is not run (the *Execute* stage does that), and the results and charts of an earlier search are kept.
- **Evaluate Prediction…** does the same for the configurations and the numbers of threads you check, to tell how well the prediction describes the behavior of the program. Further numbers of threads can be entered in the text field, e.g. `6, 12`. Meanwhile, a progress bar above the results shows what is running and how many of the measurements are done. The number of threads of the prediction is always measured; the others run in the same build and do not decide whether the selection is a good one. On a cluster, only the number of threads of the settings is measured. Those with hotspot data are checked at first, as they have a prediction of their own. A configuration which can not be measured does not stop the others.
- **Apply** opens the stage *Apply Suggestions* with the selection. It asks first if the selection was not measured or is not faster, and is not available if the program with the selection fails.

A change of the sources, the suggestions, the hotspot data or the system setup afterwards marks the selection as out of date.

**Show Settings** opens the settings of the prediction and its measurement: the system, and the cards *Execution* and *Measurement*, which it shares with the autotuning. **Set Up System…** opens a window with the [system](Optimizer.md#optional-input) the prediction assumes, as a drawing of the CPU and the devices connected to it. A click on a device or its connection shows its values at the right, where they can be changed:

- *CPU*: speedup and start-up delays for the number of threads of the `Threads` setting. The first prediction for a number of threads measures them, **Measure This Computer** does it again, together with the [formulas](Optimizer.md#formulas-of-the-microbenchmarks) which the prediction uses instead of these values, unless they were entered by hand (see [below](#measuring-this-computer)).
- *GPUs*: **Add GPU**, **Duplicate** and **Remove**, and *Use this device* to switch one on or off without losing its values. Speedup, delays and the speed of the connection have to be entered by hand. The prediction selects suggestions for the CPU only at the moment.
- *Hotspot slowdown*: how much longer a run with the hotspot instrumentation takes. It depends on the program and always belongs to the project.

*My settings (all projects)* stores the system for all projects on this computer, *This project only* gives the project a system of its own, which starts as a copy. **Save** also decides which of the two the project uses. A change of the used values marks the prediction as out of date.

**2 Autotuning**

- **Run Autotuning** searches for the fastest combination by measuring many of them, see below. The stage recommends it if no good selection was found (nothing to select, a failing program, or less than 2 % faster over all measured inputs), but never starts it by itself.
- **Show Settings** opens the settings of the search, incl. the shared cards *Execution* and *Measurement*.
- **Apply** opens the stage *Apply Suggestions* with the combination the search found. After a new pattern detection, the result is out of date and can not be applied.

The search does not always find the best combination. If both steps have a result for the selected configuration, *★ best* marks the better one: the predicted selection if it was measured clearly faster (more than 2 %) on the same machine, otherwise the result of the search.

Three tabs show the results:

- *Selected Suggestions*: a table with the suggestions at least one of the steps selected. *All rated loops* adds the loops the optimizer did not select, with the reason. A click on a suggestion shows its details and its patch.
- *1 Prediction*: while the optimizer runs, a progress bar, the steps of the prediction and the remaining time, which is estimated from the last prediction of the project. Then the predicted time saving per loop compared to sequential execution, which ranks the loops, with the saving of all selected loops together at the top (*Predicted Savings*). *Evaluation* shows the predicted (dashed) and the measured speedup (solid) of the selection over the number of threads, with a color for every configuration measured since the prediction. The legend names the average difference of each configuration, the tooltip of a measured point its values; with a single measured configuration, they are shown in the plot. The selection is always the one made for the number of threads of the prediction. The curve needs the [formulas](Optimizer.md#formulas-of-the-microbenchmarks); without them, only the speedup for that number of threads is predicted, and it ends at the largest number of threads they were measured with. A configuration without hotspot data is compared with the prediction for all measured inputs together (marked with \*) and does not count for the average; neither do runs with a single thread, whose speedup is always predicted to be close to 1, and measurements on a cluster. **Explore Cost Functions…** opens a window with the cost functions behind the optimizer: a tree of the functions and loops with their estimated share of the time of the program, sequentially and with the suggestions. The color of a share goes from green (low) to red (high). Below the tree, the iterations of the selected loop (with a slider) and its suggestion can be changed; the tree and the plot show the influence on the entire program, and dotted lines in the plot the state without the changes. The plot shows how the program scales: its time over the number of threads, with the selection of the prediction, whose number of threads is marked. The slider below it sets the threads for the times in the tree and the marked point; beyond the number of CPUs, the plot grows and the formulas are extrapolated (shaded). If the [formulas](Optimizer.md#formulas-of-the-microbenchmarks) are missing or were declined, only the threads of the prediction are known. **Measure This Computer** measures them (again), see [below](#measuring-this-computer). Loops with equal iteration counts can be changed together. **Reset Suggestions** returns to the predicted selection and keeps the iterations, **Reset** discards all changes. Nothing is saved, and the selection does not change. The cost functions are estimated from the profiled instructions, while the prediction rates the loops by their measured times, so the savings differ. The window needs a prediction made with this version.
- *2 Autotuning*: the progress of the last search, see below.

The measurement of the selection and the search share these settings:

| Card | Setting |
|---|---|
| Execution | *Run on*: this computer, or a Slurm cluster, where the candidates run as Slurm jobs, several at a time. The cluster can only be selected if Slurm is accessible from this computer (its tooltip says what is missing), a hint says when it was found. For this computer: *Parallel builds*, how many candidates are built at the same time (algorithms `0` and `3`; see [Parallel builds](Autotuner.md#parallel-builds)). For the cluster: how a stage is divided into Slurm jobs (their number, or the candidates per job), the [header of the job files](Autotuner.md#header-of-the-job-files) (account, partition, time limit, modules; **Edit…** shows a preview of the job files and can ask Slurm whether it accepts them), and whether candidates are built on shared nodes, so that only the runs reserve whole nodes; see [Slurm](Autotuner.md#slurm). The selection is kept for the next start |
| Measurement | `Threads`: `OMP_NUM_THREADS` of the measurements (`auto` = CPU count / 2). `Repetitions`: runs per candidate (default 1; a predicted selection is measured with at least 3). |

### Measuring this computer
The first prediction starts with a measurement of how parallel loops scale on this computer (about 10 seconds, once for all projects; other programs should not run meanwhile). **Measure This Computer** in **Explore Cost Functions…** and **Set Up System…** repeats it. A window then shows the result before it is used: for do-all loops and reductions, the overhead over the threads and the iterations, as a surface (the [formula](Optimizer.md#formulas-of-the-microbenchmarks)) and points (the measured values). The plots can be rotated with the mouse, a slider changes the time per iteration, and *Speedup* shows the resulting speedup instead.

- **Accept** uses the formulas, also instead of values entered by hand.
  The plots can be opened again later with **Show Formulas…** in **Set Up System…**.
- **Decline, Use Simple Values** uses the speedup and the start-up delays of the measurement. The formulas are not measured again by themselves.
- **Keep Previous Formulas** or **Keep Entered Values** changes nothing. It is offered if there are any.

If the window is closed without a decision, nothing is stored and a waiting prediction does not start. The *Output* pane shows the progress, the measured values, the formulas and the messages of failures, until the next prediction or search starts. Without formulas (fewer than 5 CPUs, or an older version of `discopop-microbenchmark`), the simple values are used without asking. On the command line, `discopop_optimizer` uses the formulas without asking.

### Searching with the autotuner
**Run Autotuning** starts [`discopop_auto_tuner`](Autotuner.md), which searches for the fastest combination by measuring many of them.

![Autotuning stage with the live plot](../assets/screenshots/gui_autotuning.svg)

The stage needs the output of pattern detection and the `dp` and `hd` settings. Without profiling data or parallelization suggestions, the stage shows a warning that names the missing prerequisite, with **Go to Profiling** resp. **Go to Pattern Detection**.

![The search space filtered to the agent-approved suggestions: the toggle acts on the rows shown](../assets/screenshots/gui_autotuning_select_shown.svg)

| Card | Setting |
|---|---|
| Settings | `Algorithm`: `0` to `6`; the GUI preselects `6`, *Hotspot-guided region descent*, which needs hotspot results (the stage warns if they are missing). The command line default is `0`. `Hotspot types`: `YES` (default), `MAYBE`, `NO`. |
| Suggestion Selection | *Search for best combination* (optionally restricted to a subset) or *Evaluate a specific combination*. **Browse / Edit →** opens the list of suggestions. |
| Advanced (collapsed) | Log level, build trees |

The tab *2 Autotuning* shows the search while the tuner runs, and the last search when the project is opened again (also one started on the command line). The output of the tuner is in the output pane.

- **Speedup**: the plot of every measured configuration.
- **Stages**: the [stages](Autotuner.md#stages) of the search from left to right, each a box with a tile per job. A stage is added when the search enters it. A tile shows the suggestions of the job and its state: queued, preparing, building, *built, waiting* (with parallel builds: until no other candidate is built or run; on a cluster: until its run starts), running, validating, then the speedup of a valid result or what went wrong (build or run failed, invalid result, not applied; *no result* if its Slurm job ended without one). On a cluster, the box says how many Slurm jobs run and wait. The combination the search ended with is framed and marked *best*. A click on a tile shows its runtime, return code, node and duration below the graph. The view follows the running stage until you scroll; *Follow the running stage* turns that on again. Searches that try one candidate after the other (all but `0` and `3`) have a stage per candidate; they share one box, in which arrows lead from tile to tile (the tiles of a stage without arrows are independent of each other). The tiles of the ceiling-guided search say what each step was for: *built* (compile check), *correct* (correctness run) or the speedup (timed run); *too slow* and *out of time* mark runs that a limit of the search ended.

![The stages of a search on a Slurm cluster: three candidates are measured, one runs, one waits for its run](../assets/screenshots/gui_autotuning_stages.svg)

Closing the window during a search asks whether to **Resume Later**, to **End the Search** (its result is the best combination measured so far) or to keep the window open. An unfinished search, also one that was ended by a crash, is shown above the settings with **Resume** and **Discard**; Slurm jobs that were submitted go on meanwhile. See [Resuming a search](Autotuner.md#resuming-a-search).

To run the program with the result of a search without changing your sources, go to the *Execute* stage, choose *Apply autotuner-selected suggestions* and run the `par` mode.

## Execute
![Execute stage](../assets/screenshots/gui_execute.svg)

The *Execute* stage compiles and runs the selected configuration, as `discopop_project_manager -x` does, and records the measurements. Its header holds **Run** (**■ Stop** while it runs). It is the last stage of the pipeline: it measures the configurations with or without the suggestions of the stages before it.

| Card | Setting |
|---|---|
| Modes | `seq` (sequential), `dp` (DiscoPoP instrumented), `hd` (hotspot detection), `par` (parallel). A mode is available when its settings file, the compile script and `execute.sh` exist. |
| Run | Thread count (`OMP_NUM_THREADS`), repetitions (median of N, `seq` and `par` only), label prefix, and a summary of the execution time setting of the *Configuration Setup* stage |
| Apply suggestions | None, manually selected suggestions (**Browse / Edit →**), or the suggestions selected by the autotuner |
| Advanced (collapsed) | Timeouts for execution, compilation and validation in seconds (0 = disabled), log level, *Execute in-place (no build is kept)*, *Keep the copies of failed builds*, *Build* (compile if there is no current build / always compile / never compile) and *Only compile, do not run* |

The profiling data for the pattern detection is created by the [Profiling](#profiling) stage. Runs of the `dp` mode in a project copy delete their profiling data with the copy.

{: .warning }
In-place execution together with applied suggestions modifies your project directory. The GUI asks for confirmation.

{: .warning }
Manually selected suggestions that patch files **outside of the project** (shared sources) need a confirmation of their own when **Run** is pressed: the dialog lists the files, which are modified in place, may be used by other projects and are restored after the run (also when it fails or is stopped). **No** cancels the run. The autotuner's selection never includes such suggestions. The suggestion tables mark them in the tooltip and in the details (*Outside the project*). The Tk version has no such dialog and refuses them.

Results are stored in `.discopop/project/execution_results.json`.

## Report
![Report stage](../assets/screenshots/gui_report.svg)

The *Report* stage shows all recorded measurements. The *Table* tab lists configuration, script, setting, label, applied and not applied suggestions, threads, status, time, speedup and efficiency; speedup is relative to the `seq` run of the same script. Times have their units, missing values are shown as "—", and applied suggestions are listed by their IDs. With the **+** button you add plots: *Trade-off scatter*, *Thread scaling*, *Speedup / efficiency bars* and *Runtime bars*. Click a point or bar to see its details.

- **Generate PDF Report** and **View Report PDF** create and open `.discopop/project/reports/<timestamp>/full_report.pdf` (the folder also holds `report.csv` and single PDFs). Viewing uses `xdg-open`.
- To delete the measured runs and the reports, use **Reset Execution Results…** in the **⋯** menu of the [Project Setup](#project-setup) stage.
- **Reload** re-reads the results.
- The *Amdahl ceiling* and *Amdahl limit* columns and the Amdahl charts estimate the best possible speedup of the applied suggestions from the runtimes of the hotspot detection. A suggestion inside another applied suggestion's region (also through calls) counts once, and a loop is capped by its iteration count (see the [ceiling model](Autotuner.md)). They need the extents of the suggestions, which the explorer writes into `explorer/suggestion_extents.json`. A detection result of an older explorer lacks them: the stage then recommends running the pattern detection again and offers **Compute Amdahl ceilings**, which extracts them from `detection_result_dump.json` in a separate process after a confirmation. That decodes the whole detection result and needs about 35 times its size in memory (41 GB and almost 5 minutes for a 1.2 GB result), which the notice estimates from the size of the dump.

## Apply Suggestions

The last stage writes suggestions into the **project sources**; everywhere else they only exist in temporary copies. The *Suggestions* table selects them by hand (nothing is selected at first; ids and ranges as in the other selectors), **Use the autotuner's best combination** selects what the autotuner found best for the selected configuration (unavailable without a result). Agent-approved suggestions are marked like everywhere else and counted below the table. The *Preview* is the combined diff of the selection, computed on copies; nothing is written until **Apply to project**.

- Applying and undoing are all or nothing: if one patch is rejected (also one hunk of it), every file is put back as it was, without `.rej` / `.orig` files (those that existed before stay), and nothing is recorded. The preview names such suggestions, and **Apply to project** is off for them. While a job of another stage runs, the stage is blocked, and the others wait while it writes.
- Suggestions that patch files **outside the project** are only applied after a confirmation that lists the files; they stay modified until undone.
- A warning shows when the project is a git repository with uncommitted changes of the files to be patched (not for untracked files; asked in the background when the stage opens and right before applying, then **Apply to project** asks to confirm): commit first, so that the applied suggestions can be reverted with git.
- The status chip lists the applied suggestions. **⋯ > Undo applied suggestions** lists them and, once confirmed, takes all of them out again, in reverse order (also those applied with the command line); it fails, changing nothing, if the code around one of them changed since.
- Afterwards *Build*, *Profiling* and *Pattern Detection* are marked stale (*sources changed*), as are the *Hotspots* whose build no longer matches the sources: they were made from other sources. The sidebar compares the set of applied suggestions (also those of the command line) with the set the results were made from, so after applying and undoing again it shows nothing stale; the fingerprint of an existing *Build* still differs (the files were rewritten) and the build is compiled again when needed. While a write is running, a marker and a backup of the files (`.discopop/project/apply_in_progress.json`, `apply_backup/`) exist; if the GUI was closed or crashed meanwhile, the stage shows a banner at the next start with **Restore** (puts every file back; files that differ from the backup, e.g. edited since, are copied to `.discopop/project/apply_backup.pre_restore/` first and named in the question) and **Discard** (keeps the files as they are, possibly half-applied). A marker counts as another window's running operation only while its process is alive (same boot and start time; this process only while it holds the transaction), else it is an interruption; closing the window while the sources are written asks whether to wait. A suggestion whose patch was regenerated or removed after it was applied is named in a banner (*its patch changed* / *its patch no longer exists*); it can no longer be undone safely, and **⋯ > Forget applied suggestions** removes it from the record once confirmed, leaving the sources untouched. Applying and undoing uses the [patch applicator](Patch_applicator.md) in the project's `.discopop`; `.discopop/project/source_changes.json` journals the changes.

## What the stages run

| Stage | Runs |
|---|---|
| Project Setup, Configuration Setup, Profiling, Execute, Report | The code of [`discopop_project_manager`](Project_manager.md) (in the GUI process) |
| Hotspots | The `hd` mode of the project manager, then `discopop_hotspot_analyzer` |
| Pattern Detection | `discopop_explorer` (subprocess; optionally writes GUI-loadable TaskGraph dumps with `--gui-dump`) |
<!-- Deprecated -->
<!-- | Pattern Detection | `discopop_explorer` (subprocess; in the Tk version in process with graph visualization) | -->
| Blocker Resolution | `python -m discopop_library.BlockerResolution` (`discopop_blocker_resolution`) as a subprocess; using and withdrawing approvals in the GUI process |
| Patch Repair | `python -m discopop_library.PatchRepair` (`discopop_patch_repair`) as a subprocess |
| Autotuning | `python -m discopop_library.EmpiricalAutotuning` (`discopop_auto_tuner`) as a subprocess |
| Apply Suggestions | The [patch applicator](Patch_applicator.md) (`apply` / `clear`) on a worker thread of the GUI process, in the project's own `.discopop`; the preview applies the selection to copies in a temporary directory |

## Where results are stored
Everything is stored in the `.discopop` directory of the project:

| Path | Content |
|---|---|
| `project/configs/` | Configurations, shared scripts and settings files |
| `project/execution_results.json`, `project/reports/` | Measurements and reports |
| `profiler/` | Profiling data of the `dp` mode |
| `hotspot_detection/` | Hotspot runs and `Hotspots.json` |
| `explorer/`, `patch_generator/` | Detected patterns and patches |
| `optimizer/` | The predicted selection (`selection.json`), its measurements (`selection_measurements.json`) and the other results of the optimizer |
| `auto_tuner/` | Results of the autotuner, and the record with which an [unfinished search](Autotuner.md#files-of-an-unfinished-search) is resumed |
| `blocker_resolution/` | Results of the blocker resolution, the approved patches and the transcripts |
| `patch_repair/` | Results of patch repair |

## Relation to the VS Code extension and the MCP server
- The [VS Code extension](../setup/vscx.md) is an addition to the GUI. It browses (and applies) the suggestions and hotspots inside the editor. **Show Suggestions in VSCode** opens the project there. The GUI does not need the extension.
- The [MCP server](MCP_server.md) uses the same configurations below `.discopop/project`. Configurations you created in the GUI can be used by an LLM agent and the other way round.
