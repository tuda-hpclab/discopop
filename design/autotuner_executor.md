<!--
 /*
 * This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
 *
 * Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
 *
 * This software may be modified and distributed under the terms of
 * the 3-Clause BSD License. See the LICENSE file in the package base
 * directory for details.
 *
 */
 -->

# Stages and jobs: an executor for the autotuner

Status: implemented (branch `feat/autotuner/executor`, off `master` e61985d39); `slurm.py` and `slurm_executor.py` were
tested with a Slurm 24.11 of one machine with three nodes, not yet on a real cluster. `duration` was not needed;
`JobStatus` became the flags `budget_exhausted` and `stopped_slow` of `JobResult`. The `Pool` in which
`-A 3` compiled copies (`--no-kept-build-trees`, `--skip-cleanup`) is replaced by `--local-workers`, which is off by
default.

Goal: the search algorithms say *what* has to be measured and what may be measured independently; an executor decides
*where and when*. `-A 0` is the first user, but the interface must carry every algorithm without a special case.

Requirements:

1. The tuner runs on a regular PC as well as on a cluster. Slurm is optional and never needed for the local execution.
2. Both cases use the same stages. They differ only in how a job is executed: directly, or in a
   package submitted to Slurm.
3. Everything can be used from the command line without the GUI, on a PC and on a cluster. The GUI only starts
   `discopop_auto_tuner` and displays its events; it holds no logic of the search or the execution.
4. The GUI shows the graph of the stages with the states of their jobs, and extends it when a stage is entered.

## 1. Today

- Every algorithm repeats the same sequence per candidate: `create_copy`, `apply_suggestions`, `execute`,
  `deleteFolder`, append a 7-tuple to `debug_stats` (`optimization/*.py`, and three times in `Autotuner.run`).
- Everything runs one after the other in the tuner's process. The exception is the `Pool` in which the evolutionary
  search compiles candidates that have copies of their own.
- The `par` candidates share one kept build tree, held under `build_lock` for build + run.

## 2. Model

- A **job** is one candidate: apply, build, run, validate, clean up. It depends on no other job of its stage.
- A **stage** is a list of jobs without an order among them. Its end is a barrier.
- **Lock-step** is a sequence of stages: the algorithm is ordinary Python that creates the next stage from the results
  of the last one.

There is deliberately no graph of stages declared up front: from `-A 1` on, the next candidates depend on measured
results, so a static plan could express only `-A 0`.

A job is not split into a build and a run stage. The binary lives in the build tree in which it was compiled,
incremental builds need that tree again, and with `-march=native` it has to be built on the node type that runs it.

## 3. Interface

One module, `EmpiricalAutotuning/executor.py`. Jobs and results are plain data (JSON), so they can cross processes and
hosts; `CodeConfiguration` stays where the job runs.

```python
class JobKind(str, Enum):
    COMPILE = "compile"  # build only
    CHECK = "check"      # build, run, validate; the time does not matter
    MEASURE = "measure"  # as CHECK, but timed: needs a machine of its own


@dataclass(frozen=True)
class Job:
    suggestions: Tuple[SUGGESTION_ID, ...]
    kind: JobKind
    configuration: str                    # differs from -c for --correctness-config
    settings: str = "par_settings.json"
    timeout: Optional[float] = None       # per execution, never for the build (as today)
    slow_cap: Optional[float] = None
    repetitions: int = 1
    keep_tree: bool = False               # the caller reads the tree and releases it (section 5, -s)


class JobStatus(str, Enum):
    DONE = "done"            # there is a verdict, also "does not build" or "not applied"
    SLOW = "slow"            # stopped by slow_cap: the runtime is a lower bound
    BUDGET = "budget"        # stopped by the deadline, or not started because of it: no verdict
    LOST = "lost"            # node failed or Slurm time limit: no verdict


@dataclass(frozen=True)
class JobResult:
    job: Job
    status: JobStatus
    execution: Optional[ExecutionResult]  # None for LOST and for jobs that never started
    root_path: str = ""
    host: str = ""
    duration: float = 0.0                 # of the whole job; -A 7 estimates its budget from it

    @property
    def valid(self) -> bool: ...          # the check every algorithm spells out today
    def stat_entry(self) -> DebugStatEntry: ...


@dataclass(frozen=True)
class Stage:
    name: str                             # shown in the progress bar
    jobs: Sequence[Job]
    deadline: Optional[float] = None      # --time-budget; absolute (time.time())


class Executor(ABC):
    def run(self, stage: Stage, on_result: Callable[[JobResult], None] = ...) -> List[JobResult]:
        """Run all jobs, return when the last one ended. The results are in the order of the jobs.

        The same for every backend: numbers the stage, reports it and the states of its jobs (section 7)."""

    @abstractmethod
    def _run_jobs(self, stage: Stage, on_state: ..., on_result: ...) -> List[JobResult]:
        """The only part a backend implements."""

    def release(self, result: JobResult) -> None: ...   # delete a kept tree
    def close(self) -> None: ...
```

