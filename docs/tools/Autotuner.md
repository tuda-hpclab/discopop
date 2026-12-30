---
layout: default
title: Empirical autotuner
parent: Tools
nav_order: 10
---

# Empirical autotuner
## Executable
`discopop_auto_tuner`

## Purpose
Identify the best configuration of parallel code which is achievable by applying a combination of the parallelization suggestions found by the [DiscoPoP Explorer](Explorer.md). Internally, the [DiscoPoP patch applicator](Patch_applicator.md) is used to create different parallel codes, which will be compiled, executed, and evaluated based on the observed execution time and result validity.

## Search algorithms
The search algorithm is selected with `-A/--algorithm`. Note that the default, `-A 0`, does **not** combine suggestions: it measures every suggestion on its own.

| `-A` | Algorithm | Notes |
|------|-----------|-------|
| `0`  | No combination (measure only) | Default. Measures each suggestion individually. |
| `1`  | Linear combination | Accumulates suggestions that keep the result valid; does not require a speedup. |
| `3`  | Evolutionary combination | Genetic search. Uses randomness: every run draws a seed of its own, and measured runtimes vary. |
| `4`  | Greedy forward search | One pass over all suggestions, `O(N)` evaluations. |
| `5`  | Coordinate descent | Repeated bit-flip passes until no pass improves the runtime. |
| `6`  | Hotspot-guided region descent | Deterministic. Requires hotspot detection results. |
| `7`  | Ceiling-guided batch search | Ranks suggestions by their Amdahl ceiling, checks correctness on a cheap configuration and times only promising batches, within a time budget. Requires hotspot detection results. |

### Hotspot-guided region descent (`-A 6`)
This algorithm spends its measurements on the code regions that dominate the measured runtime, and makes every decision from sorted data so that two runs on a machine with stable timings produce the same sequence of measured configurations.

- Require hotspot detection results. Without `Hotspots.json` the algorithm stops with a message instead of falling back to treating every suggestion as a hotspot.
- Collect the hot loops of the requested `--hotspot-types` and the suggestions that parallelize them. Loops whose longest measured run is below `--hs-min-share` of the hottest loop's are dropped, so a cold loop never costs a compile-and-execute cycle.
- Rank the remaining regions by hotspot class (`YES`, then `MAYBE`, then `NO`) and, within a class, by their longest measured run. The class already combines both quantities of interest: the hotspot detection derives it from the region's average runtime *and* its scaling behaviour across the profiled input sizes. The longest run is preferred over the average because it describes the largest-input regime, which is where parallel speedup matters.
- Arrange the regions into a nesting forest and try the outermost region of each nest first. Hotspot runtimes are inclusive, so a hot loop and the loops nested inside it report nearly the same time; accepting the outer one therefore skips its whole subtree, which avoids nested parallel regions and the measurements they would cost. Only if the outer region does not pay off does the search descend one level. This holds for agent-approved suggestions too: one whose loop is nested in a loop whose suggestion was accepted is never measured by this algorithm. To compare it with the outer one, measure it on its own with `-s <id>`, restrict the search with `--search-space`, or use another algorithm.
- Accept a suggestion only if the code stays valid *and* the runtime improves by more than `--noise-threshold`. Every configuration is measured at most once and remembered, so measurement noise below the threshold cannot flip a decision.
- Finally, re-check whether any accepted suggestion can be removed again -- a suggestion accepted early was judged against a smaller configuration than the final one. Disable this pass with `--skip-removal-pass`.

`--max-measurements` caps the number of compile-and-execute cycles. Note that a search stopped by that cap, by `--search-time-limit` or by `CTRL+C` is no longer reproducible, and the tuner says so in its log.

For meaningful scaling information the hotspot detection should be run for at least two input sizes. With a single run the scaling ratio is constant, the hotspot classification degenerates to a single threshold on the average runtime, and the ranking reduces to plain descending runtime order. The tuner warns when it detects this.

### Ceiling-guided batch search (`-A 7`)
The other algorithms time every candidate on the tuning configuration (`-c`). For a large input that is expensive, and timing on a small input instead misleads: the regions that dominate a large input may hardly matter on a small one. This algorithm separates the two questions. It decides *what is worth timing* from the Amdahl ceiling of each suggestion (the share of the sequential runtime it parallelizes, estimated from the hotspot detection), checks *correctness* on a cheap configuration (`--correctness-config`, e.g. `tiny`), and times on `-c` only combinations that compile, are correct on the cheap configuration and promise a measurable gain.

