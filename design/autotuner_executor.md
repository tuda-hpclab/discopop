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

Status: design sketch, nothing is implemented. Branch `design/autotuner_executor` (off `master` e61985d39).

Goal: the search algorithms say *what* has to be measured and what may be measured independently; an executor decides
*where and when*. `-A 0` is the first user, but the interface must carry every algorithm without a special case.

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

A job is not split into a build and a run stage. The binary lives in the build tree of the worker that compiled it,
incremental builds need that tree again, and with `-march=native` it has to be built on the node type that runs it.

## 3. Interface

One module, `EmpiricalAutotuning/executor.py`. Jobs and results are plain data (JSON), so they can cross processes and
hosts; `CodeConfiguration` stays inside the worker.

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
    LOST = "lost"            # worker or node failed: no verdict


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
    deadline: Optional[float] = None      # --time-budget; absolute, clock of the tuner


class Executor(ABC):
    @abstractmethod
    def run(self, stage: Stage, on_result: Callable[[JobResult], None] = ...) -> List[JobResult]:
        """Run all jobs, return when the last one ended. The results are in the order of the jobs."""

    def release(self, result: JobResult) -> None: ...   # delete a kept tree
    def close(self) -> None: ...
```

Guarantees:

- `on_result` is called in the tuner's process, one call at a time, in the order in which jobs *finish* (progress,
  `debug_stats`). The returned list is in the order of the *jobs*, so decisions do not depend on the scheduling.
- `MEASURE` jobs never share a machine with another job. `COMPILE` and `CHECK` jobs may.
- Ctrl-C cancels the running jobs and raises `KeyboardInterrupt`; what finished has gone through `on_result`.
- `LOST` jobs are retried once on another worker. A job that is still `LOST` is reported and never counts as a failure
  of the candidate.
- Limits start when a job starts, not when it is queued. A deadline is handed to a worker as the seconds left, so the
  clocks of the hosts need not agree.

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

Workers are processes, not threads: applying patches in a copy changes the working directory of the process.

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

With N nodes this takes about `ceil(jobs / N)` rounds instead of `jobs`; the first build of every worker is a full one.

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

**`LocalExecutor`** (default). Runs the jobs one after the other in the tuner's process, in the order given: today's
behaviour. Later `--local-workers N` runs `COMPILE` jobs (and `CHECK` jobs, if asked for) in N processes; `MEASURE`
jobs stay sequential.

**`SlurmExecutor`** (`--executor slurm`). Works inside one allocation (`salloc` / `sbatch`, checked through
`SLURM_JOB_ID`), so candidates do not wait in the cluster's queue:

- It starts one long-lived worker per node (`srun --ntasks-per-node=1 --exclusive`), which keeps its build tree and
  with it the incremental builds.
- The tuner assigns the jobs: it writes `<exchange>/<slot>/job.json`, the worker answers with `result.json`, both
  through a temporary file and `os.replace`. Workers never pick jobs themselves, so there is nothing to lock.
- A worker whose `srun` task ended or whose heartbeat file is outdated is dropped, and its job is `LOST`.
- One job per node also for `COMPILE` / `CHECK` at first.
- Requirements: the project's parent directory (it holds the copies and build trees) is on a file system shared by the
  nodes, and all nodes are of one type (`--constraint`); the tuner warns if the CPU models differ.
- Not covered at first: an `execute.sh` that starts `srun` / `mpirun` itself.

The tuner needs no Slurm library, only `srun`. Other systems (PBS, plain ssh) differ in how the workers are started.

## 7. What has to change below the executor

1. **Build trees: a slot per worker.** `BuildKey` gets `slot: int = 0`. It is part of `build_id` if not 0 (`_w<n>`),
   and is kept by `tree_key`, `key_of` and the manifest. Slot 0 is today's tree, so nothing changes locally; every
   other slot has its own tree, lock and state. This revisits decision 7 of `incremental_builds.md` (one `par` slot,
   no slot pool), which assumed one machine. Price: N build trees on disk. The slots above 0 are deleted by `close()`
   unless `--keep-worker-trees` is given.
   Places that rebuild a key by hand and would lose the slot: `CodeConfiguration.apply_suggestions`, `tree_key`,
   `key_of`.
2. **`execution_results.json`.** Every script run (also the builds) rewrites this file under a `FileLock`. Whether
   such a lock works across hosts depends on the file system and its mount options. Therefore `ProjectManagerArguments`
   gets an optional path for the records: a worker collects them in its exchange directory, the tuner merges them
   with `_store_execution_result`. This one field covers all calls of `execute_configuration`.
3. **Copy ids.** `configuration_counter` is a global of one process; the executor hands out the ids with the jobs.
4. **Best configuration.** `Autotuner.run` and `CeilingOutcome` keep a `CodeConfiguration` for the report. They need
   its `root_path` and `execution_result` and whether it was a kept tree, which `JobResult` can provide.

The build manifests need no change: the slot makes their file names unique. The locks of a slot are only contended by
that worker, but a GUI on another host that builds or deletes the same tree is not reliably locked out; the slots above
0 are therefore marked as such in the table of builds.

## 8. Limits of the model

- **Stragglers.** A stage waits for its slowest job. The per-candidate timeout bounds this to about 2x the reference
  per repetition, plus the build and the validation.
- **Several independent chains** (for example `-A 6` descending into separate regions at once) have to be zipped into
  common stages. If that wastes too much time, `submit(job)` can be added below `run`; no algorithm needs it now.
- **Noise.** Measurements from different nodes scatter more than those of one node. `host` is stored with every
  measurement, and a stage could measure the reference on every node to detect a slow one (follow-up).

## 9. Steps

1. `Job` / `JobResult` / `Stage`, `run_job`, `LocalExecutor`; reference, final re-run and `-A 0` use them. No change
   in behaviour: same `measurements.json` and progress events, checked against the current tests.
2. `-A 1`, `-A 4`, `-A 5`, `-A 6`, `-s`, then `-A 3` and `-A 7`. Tests of the algorithms can use an executor that
   returns prepared results instead of building anything.
3. Build tree slots, records of the workers, `--local-workers` for compile jobs (tests the parallel part without a
   cluster; `-A 0 --compile-only` profits at once).
4. `SlurmExecutor`; tested with a fake `srun` that starts local processes, then on a real cluster.

## 10. Decisions needed

1. **Build trees of the workers:** a slot each (proposed: incremental builds, N trees on disk), or a new copy per
   candidate (`--no-kept-build-trees`: no change of `BuildKey`, but a full build every time).
2. **Allocation:** the tuner runs inside an allocation the user requested (proposed), or submits its workers itself.
3. **`--time-budget`** stays wall clock time from the start of the tuner (proposed). The time the allocation waited in
   the queue does not count then, as the tuner starts after it.