Guarantees:

- `on_result` is called in the tuner's process, one call at a time, in the order in which jobs *finish* (progress,
  `debug_stats`). The returned list is in the order of the *jobs*, so decisions do not depend on the scheduling.
- `MEASURE` jobs never share a machine with another job. `COMPILE` and `CHECK` jobs may.
- Ctrl-C cancels the running jobs and raises `KeyboardInterrupt`; what finished has gone through `on_result`.
- `LOST` jobs are retried once. A job that is still `LOST` is reported and never counts as a failure
  of the candidate.
- Limits start when a job starts, not when it is queued.

The body of a job exists once and is used by every backend:

```python
def run_job(arguments: AutotunerArguments, job: Job, copy_id: int, slot: int, time_left: Optional[float]) -> JobResult:
    arguments = replace(arguments, configuration=job.configuration, compile_only=job.kind == JobKind.COMPILE,
                        execution_repetitions=job.repetitions)
    project = CodeConfiguration(arguments.project_path, arguments.dot_dp_path, job.settings)
    candidate = project.create_copy(arguments, job.settings, lambda: copy_id, slot)
    try:
        candidate.apply_suggestions(arguments, list(job.suggestions))
        candidate.execute(arguments, job.timeout, arguments.thread_count, deadline=..., slow_cap=job.slow_cap)
        return ...   # budget_exhausted / stopped_slow become the status
    finally:
        if not (job.keep_tree or arguments.skip_cleanup):
            candidate.deleteFolder()
```

Parallel jobs are processes, not threads: applying patches in a copy changes the working directory of the process.

## 4. `-A 0`

The selection of the suggestions stays as it is. The loop (about 45 lines) becomes one stage:

```python
jobs = [measure_job(arguments, [suggestion], timeout_after) for suggestion in configuration]
try:
    executor.run(Stage("Measuring suggestions", jobs), on_result=lambda result: record(result, debug_stats))
except KeyboardInterrupt:
    logger.info("Manually stopped search for valid suggestions.")
show_info_stats(debug_stats, logger)
```

`measure_job` (a `COMPILE` job with `--compile-only`) and `record` (appends `stat_entry()`; a `LOST` job is only
logged) are shared by all algorithms. The signature changes in one place: `executor` replaces
`get_unique_configuration_id`.

With N packages running at a time this takes about `ceil(jobs / N)` rounds instead of `jobs`.

## 5. The other algorithms

| Algorithm | Stages |
|---|---|
| `-A 0` | one stage with all jobs |
| `-A 1` linear, `-A 4` greedy, `-A 6` hotspot-guided | one job per stage, as every candidate depends on the last result |
| `-A 3` evolutionary | one stage per generation (chromosomes not in the cache, in `nearest_neighbour_order`); replaces its own `Pool` |
| `-A 5` coordinate descent | one job per stage; all flips of a round as one stage would be a different search |
| `-A 7` ceiling-guided | stages of one `COMPILE`, `CHECK` (`--correctness-config`) or `MEASURE` job (`slow_cap`, `deadline`); `BUDGET` raises `BudgetExhausted`, `SLOW` raises `StoppedSlow`. Later: both halves of a bisection as one stage |
| `-s` | one `MEASURE` job; the refinement is a stage of two `hd` jobs with `keep_tree` (baseline and selection), then `hotspot_comparator` on both trees, `release`, one `MEASURE` job |
| `Autotuner.run` | the reference is a stage of one job, and so is the final re-run of the best candidate |

