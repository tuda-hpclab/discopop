---
layout: default
title: Optimizer
parent: Tools
nav_order: 12
---

# Optimizer
## Executable
`discopop_optimizer`

{: .note }
The optimizer is experimental. The [GUI](GUI.md#autotuning) uses it for the prediction in the stage *Autotuning*; the [MCP server](MCP_server.md) does not use it.
<!-- Known on example/example.cpp: the GPU patches (-s) do not compile, as they map the loop variable before it is declared -->

## Purpose
- Build an optimization graph from the program execution graph and the patterns found by the [explorer](Explorer.md), and evaluate mappings of the patterns to the devices described in a system configuration.
- Identify loop nests that can be collapsed (the `collapse` clause of loops).
- Select a combination of multiple patterns (`-o`: greedy, evolutionary or exhaustive search) so you do not have to choose combinable patterns manually.

## Required input
Run the tool from inside the `.discopop` directory.
- [File mapping](../data/Filemapping.md)
- [Profiling and instrumentation output](../data/Profiling_and_instrumentation_output.md)
- `explorer/patterns.json`, created by the [explorer](Explorer.md)

## Optional input
- Overhead measurements of the target system obtained with the OpenMP microbenchmark suite ([OpenMP-Microbench](https://github.com/discopop-project/OpenMP-Microbench)), passed with `--doall-microbench-file` and `--reduction-microbench-file`. <!-- UNVERIFIED: the link was not checked -->
- The system the optimizer assumes: the CPU and optional GPUs with their speedups, start-up delays and connections. It is set up in the [GUI](GUI.md#autotuning) (**Set Up System…** in the settings of the prediction) and stored

    - for you, in `~/.discopop_config/systems/<host name>.json`, used by all projects on this computer, or
    - for one project, in `.discopop/project/system.json`. This file also says which of the two the project uses, and holds the slowdown of the hotspot detection (`hotspot_slowdown`), which depends on the program.

    Speedup and delays of the CPU are stored per number of threads, and measured before the first prediction for a number of threads (see [below](#calibration)). The optimizer writes the configuration it used to `optimizer/used_system_configuration.json`. Projects with files of older versions (`optimizer/system_configuration*.json`) use these as a system of their own; the files are not changed.

    With `--system-configuration <file>`, the optimizer uses this file instead, and creates it if it does not exist. Only devices with `"enabled": true` (or without this property) are considered; two GPUs are included as disabled examples. If there is hotspot data, suggestions are selected for the CPU only.
  - `compute_init_delays[us]`: time to start a parallel loop (`doall`) and one with a reduction (`reduction`, the value of `doall` if missing). It decides which small loops are worth being parallelized, so it should fit the target system.
  - `hotspot_slowdown` (default: 20): how much longer a run with the instrumentation of the hotspot detection takes than a run of the optimized program. It relates the measured times to the start-up delays and does not have to be exact (measured: 43-50 for LULESH, 7-13 for miniFE).
- [Hotspot detection](Hotspot_detection.md) results. Only the loops of hot functions (`YES`) and of the functions calling them are considered then, and `-o 1` selects the loops by their measured behavior (see below).

## Calibration
If there are no values for the number of threads yet, the optimizer measures the CPU of the machine with the package `discopop-microbenchmark` (about 2 seconds): the start-up delays of parallel loops (`compute_init_delays[us]`) and the `speedup` of a compute-bound loop, for `OMP_NUM_THREADS` threads or, if it is not set, all CPUs (of an own system of the project: its `threads`). The compiler of the measurement is stored with the values.

- Without the package or a usable compiler, the default delays are used and a warning tells the reason; they are not stored, so the next prediction tries it again. `--no-calibrate` skips the measurement.
- `--calibrate` repeats the measurement and replaces the values for the number of threads and the [formulas](#formulas-of-the-microbenchmarks) (with `--system-configuration`: for the `threads` in the file), everything else is kept. If the measurement fails, the optimizer stops and nothing is changed. **Measure This Computer** in the GUI does the same.
- The delays depend on the OpenMP runtime, so measure with the compiler of the parallelized program: `$CXX` (unless it is a wrapper of DiscoPoP), otherwise `clang++` or the newest `clang++-<N>`.
- Run it on the machine which executes the parallelized program, e.g. a compute node instead of a login node, and without other programs, as they lower the speedup considerably.

### Formulas of the microbenchmarks
The first prediction on a computer also measures how parallel loops of different sizes scale with up to as many threads as there are CPUs. This takes about 10 seconds, needs at least 5 CPUs and version 1.1.0 of `discopop-microbenchmark`, and is stored with the system for all numbers of threads. [Extra-P](https://github.com/extra-p/extrap) derives a formula for the overhead of parallel loops from it, which depends on the threads, the iterations and the time of an iteration. A parallel loop then takes `sequential time / threads + overhead`, in the cost functions as well as in the selection based on the hotspot data. The overhead contains the start-up of the loop and its imperfect scaling, so the measured `speedup` and start-up delays are not used in addition. They remain the fallback without formulas and for more threads than were measured, and they are used if they were entered by hand for the number of threads. The benchmarks only compute: loops limited by the memory scale worse.

A loop with fewer iterations than threads is at most as many times faster as it has iterations, with and without formulas. The hotspot detection does not count iterations. They are derived from the entries of a loop directly inside, otherwise those of the dependence profiling are used, so its input should not be so small that important loops have fewer iterations than threads.

The results of the full OpenMP microbenchmarks (`--doall-microbench-file`, `--reduction-microbench-file`) replace the stored formulas. Extra-P needs at least five values for the threads, the workload and the iterations. The formulas are more accurate if these values are spread evenly over short and long loops:
```bash
doall_bench_1 -R 5 -D 3 -Q -T 2 3 4 6 8 -I 8 32 128 512 2048 8192 -W 2 8 32 128 512 2048 -O doall.json
reduction_bench -R 5 -D 3 -Q -T 2 3 4 6 8 -I 8 32 128 512 2048 8192 -W 2 8 32 128 512 2048 -O reduction.json
```
Do-all loops with shared variables use the formula of the benchmark `DOALL` too: in the benchmark `SHARED`, all threads write to the same array element, which makes it slower than the sequential loop.

## Output
The optimizer extends the original set of patterns with its results and stores them in `optimizer/patterns.json` (inside `.discopop`), next to the experiment data of the run.

If hotspot data with entry counts exists, `-o 1` selects the combination of loops which saves the most time in the measured runs. In every run, a parallel loop saves a share of its measured time and costs its start-up delay for every entry; the savings are summed over all runs, so longer runs count more. No assumption is made about how the inputs of the runs differ, so measure inputs which represent the intended use. Loops which exclude each other (e.g. nested loops) are compared as entire combinations: an outer loop has to save more than its inner loops together. The optimizer prints the saved share per loop and run. The shares are meant to rank the options, not to predict execution times. A loop is not collapsed by this selection unless only the collapsed version exists, as the measurements do not show a difference.

The selection is also written to `optimizer/selection.json`: every rated loop with the id of its suggestion, its saved share, its saved time in every run of the hotspot detection and the selected loops excluding it, together with the time of the program in these runs. With the [formulas of the microbenchmarks](#formulas-of-the-microbenchmarks), the selected loops also have their saved times for 1, 2, … threads (`scaling`). The stage [Autotuning](GUI.md#autotuning) of the graphical user interface shows it and measures it with the autotuner. On the command line, `discopop_auto_tuner -s <ids> --skip-removal-pass` does the same.

The cost functions are written to `optimizer/cost_tree.json`, as sums of products per function and loop which refer to the functions and loops inside of them (the format is described in `discopop_optimizer/optimization/cost_tree.py`). The graphical user interface evaluates them for other iteration counts and combinations of suggestions.

Without such data (none, or measured by an older version), `-o 1` is a greedy search based on performance models for the input of the dependence profiling.

During the search, every step which improves the solution is printed with a bar for the predicted execution time next to the sequential program. At the end, a plot shows the sequential program and the best solution after every step. A step is a decision for a loop in the greedy search. With hotspot data, it is a selected loop, starting with the one which saves the most, and the times are shares of the time of the sequential program in all runs.

After saving the results, the optimizer compares the parallelization options for the profiled input, based on the performance models: the options of the selected loops, or of all loops if nothing is selected (e.g. `-o 0`). `--plot-loops` adds the performance models: for every decision of the greedy search and for the selected loops at the end, it prints the models of the options and plots the predicted execution time of the program over the iterations of the loop, next to the entirely sequential program. The plots can be interrupted with Ctrl+C.

The [patch generator](Patch_generator.md) does not read this file by default. To create patches for it, run:
```bash
discopop_patch_generator -a optimizer/patterns.json
```

## Options

| Option | Default | Description |
|--------|---------|-------------|
| `-v`, `--verbose` | off | Enable verbose output. |
| `-p` | `0` | Program path pruning: `0` none, `1` prune to the paths that cover 80% of the observed decisions per path split, `2` prune to the most likely path. |
| `-o` | `0` | Optimization level: `0` none, `1` by the hotspot measurements or greedy, `2` evolutionary, `3` exhaustive. |
| `-opt-2-params <population_size> <generations>` | `50 5` | Parameters of the evolutionary optimization (`-o 2`). |
| `-s`, `--single-suggestions` | off | Generate individual suggestions for device mappings. |
| `--doall-microbench-file` | none | Do-all microbenchmark results, see [Formulas of the microbenchmarks](#formulas-of-the-microbenchmarks). |
| `--reduction-microbench-file` | none | Reduction microbenchmark results, see [Formulas of the microbenchmarks](#formulas-of-the-microbenchmarks). |
| `--system-configuration` | the system of the user or the project | System configuration file to use instead. |
| `--calibrate`, `--no-calibrate` | only if not measured yet | Measure the start-up delays and the speedup of this machine (see [above](#calibration)). |
| `--pin-function-calls-to-host` | off | Force function calls on the host; prevents offloading of entire functions. |
| `--profiling` | off | Profile the optimizer (writes `optimizer_profile.txt`). |
| `--plot-loops` | off | Also plot the performance models of the options of every loop over the iterations of the loop. |
| `--progress-events` | off | Print the progress as JSON for programs which read the output (used by the GUI). |
| `--log` | `WARNING` | Log level. |
| `--write-log` | off | Write a log file. |

Interactive pattern merging:

| Option | Description |
|--------|-------------|
| `-i`, `--interactive` | Start the interactive pattern merge tool. |
| `--interactive-export <ids>` | Merge and export the comma-separated suggestion ids. Requires `-i`. |

Experimental options:

| Option | Description |
|--------|-------------|
| `--allow-nested-parallelism` | Allow nested parallelism suggestions. The cost estimation may be inaccurate. |
| `--check-called-function-for-nested-parallelism`, `--no-check-called-function-for-nested-parallelism` | Extend the nesting check to called functions (on by default). Turning it off can reduce the run time, but allows nested parallelism across function calls. |
| `--plot` | Plot the internal graph. |