- **Filter.** Candidates whose ceiling gain is negligible (at most a tenth of `--noise-threshold`) are dropped up front. Nothing is compiled up front: candidates are compiled lazily, when a batch considers them, so a candidate that no batch ever reaches is never compiled.
- **Ranking and batches.** The remaining candidates are ranked by their marginal ceiling gain over the accepted set, `C(accepted + c) / C(accepted)`. A batch is grown from the top of that ranking until it holds half of the ceiling gain that is still available (at least one suggestion), so high-impact suggestions tend to be tried alone and the long tail together. A batch is grown one suggestion at a time; before each addition the combination `accepted + batch + candidate` is compile-checked on the correctness configuration (once per combination), so only compiling combinations are ever run. A candidate that fails with the batch is compiled with the accepted set alone: if that fails too it is excluded (patch does not apply or does not compile), otherwise it is only left out of this batch. Suggestions nested in each other, alternatives for the same loop and mutually exclusive patterns never share a set.
- **The ceiling model.** `C(set)` is `1 / ((1 - p) + sum of the regions' times)` on the tuning thread count `n`. Only regions that are not part of another selected region count (`p` is their summed share): a region is part of another one if its lines lie inside it, or if it sits in a function that is called only from inside the other region (directly or through further calls; a function that is also called from elsewhere is not). A loop with `k` iterations needs `share * ceil(k / n) / k` of the runtime, not `share / n`: 11 iterations on 8 threads speed the loop up 5.5x, not 8x. The limit for unlimited threads is finite for such a loop (`share / k`). On LULESH the set that scored 0.94 / 5.5x at 8 threads (measured 1.22x) counts as 0.64 / 2.2x, because three of its loops run inside another one through calls. The iteration counts come from the dependence profiling input, not from the hotspot or tuning input: a loop whose trip count grows with the input is under-counted when profiled on a small input, which lowers its ceiling. `--no-iteration-cap` ignores them.
- **Correctness.** The accepted set plus the batch is run once on the correctness configuration. If it fails, the batch is bisected; a suggestion that fails together with the accepted set is excluded. Suggestions that are correct alone but not together keep the half with the larger gain; the other half is retried later and excluded if it fails again.
- **Timing.** Only then is the combination timed on `-c`. A batch is accepted if it improves the runtime by more than `--noise-threshold`. If it does not, or if it is invalid on `-c`, it is split into halves that are tried separately; a single suggestion is then excluded. Every combination is compiled, checked and timed at most once; later decisions about the same set reuse the result.
- **Slow cap.** A batch is only accepted if it beats the accepted set by the noise threshold, so a timed run that takes longer than the accepted set's run can never be accepted. Every timed run (and the final suspect run) is therefore stopped after `wall clock of the accepted set's run * 1.1 + 1 s` (the reference's wall clock before anything is accepted), in addition to the normal timeout (twice the reference) and the budget limit; the smallest limit wins. On miniFE (large input, 8 threads, 15 min budget) an accepted set ran 17 s while later batches ran 67-79 s: about 6 of the 15 minutes went to runs that could never be accepted. The cap is always on for `-A 7`. It bounds each execution of `execute.sh` (with `--execution-repetitions N` every repetition, against the wall clock of one execution of the accepted set), not the build, the validation or the correctness runs. The wall clock is used, not the time read with `--execution-time-regex`, which is at most the wall clock. A run stopped by the cap is *too slow*, a valid run that did not improve, not an incorrect one: a batch is split, a single suggestion is excluded as `ineffective`, and `stopped_slow` is set in its `ceiling_batch` event and in `ceiling_search.json`. Its runtime is only a lower bound (the time it ran), it is cached as such, and it is not counted as valid, invalid or failed: the `measurement` event and `measurements.json` carry `"stopped_slow": true` (return code 0), the GUI chart draws an open triangle at the speedup that run could reach at most, labelled "stopped: slower than accepted (> X s)". A run stopped by the budget limit still ends the search without a verdict, and one stopped by the normal timeout (when that is the smaller limit) is a failed run as before.
- **Warnings.** A batch that improves the runtime but realizes less than `--gain-warning-share` (default 0.5) of the gain its ceiling promised is accepted with a warning: one of its members may slow it down without outweighing the others. Its members with a below-average gain are suspects. At the end, one timed run without all suspects decides whether they stay.
- **Stopping.** The search stops when nothing left could improve the runtime by more than the noise threshold even in theory (`C(accepted + all remaining) / C(accepted)`), when no candidate is left, when `--max-measurements` timed runs were made, or when the `--time-budget` is used up.
- **Time budget.** `--time-budget` is a hard deadline for the whole tuner run: it counts from the start of `discopop_autotuner` (the reference run on `-c` and the correctness reference run are part of it, as are all compile checks, correctness runs and timed runs), and everything finishes or stops within it, up to the bookkeeping after the last step (writing the results, removing a copy): on PolyBench `adi` a 30 s budget ended after 30.5 s, a 45 s one after 43 s. There is no final re-run and no reserve. Two mechanisms keep the deadline. Before a compile check, a correctness run or a timed run, the step's estimate (the last duration of its kind) has to fit into the time left, otherwise the search stops. And every build, run and validation is limited to the time left; a step that is stopped by that limit has no outcome: the candidate is not excluded or rejected, nothing is cached, no measurement is recorded, and the search ends. The deadline cannot cover the preparation of a candidate (copying the project, applying its patches) before a step, and a program that survives the `timeout` signal. If no hotspot data exist and the search falls back to coordinate descent, that search starts no measurement that, judged by the last one, cannot end before the deadline; its result is then selected by the usual re-run, which can end after the deadline.
- **Result.** The result is the accepted set with the runtime the search measured for it, not the fastest timed run and not a new run: a run that was faster by less than the noise threshold was rejected by the search and is not selected afterwards. If a limit stopped the search (time budget, `--max-measurements`, Ctrl-C), the result is the best found so far; `results.json` says so (`search_complete: false`) and the tuner warns "Search stopped by the time budget; reporting the best result so far: [...]".

`.discopop/auto_tuner/ceiling_search.json` records the candidates with their share and gain, every exclusion with its reason, the accepted set, warnings and the suspect run, the budget (`given_s`, `spent_s` counted from the start of the tuner, `complete`) and the stop reason. The [GUI](GUI.md)'s live plot shows the predicted against the measured speedup of every timed batch, the compile and correctness checks on the cheap configuration, and the budget.

Limitation: a suggestion's share is taken from the longest hotspot detection run, i.e. the largest profiled input. It describes the tuning configuration only if that configuration was among the inputs of the hotspot detection and is its largest one. Without hotspot detection results, the algorithm falls back to coordinate descent (`-A 5`) and says so.

## Measuring a given selection
`-s/--suggestions <ids>` skips the search and measures the comma separated suggestions as one configuration, compared to the reference. By default, the tuner then refines the selection: it measures it again with hotspot instrumentation and drops the suggestions that slow their code region down. Add `--skip-removal-pass` to measure exactly the given selection and nothing else.

## Compile-only runs
`--compile-only` builds every candidate and executes none of them, so a run answers "does this configuration compile?" instead of "how fast is it?". Nothing is measured, so no candidate is ranked, no speedup is reported and `results.json` is not written -- a configuration that was only ever compiled must never be named as the tuner's selection. The outcome is written to `compile_results.json` instead, which states separately whether the *reference* configuration built: when it did not, no candidate's failure says anything about its own patches.

This is what [patch repair](Patch_repair.md) uses to find the suggestions whose patches do not build, and to verify a repair, without paying a full program run per check.

## Measurement noise
Every comparison the search makes rests on a single program execution, so noise on the machine can decide which candidate looks faster. `--execution-repetitions N` (`-xr N`) runs each candidate `N` times and ranks it by the median of the measured times; the individual measurements are logged with the result, so a decision taken by a margin smaller than the spread between them is visible as such.

**The default here is 1**, unlike the project manager's 3. The tuner is the expensive place to repeat: it performs one program execution per candidate, so the count multiplies the runtime of a whole search.

Two cheaper measures come first:

- `--noise-threshold` already requires a suggestion to improve the runtime by a given margin (`-A 6`, 2% by default) before it is accepted, which is what keeps noise out of the *decisions*.
- Repeating the **final** measurements instead — `discopop_project_manager --execution-repetitions`, which is on by default — gives a stable reported runtime at no cost to the search. The two options are separate for exactly this reason.

Raising the tuner's own count is worth it when the machine's noise is large enough to decide the search's comparisons, i.e. comparable to `--noise-threshold`. See [Repeated measurements](Project_manager.md#repeated-measurements) for what is recorded.

## Required input
- `Parallel patterns` in the form of a `JSON` file, created by the [Explorer](Explorer.md)
- `Prepared patch files` created by the [DiscoPoP patch generator](Patch_generator.md) (the Explorer creates them already)
- An `execution configuration` created by the [project manager](Project_manager.md), which provides the `compile.sh` and `execute.sh` scripts used to compile and execute the created parallel code. Its optional `validate.sh` validates the results, and its optional `compile_validate.sh` builds the code that `validate.sh` runs whenever validation requires a different build than the timed execution. The tuner uses the `dp` and `hd` settings of the project, so run the configuration in these modes at least once.
- `Detected hotspots` (`.discopop/hotspot_detection/Hotspots.json`), created by the [Hotspot detection](Hotspot_detection.md). They are only required for `-A 6` and `-A 7`; for the other algorithms, all suggestions count as `yes` if no hotspot information exists.

The tool reads the `.discopop` directory it is started in; use `--dot-dp-path` to give another one. The project must not have patches applied.

## Output
The tuner does not modify your sources and, by default, keeps no code copy. Results are written to `.discopop/auto_tuner/`:

| File | Content |
|---|---|
| `results.json` | Per configuration: `applied_suggestions`, `speedup`, `efficiency`, `time` (and `not_applied_count` if patches could not be applied) of the best combination. With `-A 7` also `search_complete` (false if the time budget, `--max-measurements` or an interrupt stopped the search: the result is the best so far), `stop_reason`, `time_budget_s` and `tuning_time_s` (the whole run). `parallel_fraction`, `amdahl_ceiling` and `amdahl_limit` (null where unknown) follow the ceiling model above; `amdahl_regions` lists `{"share", "iterations"}` of the regions that count after nesting (iterations null without data), from which the ceiling at another thread count follows (`share * ceil(k / n) / k` per region, `share / n` without `k`, plus `1 - p`). Not written with `--compile-only`. |
| `measurements.json`, `progress.jsonl` | All measured combinations and the progress events (used by the [GUI](GUI.md)'s live plot) |
| `compile_results.json` | With `--compile-only`: whether each configuration compiles |
| `run.jsonl`, `run.jsonl.lock` | The record of the search, with which it can be [resumed](#resuming-a-search), and the lock of the running tuner; see [Files of an unfinished search](#files-of-an-unfinished-search) |
| `ceiling_search.json` | With `-A 7`: candidates, exclusions with reasons, accepted set, warnings, budget and stop reason |

Further files are `.discopop/measurements.csv` and `.discopop/dp_autotuner_statistics.dot` / `.svg`. On the console, the tuner prints its stages (see below) and a summary with the selected suggestions, the speedup, the parallel efficiency and the optimization time. The summary names the copy of the project that contains the best configuration; this copy only exists if you pass `--skip-cleanup`, otherwise it is deleted when the tuner exits.

### Stages
A search consists of *stages*, and a stage of *jobs*. A job is one candidate: its patches are applied, it is built, run and validated. The jobs of a stage do not depend on each other; the next stage starts when all of them have ended. `-A 0` has three stages:

```text
Stage 1: Reference: no suggestions: valid, 0.5471 s (0.7 s)
Stage 2: Measuring suggestions (3 jobs)
  [1/3] 0: valid, 0.4155 s
  [2/3] 1: failed to build
  [3/3] 4: not applied