Algorithms with one job per stage gain no speed, but can run on a cluster node, and lose their copy of the
create / apply / execute / delete sequence.

The reference has to go through the executor: `timeout_after` and every speedup are relative to it, so it must be
measured on the same kind of machine as the candidates.

## 6. Backends

| | regular PC | cluster |
|---|---|---|
| option | `--executor local` (default) | `--executor slurm` |
| stages, algorithms, events, results | the same | the same |
| a job is executed | directly, by `run_job` in the tuner's process | by `run_job` in a package on a node |
| needs | nothing new | `sbatch`, `squeue`, `scancel`, a shared file system |

The backend is chosen explicitly, not by looking for Slurm: a tuner started on a login node must not change where it
runs because Slurm is installed. `--executor slurm` without `sbatch` ends with an error before anything is compiled.
The Slurm backend is a module of its own, imported only when it is chosen.

**`LocalExecutor`**. Runs the jobs one after the other in the order given: today's behaviour. `--local-workers
N` builds the candidates of a stage in N processes (`build_workers.py`), each in the build tree of its slot. A process
only builds: a `MEASURE` job is handed to it as a `COMPILE` job, and when every process holds a built candidate, the
tuner runs these one after the other (`ensure_build` finds the build current), so nothing is built during a run and no
process has to wait for a permission. The processes have process groups of their own: an interrupt of the tuner is
passed on to them and their scripts once, and they end if the tuner is gone. The jobs of a process that died are
executed by the tuner.

**`SlurmExecutor`**. Only a timed run needs a node for itself; a build can share it. Every stage is therefore up to
two Slurm **job arrays**, the second submitted when the first has ended:

```
sbatch <slurm options> <build options> --parsable --array=0-<packages - 1>[%<max_parallel>] --nodes=1 --no-requeue package.sh
sbatch <slurm options> --parsable --array=... --nodes=1 --exclusive --no-requeue package.sh
```

Every task of an array is a **package** of jobs of the autotuner, which it executes one after the other. The second
array only holds the jobs that were built, so a candidate that does not compile never reserves a node. As a built
candidate waits for its run, it is built in a copy of the project (one per candidate of the stage at a time) and not in
the kept tree of the package. `--no-shared-builds` does both in one array of exclusive nodes, with the kept trees: one
wait in the queue per stage and incremental builds, but nodes reserved during the builds. Jobs of the kind `COMPILE`
use the kept trees and never an exclusive node. A `CHECK` runs exclusively, as its timeout stems from a timed run.

*Job file.* `package.sh` starts with the options above, the defaults and the user's header (`slurm_header.py`): the lines
of a job file for the measurement jobs, plus those that differ for the build jobs, which never inherit what claims a whole node
(`--exclusive`, numbers of CPUs and tasks, `--mem=0`).
It is text and no form, as clusters differ too much. It is stored in files, which the command line and the GUI share:
for the project, or as the user's default, which a header of the project replaces completely. The defaults are in the
file and not on the command line, where they would win over the header. Relative paths of the output are below
`.discopop/project/builds/slurm`: a new file in the project itself would make its builds out of date, and the rest of
`.discopop` is copied for the candidates.

The user decides how a stage is divided, by one of two options that exclude each other:

- `--max-packages M` (default, 4): at most M Slurm jobs per stage, `packages = min(M, jobs)`. The jobs are divided
  evenly, so the packages grow with the stage. Limits the number of Slurm jobs.
- `--jobs-per-package N`: N jobs per Slurm job, `packages = ceil(jobs / N)`. The number of Slurm jobs grows with the
  stage. Limits the length of a Slurm job, and balances different run times better. `--max-parallel P` (default 4,
  0: no limit; only with this option) limits how many of them run at the same time.

| Jobs in the stage | `--max-packages 4` | `--jobs-per-package 4` |
|---|---|---|
| 1 | 1 package | 1 package |
| 6 | 4 packages (2 + 2 + 1 + 1) | 2 packages (4 + 2) |
| 20 | 4 packages of 5 | 5 packages of 4 |
| 100 | 4 packages of 25 | 25 packages of 4 |

The time limit (`-t`) has to cover a whole package, so with `--max-packages` it depends on the size of the stage. The
tuner prints the number of packages and their largest size when it submits a stage.

- Slurm does the distribution: it starts a package when a node is free, never needs several nodes at once, and starts
  the next one when a package ends if their number is limited (`%<max_parallel>`).
- A package ends when its jobs are done, so no node is ever held without work.
- The barrier of the stage is the end of the array (`squeue`).

*Exchange.* In `.discopop/project/builds/slurm`, which no copy of the project contains. The tuner writes the packages
(`<run>/stage_<n>_<phase>/package_<i>`, pickled) before it submits the array. A
package writes the state and the result of each job to a file of its own (temporary file and `os.replace`), which the
tuner polls for the progress. Nothing is locked, and nothing is sent to a running package.

*Failures.* A job without a result when the array has ended is `LOST` (node failure, time limit of the Slurm job);
these jobs are submitted once more as a new array. Results a package wrote before it was killed count. As file systems
may show new files late, the tuner waits a bit more than a minute (directory listings are cached that long on NFS) before it calls a job lost.

*Cancelling.* Ctrl-C and errors of the tuner cancel the array (`scancel <id>`); the tuner waits for its end
and deletes what it left behind. If the tuner itself is killed, the
packages of the current stage still run to their end; no further stage is submitted.

*Algorithms with one job per stage* (`-A 1`, `4`, `5`, `6`, `7`) would wait in the queue for every candidate. The
better way needs no Slurm executor at all: the whole tuner as one Slurm job with the local executor. It waits once,
and its node is always busy. The tuner says so if `--executor slurm` is chosen for one of them.

*Requirements.*

- The project's parent directory (it holds the copies and build trees) and the DiscoPoP installation are on a file
  system shared by the nodes.
- All packages run on the same type of node (`--constraint` or a partition in the Slurm options), as the reference and
  the candidates may be measured on different nodes; the tuner warns if the CPU models differ.
- The tuner only submits and waits. It runs on the login node or, where long processes are not allowed there, in a
  small job with one core (submitting from inside a job has to be allowed then).
- Stages with a deadline (`--time-budget`, `-A 7`) are refused at first: the budget would run while packages are
  queued. The local executor in one Slurm job covers this case.
- Not covered at first: an `execute.sh` that starts `srun` / `mpirun` itself.

No Slurm library is needed.

### Command line

```
# regular PC, as today
discopop_auto_tuner -c large -A 0

# cluster, independent candidates: at most 4 Slurm jobs per stage
discopop_auto_tuner -c large -A 0 --executor slurm --max-packages 4 --slurm-options "-p <partition> -t 2:00:00"

# cluster, independent candidates: 4 candidates per Slurm job
discopop_auto_tuner -c large -A 0 --executor slurm --jobs-per-package 4 --slurm-options "-p <partition> -t 0:30:00"

# cluster, one candidate after the other: the whole tuner as one Slurm job
sbatch --nodes=1 --exclusive -t 8:00:00 --wrap "discopop_auto_tuner -c large -A 7 --time-budget 25000"
```

- The existing options and result files stay as they are. New are `--executor` and, for Slurm only, `--max-packages` or
  `--jobs-per-package` (both together are an error), `--max-parallel`, `--slurm-options`, `--slurm-build-options`
  (passed on to `sbatch`; `--nodes=1 --exclusive` and the array are set by the tuner) and `--no-shared-builds`.
- The console shows the stages as text: a line when a stage is entered (number, name, number of jobs), the progress
  bar of its jobs as today, and a summary at its end (`5 jobs: 3 valid, 1 invalid, 1 failed, 0:42`). In a log file
  (`sbatch`), where there is no progress bar, every finished job gets a line instead. A stage with one job gets a
  single line, when the job has ended.
- Ctrl-C ends the search with the best result so far, as today.
- A run from the command line writes the same `progress.jsonl`, so the GUI can show its stage graph afterwards.

## 7. The stage graph in the GUI

### Events
The tuner already reports its search through `@@AT_PROGRESS` lines and `auto_tuner/progress.jsonl`, which the
Autotuning panel reads live and again when a finished run is opened. The graph uses the same channel, so it needs no
new connection and also works for a run on a cluster and for old runs. `Executor.run` emits three new events:

| Event | When | Content |
|---|---|---|
| `stage_started` | a stage is entered | `stage` (number), `name`, `jobs`: id, kind, suggestions, configuration, settings |
| `job_state` | a job changes its state | `stage`, `job`, `state`, `host`, `t`; at the end also `runtime`, `speedup`, `return_code` |
| `stage_finished` | the barrier is reached, or the stage was cancelled | `stage`, `t`, `cancelled` |

States of a job:

- waiting: `queued` (its package has not started, or an earlier job of the package is running)
- active: `preparing` (copy, patches), `building`, `running`, `validating`. `CodeConfiguration` reports these through
  an optional callback; a package writes them to the state file of the job.
- ended: `valid`, `built` (`COMPILE` jobs), `invalid` (validation), `failed` (build or run, told apart by
  `compilation_failed`), `not_applied`, `slow`,
  `budget`, `lost`, `cancelled`

The existing events stay as they are. `ProgressModel.ingest` skips events it does not know, so the Tk GUI, which is
frozen, keeps working without the graph.

### View
The right side of the Autotuning panel gets two tabs below the tiles: **Speedup** (today's plot) and **Stages**.

```
 1 Reference      2 Measuring suggestions        3 Best candidate
 +----------+     +-------------------------+    +----------+
 | [valid]  | --> | [valid] [invalid] [run] | -->| [queued] |
 +----------+     | [build] [queued] ...    |    +----------+
   1 / 1          +-------------------------+      0 / 1
                    2 / 5   0:42