Stage 2 finished: 1 valid, 1 failed, 1 not applied (1.1 s)
Stage 3: Best combination: 0: valid, 0.4131 s (0.6 s)
```

In an interactive console, a progress bar replaces the lines of the jobs. If the output goes to a file or a program instead, it also contains the events of `progress.jsonl` as `@@AT_PROGRESS` lines. `progress.jsonl` records the stages and every state of their jobs (events `stage_started`, `job_state`, `stage_finished`).

The stages of the other algorithms:

| Algorithm | Stages |
|---|---|
| `1`, `4`, `5`, `6` | one job per stage, as every candidate depends on the result of the one before |
| `3` | one stage per generation |
| `7` | one job per stage: a compile check, a correctness run or a timed run |
| `-s` | the selection; the two instrumented runs of the refinement (unless `--skip-removal-pass`); the refined selection |

A stage with one job is printed as one line when the job has ended.

To use the result, apply the selected suggestions with the [patch applicator](Patch_applicator.md) (`discopop_patch_applicator -a <ids>`), or let the project manager apply them in its project copy (`discopop_project_manager -x <configuration>:par -a auto`).

## Resuming a search
A search can be left at any time, also by a crash or a restart of the computer, and resumed later:

```text
discopop_auto_tuner --resume              # go on, with the arguments the search was started with
discopop_auto_tuner --discard-unfinished  # give it up: cancel its Slurm jobs, delete its copies
```

- **Leaving.** In the GUI, closing the window during a search asks whether to resume it later or to end it. On the command line, `kill` (`SIGTERM`), closing the terminal or a crash leave the search. Ctrl-C does not: it ends the search with the best result so far.
- **What is kept.** Every measurement that has ended; it is not repeated. On this computer, the candidate that was being built or run is measured again. With [Slurm](#slurm) and on a [cluster](#cluster-via-ssh), the submitted jobs go on while no tuner runs, and their results are collected when the search is resumed. With `-A 0`, these are all candidates once the reference was measured, with `-A 3` those of the current generation, with the other searches the current one.
- **One per project.** While there is an unfinished search, a new one is refused until it is resumed or discarded.
- **Nothing may have changed.** If the sources, scripts, settings, compilers, suggestions or hotspot results are not those the search was started with, resuming is refused, as the measurements could not be compared. The stored [header of the job files](#header-of-the-job-files) may be changed, e.g. to raise a memory or time limit that ended the search.
- **Errors** of Slurm or of the connection to a cluster leave the search as well, so it can be resumed once they are solved.
- `--compile-only` runs are not recorded.

In the GUI, the *Autotuning* stage shows an unfinished search with **Resume** and **Discard**.

### Files of an unfinished search
Do not edit or delete these files while a search is unfinished; `--discard-unfinished` removes what is no longer needed and cancels the Slurm jobs, which deleting the files does not.

| Path | Content |
|---|---|
| `.discopop/auto_tuner/run.jsonl` | One JSON object per line, appended when something happens (see below). The search is unfinished as long as there is no `end` entry. The file stays after the search; the next one replaces it. |
| `.discopop/auto_tuner/run.jsonl.lock` | Held while a tuner runs, so that a search is not resumed twice. The empty file stays; the lock itself ends with the tuner, also after a crash. |
| `.discopop/project/builds/slurm/<start>_<pid>/` | `--executor slurm`: the files the tuner exchanges with its Slurm jobs, in one directory per job array (e.g. `stage_2_build`, `stage_2_run`). Deleted when the search ends, unless candidates have no result: then it stays because of its logs. |
| `<cluster directory>/<project>-<id>/exchange/<start>_<pid>/` | the same on a cluster (`--executor cluster`) |

The entries of `run.jsonl` (field `entry`):

| Entry | Meaning |
|---|---|
| `run` | the arguments of the search and the fingerprint of its inputs |
| `stage` | a [stage](#stages) began: number, name, jobs |
| `result` | a job ended: its measurement, and the time `t` in seconds the search had been active |
| `interrupt` | the user stopped the search during this stage |
| `copy`, `copies` | ids of the copies of the project the search created |
| `exchange` | name of the directory for the exchange with the Slurm jobs |
| `phase`, `submitted`, `stored` | a job array is about to be submitted; was submitted; its times are in `execution_results.json` |
| `renew` | the jobs without a result are submitted again, as their job arrays cannot be found any more |
| `redo` | this stage and the following ones are measured again |
| `end` | the search ended: `finished`, `stopped`, `failed` (the reference) or `discarded` |

The directory of a job array contains:

| File | Content |
|---|---|
| `package_<n>`, `package.sh` | the candidates of the Slurm job `n`, and the job file |
| `submitted` | the id of the job array, or why Slurm refused it |
| `state_<i>`, `result_<i>` | what candidate `i` is doing, and its measurement |
| `records_<n>`, `done_<n>` | the entries for `execution_results.json`; the Slurm job `n` has ended |

## Options

| Option | Default | Description |
|---|---|---|
| `--dot-dp-path PATH` | current directory | Path to the `.discopop` directory |
| `-c`, `--config NAME` | `tiny` | Execution configuration to use |
| `-A`, `--algorithm N` | `0` | Search algorithm: `0`, `1`, `3`, `4`, `5`, `6`, `7` (see above) |
| `-s`, `--suggestions IDS` | | Skip the search; measure these comma separated suggestions as one configuration |
| `--search-space IDS` | all suggestions | Restrict the search to these suggestion ids (explicit ids, ranges are not expanded). Ignored with `-s`. With `-A 0`, a listed id the hotspot loader could not classify is measured as well. |
| `--no-agent-approved` | off | Do not search the suggestions an LLM agent approved and published (`discopop_blocker_resolution`). By default they are searched like DiscoPoP's own: they rest on the agent's assumption, not on DiscoPoP's analysis, and the search keeps them only if they pay off and validation passes. `discopop_blocker_resolution --withdraw-published` takes them back for good. |
| `--agent-approved-modes <modes>` | all | Search only the agent-approved suggestions of these modes, comma separated: `accurate` (identical results), `rounding` (identical up to rounding), `relaxed` (also other random numbers, another order, other ties, changes outside the blockers), `optimistic` (as relaxed, resting on assumptions the code does not prove); the mode is the one their declared result differences fit in (see [Blocker resolution](Blocker_resolution.md#modes)). Use `relaxed` and `optimistic` only with a `validate.sh` that accepts such results and catches wrong ones. |
| `-t`, `--threads N` | CPU count / 2 | `OMP_NUM_THREADS` of the measurements |
| `-ht`, `--hotspot-types TYPES` | `yes,no,maybe` | Hotspot classes to consider (`yes`, `no`, `maybe`) |
| `-xr`, `--execution-repetitions N` | `1` | Runs per candidate; the median ranks it |
| `-etr`, `--execution-time-regex [RE]` | per configuration | Rank candidates by the time the program reports; see [Measured runtime](Project_manager.md#measured-runtime) |
| `--noise-threshold F` | `0.02` | `-A 6`, `-A 7`: relative improvement a suggestion (or batch) needs to be accepted |
| `--hs-min-share F` | `0.01` | `-A 6`: ignore hot loops below this fraction of the hottest loop's runtime |
| `--max-measurements N` | `0` (no limit) | `-A 6`: stop after N compile-and-execute cycles; `-A 7`: after N timed runs on `-c` |
| `--search-time-limit S` | `3600` with `--executor local`, `0` (no limit) with `slurm` and `cluster` | `-A 3`, `-A 6` (also when it falls back to `-A 5`): end the search after S seconds and keep the best result so far. Checked between generations (`-A 3`) resp. measurements (`-A 6`), so the search can overshoot it. With Slurm the time in the queue counts as well. `-A 7` has `--time-budget` instead |
| `--time-budget S` | `0` (no limit) | `-A 7`: hard wall clock budget of the whole tuner run in seconds, counted from its start (reference runs and compile checks included); the best result so far is reported if it ends the search |
| `--correctness-config NAME` | the `-c` configuration | `-A 7`: configuration for compile checks and correctness runs; a smaller one than `-c` saves time |
| `--gain-warning-share F` | `0.5` | `-A 7`: warn about an accepted batch that realized less than this share of the gain its ceiling promised |
| `--no-iteration-cap` | cap on | Amdahl ceilings: do not limit a loop's speedup by its iteration count (counts come from the dependence profiling input) |
| `--skip-removal-pass` | off | `-A 6`: skip the final removal pass; with `-s`: measure exactly the given selection |
| `--skip-validation` | off | With `-s`: only compare the run times, `validate.sh` is not run. A wrong output is not noticed. |
| `--scaling-threads COUNTS` | off | With `-s`: run the selection with these numbers of threads (comma separated) as well, in the same build. This only shows how the program scales: the times are printed and written to `progress.jsonl` (event `scaling`), and do not change the result. |
| `--local-workers N` | `1` | Build up to N candidates at the same time; runs are never parallel (see [Parallel builds](#parallel-builds)) |
| `--executor local\|slurm\|cluster` | `local` | Where candidates are built and run: on this computer, as jobs of its [Slurm](#slurm), or on [a cluster reached via SSH](#cluster-via-ssh) |
| `--confirm-transfer` | off | `--executor cluster`: do not ask before the first transfer of the project |
| `--cluster NAME`, `--cluster-cleanup keep\|keep-project\|all` | the only one, its setting | `--executor cluster`: the cluster, and what is kept there. The options for `--executor slurm` below apply as well |
| `--max-packages M` | `4` | `--executor slurm`: at most M Slurm jobs per stage |
| `--jobs-per-package N` | | `--executor slurm`, instead of `--max-packages`: at most N candidates per Slurm job |
| `--max-parallel P` | `4` | with `--jobs-per-package`: at most P of the Slurm jobs run at the same time (`0`: no limit) |
| `--slurm-options OPTIONS` | | `--executor slurm`: options for `sbatch` in one argument, e.g. `--slurm-options="-p partition -t 1:00:00"` |
| `--slurm-build-options OPTIONS` | | `--executor slurm`: further options for the Slurm jobs that build, e.g. `--slurm-build-options="-c 4"` for parallel builds |
| `--slurm-header FILE`, `--slurm-build-header FILE` | stored header | Header of the job files for this run, see [Header of the job files](#header-of-the-job-files) |
| `--print-slurm-job` | off | Print the job files and exit |
| `--no-shared-builds` | off | `--executor slurm`: build on the exclusive nodes, right before the runs, instead of on shared nodes |
| `--resume` | off | Go on with the unfinished search; its arguments are used, see [Resuming a search](#resuming-a-search) |
| `--discard-unfinished` | off | Give the unfinished search up |
| `--compile-only` | off | Build every candidate, execute none |
| `--skip-cleanup` | off | Keep the created code variants (may need much disk space) |
| `--sanitize` | off | Run ThreadSanitizer if `DP_COMPILE_SANITIZE.sh` and `DP_EXECUTE_SANITIZE.sh` are provided |
| `-p`, `--plot` | off | Allow interactive plots |
| `--log LEVEL` | `WARNING` | Log level |
| `--write-log` | off | Write a log file |

## Limitations
Due to the empirical nature of the optimization approach described above, varying sets of input data might yield differing selected configurations.
For this reason it is important, that the used input data (typically specified in `execute.sh`) is representative for a production run of the software and large enough to allow for beneficial parallelizations.

## Where candidates are compiled
The `seq` and `par` candidates are compiled one after the other in the **kept build tree** of their mode, `<project directory>_discopop_builds/<configuration>_<mode>`, the same tree the [project manager's builds](Project_manager.md#builds) use: before a candidate is compiled, the tree is updated to its suggestions (only the files whose content differs are written) and the candidate is built and run while it holds the tree. With a [`compile_incremental.sh`](Project_manager.md#builds) the build system then recompiles only what the previous candidate did not have, which makes the search much faster for codes with long builds; without one, `compile.sh` builds each candidate from scratch in the tree. The evolutionary search (`-A` evolutionary) therefore evaluates its candidates in sequence, each one after the candidate it differs least from. Nothing is copied per candidate, and the tree stays after the search. The reference configuration (no suggestions applied) is compiled and run in the same tree, never in the project itself: a build in the project would rewrite its outputs, which count in the fingerprints of the project's builds, and the hotspot and profiling builds would be reported stale ("sources changed") after every search.

`--no-kept-build-trees` (in the GUI: *Autotuning* → *Advanced* → *Build trees*) restores the former behaviour: every candidate, and the reference, in a copy of the project of its own, deleted after its run. `--skip-cleanup`, which keeps the code of every candidate, implies it, and the `hd` candidates of the refinement always get copies of their own (two of them are compared). The summary names the tree the best configuration was measured in; it holds the last candidate, so apply the selected suggestions to get the best one.

### Parallel builds
`--local-workers N` (in the GUI: *Autotuning* → *Execution* → *Parallel builds*, while *This computer* is selected) builds up to N candidates of a stage at the same time. The runs are never parallel: the tuner builds N candidates, then runs them one after the other while nothing else is built, and then builds the next ones. It helps where a stage has several jobs, i.e. with `-A 0`, `-A 3` and `--compile-only`; the other algorithms try one candidate after the other.

- Every parallel build has a build tree of its own (`<configuration>_par_w1`, ...), which is reused for the next candidates and deleted when the tuner ends. After `kill -9`, they stay in `<project>_discopop_builds/`; the next run with parallel builds uses and deletes them, and `discopop_project_manager --delete-builds all` deletes them with all other builds.
- N compilations need the memory of N compilations. A compiler that is killed because the memory is used up counts as a candidate that does not build, so choose N such that they fit. If `compile.sh` already uses all cores (`make -j`), there is little to gain.
- The default is 1. With `--no-kept-build-trees` or `--skip-cleanup`, the evolutionary search used to compile its population in parallel by itself; it needs this option for that now.

## Slurm
With `--executor slurm`, the candidates of a stage are built and run as jobs of a [Slurm](https://slurm.schedmd.com/) cluster, several at a time on different nodes. The stages, the search and the results are the same as on one computer:

```text
discopop_auto_tuner -c large -A 0 -t 32 --executor slurm --slurm-options="-p partition -t 1:00:00"
```

- **Only the runs reserve nodes.** Every stage submits up to two job arrays. The first one builds the candidates and shares its nodes with other jobs (with as many CPUs as the cluster gives by default, usually one; for parallel builds, set `--cpus-per-task` for the build jobs, which `make -j $(nproc)` then uses). The second one is submitted right after the first and depends on it (`--dependency=afterany:…`), so that the runs follow the builds by themselves; it runs the candidates that were built, each Slurm job alone on a node (`--exclusive`, with all of its memory unless the options contain `--mem`). `--compile-only` never reserves a node.
- **Dependency.** The Slurm jobs of the runs are divided before it is known which candidates can be built; those that cannot are skipped, and a Slurm job without any ends at once. If no candidate was built, the tuner cancels the runs. If Slurm refuses the second array, e.g. because of a limit on submitted jobs, the runs are submitted when the builds have ended. A `--dependency` of your header or options applies to the builds, on which the runs then depend. On most clusters, waiting for a dependency does not count as waiting time for the priority, so the runs do not start sooner than if they were submitted later.
- **Packages.** A Slurm job gets a fixed list of candidates and works on them one after the other, so nothing disturbs a timed run. It ends when they are done: no node is held without work, and no job needs several nodes. Either the number of Slurm jobs per stage is limited (`--max-packages`, 4 by default; they get longer with the stage) or the number of candidates per Slurm job (`--jobs-per-package`; there are more of them with a larger stage). The time limit has to suffice for all candidates of a Slurm job.
- **Job file.** What the cluster asks for (account, partition, time limit, modules, the place of the output) goes into the [header of the job files](#header-of-the-job-files).
- **Which searches profit.** Those with several candidates per stage: `-A 0`, `-A 3` and `--compile-only`. The others wait in the queue for every candidate; it is faster to submit the whole tuner as one Slurm job, `sbatch --nodes=1 --exclusive -t 8:00:00 --wrap "discopop_auto_tuner -c large -A 6"`. The tuner says so. `--time-budget` only works this way.
- **Builds.** As a built candidate waits for its run, each one is built in a copy of the project of its own, which is deleted after the run: up to one copy per candidate of the stage exists at a time. If builds are short, or much faster with [`compile_incremental.sh`](Project_manager.md#builds), or the disk space does not suffice for the copies, `--no-shared-builds` is the better choice: it builds each candidate right before its run on the exclusive node, one after the other in the same build tree, and waits in the queue only once per stage.
- **Requirements.** `sbatch`, `squeue`, `scancel` and `sinfo` work where the tuner is started, and the directory containing the project, DiscoPoP and its Python environment are on a file system the nodes share. The nodes should be of one type (a partition, or `--constraint`), as the run times are compared; the tuner warns about different CPUs, and if there are fewer CPUs than threads (`-t`, whose default is derived from the computer the tuner is started on).
- **Failures.** Candidates without a result, because a node failed or a limit was exceeded, are submitted once more. If they have none then either, they count as not measured, and the logs of the Slurm jobs stay in `.discopop/project/builds/slurm/`.
- **Ctrl-C** cancels the Slurm jobs (the runs before the builds) and ends the search; as on one computer, the best combination so far is then measured once more, which waits in the queue again. A second Ctrl-C skips that and reports the measurement of the search, and so does closing the GUI with *End the Search*. If the tuner is ended in another way, the submitted Slurm jobs go on, and the runs still follow their builds: [resume](#resuming-a-search) or discard the search. Only if the tuner is killed (`kill -9`) in the moment it submits a job, it does not know this job later.
- The tuner only submits and waits, so it can be started on a login node. `host` in `execution_results.json` names the node of each measurement.

In the GUI, choose *Autotuning* → *Execution* → *Run on: Slurm*, which is available if Slurm was found to be accessible.

### Header of the job files
The header consists of ordinary lines of a Slurm job file: `#SBATCH` options and commands that prepare the environment. DiscoPoP adds its own options and the program to start.

```bash
#SBATCH --account=p0012345
#SBATCH --partition=standard
#SBATCH --time=02:00:00
#SBATCH --output=logs/%x_%A_%a.out

module load gcc
```

It is written for the *measurement jobs*. The *build jobs* get the same header without what claims a whole node (`--exclusive`, `--cpus-per-task`, `--ntasks`, `--ntasks-per-node`, `--mem=0`), as they share their nodes; a second file holds what differs for them, for example another partition: its lines are added, and an option in it replaces the same one of the header.

| Files | Used for |
|---|---|
| `.discopop/project/slurm/header.sh`, `header_build.sh` | this project |
| `~/.discopop_config/slurm/header.sh`, `header_build.sh` | your default, for projects without a header of their own |
| `--slurm-header FILE`, `--slurm-build-header FILE` | one run |

In the GUI, *Autotuning* → *Execution* → *Job file header* → **Edit…** edits them with a preview of both job files. **Check with Slurm** asks `sbatch --test-only` whether they would be accepted; depending on the cluster, a time limit above the one of the partition is not noticed. On the command line, `--executor slurm --print-slurm-job` prints them without submitting anything.

![The header with the resulting job files of the measurement and the build jobs](../assets/screenshots/gui_slurm_header.svg)

- **Priority**, strongest first: what the tuner relies on (`--array`, `--nodes=1`, `--exclusive` for the measurement jobs, `--no-requeue`), `--slurm-options` / `--slurm-build-options`, the header, the defaults of the tuner (`--job-name`, `--output`, `--mem=0` for measurement jobs). A header with `--array`, several nodes or `--exclusive=user` is refused.
- **Output.** A relative path in `--output` or `--error` is below `.discopop/project/builds/slurm`, and `~` is your home directory; missing folders are created. Use `%A` and `%a` (or `%j`) in the name, otherwise the Slurm jobs overwrite each other's output. Without `--output`, the output is deleted with the other files of a run that succeeded.
- **Commands** run once per Slurm job, before its candidates are built or run. Add `-l` in a first line `#!/bin/bash -l` if `module` is only available in a login shell.