```

- Every stage is a box: number, name, finished / all jobs, duration. The arrow to the next one is the barrier. As the
  stages are a chain, the layout is simple, and no graph library is needed.
- Every job is a tile, colored by its state (`mode_style.STATUS_COLORS`, extended by the new states) and marked with a
  symbol, so that the color is not the only difference. It shows the suggestion ids and, when finished, the speedup.
- The jobs of a large stage (`-A 0` with hundreds of suggestions) wrap into a grid.
- A new box appears with `stage_started`. The view follows the current stage unless the user scrolled back; a button
  *Follow* turns that on again.
- `-A 1`, `4`, `5`, `6` and `7` create long chains of stages with one job. Consecutive ones of the same name share a
  box: a tile per stage, column by column, with an arrow from each tile to the next, so that a chain cannot be confused
  with the independent jobs of a stage. It grows to the right, and its tiles keep their places.
- With Slurm, the box also says how many packages run and wait (event `packages`).
- Clicking a job shows its details: suggestions, configuration, host, times, return code, why it failed. The job with
  the final result is outlined.
- Only stages that were entered are shown. Later ones do not exist yet, as the algorithm decides on them.

### Code
- `plots/stage_graph.py`: `StageGraphModel` (`ingest`, `from_events`, like `ProgressModel`) and the layout; imports no
  GUI toolkit, tested with event lists. A run that ended without `stage_finished` (killed) shows its active and
  waiting jobs as `cancelled`.
- `qt_gui/stage_graph_view.py`: a `QGraphicsView` that draws the model and changes only the items an event concerns.
  Not matplotlib: the speedup plot is redrawn completely for every event, and a stage creates several per job.
- `AutotuningPanel._on_progress` and `_load_progress_from_file` give the events to both models.

### Choosing the execution
The settings get a toggle **Run on**: *This computer* (default) or *Slurm cluster*. It applies to all stages of a run.

- *Slurm cluster* can only be selected if Slurm is set up and accessible: `sbatch`, `squeue` and `scancel` are found
  and `sinfo` (short timeout, on a background thread) reports at least one partition. Otherwise it is disabled and its
  tooltip names what is missing. An installed `sbatch` without a reachable controller therefore does not count.
- If Slurm was found, a hint tells the user so and points to the toggle; the selection itself is never changed
  automatically. The hint disappears once *Slurm cluster* is selected.
- For Slurm, there are fields for the options above; the two ways to divide a stage are radio buttons. The header of the job files
  has a dialog with a preview of both job files and a check (`sbatch --test-only`).
- A stored selection of Slurm falls back to *This computer*, with a notice, on a machine without it.

The check is a function without a GUI import (`slurm_status()`, next to the executor), so the command line uses the
same one: `--executor slurm` ends with its reason, and a local run on a machine with Slurm prints the hint as one line.

The GUI starts the same command as a user would, and *Stop* sends the same signal as Ctrl-C, on which the tuner cancels
its array. The toggle comes with the Slurm executor (step 5), so that it never offers something that does not work.

## 8. What has to change below the executor

1. **Build trees: a slot per package.** `BuildKey` gets `slot: int = 0`. It is part of `build_id` if not 0 (`_w<n>`),
   and is kept by `tree_key`, `key_of` and the manifest. Slot 0 is today's tree, so nothing changes locally; package
   `i` of a stage uses slot `i + 1` (the processes of `--local-workers` use the slots from 0). The packages of a stage have different slots and stages do not overlap, so no
   two nodes use a tree at the same time and no lock has to work across nodes. The first build of a package is a full
   one, the others are incremental. The trees of the first slots (as many as packages may run at a
   time) stay for the next stage, the others are deleted at the end of their package, so at most about twice as many
   trees exist as packages run at a time. `close()` deletes all of
   them. This revisits decision 7 of `incremental_builds.md` (one `par` slot, no slot pool), which assumed one
   machine.
   Places that rebuild a key by hand and would lose the slot: `CodeConfiguration.apply_suggestions`, `tree_key`,
   `key_of`.
2. **`execution_results.json`.** Every script run (also the builds) rewrites this file under a `FileLock`. Whether
   such a lock works across hosts depends on the file system and its mount options. Therefore `ProjectManagerArguments`
   gets an optional path for the records: a package collects them in its exchange directory, the tuner merges them
   with `_store_execution_result`. This one field covers all calls of `execute_configuration`.
3. **Copy ids.** `configuration_counter` is a global of one process; the executor hands out the ids with the jobs.
4. **Best configuration.** `Autotuner.run` and `CeilingOutcome` keep a `CodeConfiguration` for the report. They need
   its `root_path` and `execution_result` and whether it was a kept tree, which `JobResult` can provide.

The build manifests need no change: the slot makes their file names unique. The locks of a slot are only contended by
its package, but a GUI on another host that builds or deletes the same tree is not reliably locked out; the slots above
0 are therefore marked as such in the table of builds.

## 9. Limits of the model

- **Stragglers.** A stage waits for its slowest job. The per-candidate timeout bounds this to about 2x the reference
  per repetition, plus the build and the validation.
- **Several independent chains** (for example `-A 6` descending into separate regions at once) have to be zipped into
  common stages. If that wastes too much time, `submit(job)` can be added below `run`; no algorithm needs it now.
- **Queue.** Every stage waits in the queue: with `-A 0` the reference, the candidates and the final re-run, with
  `-A 3` every generation.
- **Noise.** Measurements from different nodes scatter more than those of one node. `host` is stored with every
  measurement, and a stage could measure the reference on every node to detect a slow one (follow-up).

## 10. Steps

1. `Job` / `JobResult` / `Stage`, `run_job`, `LocalExecutor` with the new events; reference, final re-run and `-A 0`
   use them, and the console output of the stages. Same `measurements.json` and same existing events as
   before, checked against the current tests.
2. The stage graph in the GUI: model, view, tab. From here on it shows `-A 0` on a regular PC.
3. `-A 1`, `-A 4`, `-A 5`, `-A 6`, `-s`, then `-A 3` and `-A 7`. Tests of the algorithms can use an executor that
   returns prepared results instead of building anything.
4. Build tree slots and `--local-workers` (tests the parallel part without a cluster; `-A 0` and `-A 3` profit at once).
5. Records of the packages, `SlurmExecutor` and *Run on* in the GUI; tested with fake `sbatch` / `squeue` / `scancel` that use local processes,
   then on a real cluster. The same search has to give the same stages and jobs with both executors.

Steps 1 to 3 are useful without a cluster and do not depend on the decisions below.

## 11. Decisions needed

None.

Decided (user, 2026-12-22): `--max-packages 4`, `--max-parallel 4` with `--jobs-per-package`; only timed runs reserve
nodes, builds share them; a build tree per package that later packages reuse; no fixed allocation for the whole run; the number of Slurm jobs follows the work of the
stage; never several nodes at once; fixed packages of jobs instead of workers that ask for work;
the size or the number of the packages is configurable, one excludes the other; the GUI hints at a Slurm that was
found and lets the user choose with a toggle, which is only active if Slurm is set up and accessible.