## Cluster via SSH
With `--executor cluster`, the search runs on your computer, and a cluster you reach via SSH builds and runs the candidates with Slurm. Only this way, tools that ask an LLM (patch repair, blocker resolution) can be used for a cluster whose login nodes do not allow such connections: they and all results stay on your computer.

```text
discopop_cluster add lab --host user@login.example.org --directory /work/user/discopop
discopop_cluster login lab                 # ssh asks for password, key or second factor
discopop_cluster check lab --submit        # tests everything, including a small Slurm job
discopop_auto_tuner -c large -A 0 -t 32 --executor cluster --cluster lab
```

In the GUI, choose *Autotuning* → *Execution* → *Run on: Cluster (SSH)*. *Settings* → *Clusters…* describes and checks clusters. **Log in** opens a terminal in which `ssh` asks for your password or code; DiscoPoP does not see them. If no terminal is found, enter `discopop_cluster login lab` in one yourself: the GUI notices the connection. The number of threads has to be given, and the first transfer of a project is confirmed. If the connection is lost during a search, a banner with **Log in** appears. The *Report* stage shows the times of one machine at a time (*Measured on*), as does `discopop_project_manager --report --report-cluster lab`.

- **Requirements.** On the cluster: Slurm, `rsync`, Python 3.11 or newer (`--python`, `--setup "module load python"`), access to PyPI from the login node, the compilers of the project, and a directory that is visible on the nodes, which the home directory not always is. DiscoPoP does not need to be installed there: the small part that runs on the nodes is copied. The project is profiled on your computer as usual.
- **One login.** All requests share one connection, so a second factor is asked for once. DiscoPoP neither sees nor stores what you enter.
- **Lost connection.** The search pauses and tells you to log in again (`discopop_cluster login lab`, in another terminal); submitted Slurm jobs go on, and their results are collected afterwards. After a restart of your computer, [resume](#resuming-a-search) the search. Until then, `discopop_cluster sync` and `clean` refuse to change the project on this cluster.
- **What is transferred.** The files of the project, also those git ignores, as they may be inputs; the first time, the tuner shows their size and asks. Later, only changes are sent. Large inputs can stay out with [`copy_exclude.json`](Project_manager.md#builds). Of `.discopop`, only the patches, the configurations and the settings of the builds are sent, but no profiling data, transcripts or LLM settings. Scripts must not contain paths of your computer (use `$DP_PROJECT_ROOT_DIR`); the tuner names those that do.
- **Compiler.** If it differs on the cluster, put a `par_settings.json` and `seq_settings.json` into `.discopop/project/clusters/<name>/`: they replace those of the project there.
- **Job file header.** `~/.discopop_config/clusters/<name>/header.sh` and `header_build.sh`, see [Header of the job files](#header-of-the-job-files); `~` is the home directory on the cluster.
- **Copies.** Everything is below `<directory>/<project>-<id>`. Several Slurm jobs never work in the same copy, as described for [Slurm](#slurm); for large projects, consider `--no-shared-builds`. A program that writes to a fixed path outside the project must not be run several times at once.
- **Clean-up.** The copy of the project and the build trees are kept, so that the next search sends only changes and, with `--no-shared-builds`, continues the builds (by default, every candidate is built in a copy of its own, which is always deleted). `discopop_cluster add` / `change --cleanup keep-project` or `all` deletes more after every search, and `discopop_cluster clean lab` everything of the project in the current directory.
- **Failures.** If candidates have no result, the logs of the Slurm jobs are copied to `.discopop/project/builds/slurm/` on your computer.
- **Results.** Times of the cluster are stored in `.discopop/project/clusters/<name>/execution_results.json`, apart from those of your computer, with which they cannot be compared. The result of the tuner names the cluster as `machine`.
- **Restrictions.** `-t` has to be given, as the nodes differ from your computer. `-s` measures the selection without refining it. `--time-budget`, `--local-workers` and `--skip-cleanup` cannot be used. Searches that try one candidate after the other wait in the queue for each; use `-A 0` or `-A 3`.

## What the copies contain
Every candidate is compiled in a copy of the project. Like the builds of the project manager, the copies leave out configured build directories (CMake, meson, autotools out of source) and the paths of `.discopop/project/copy_exclude.json`, see [What a copy leaves out](Project_manager.md#builds); the compile script has to configure its build directory itself. Of the project's `.discopop`, the profiling data (`profiler`) and the pattern detection results (`explorer`) are not copied.

## Suggestions outside of the project
The tuner works in several copies of the project at once, which do not isolate files outside of the project directory. Suggestions that patch such files are therefore not part of the search space; the tuner logs which suggestions it skips and the files concerned. They can only be applied manually (see [Patch applicator](Patch_applicator.md#files-outside-of-the-project)).

## Invocation from the GUI
The *Autotuning* tab of the [GUI](GUI.md) runs the tuner and shows a live plot of the measurements.

## Note
For the available run-time arguments, see the table above or the help string of the tool.
```text
discopop_auto_tuner --help
```
