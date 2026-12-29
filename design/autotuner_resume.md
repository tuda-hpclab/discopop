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

# Resuming a search of the autotuner

Status: implemented, checked on a Slurm test cluster. Branch `feat/autotuner/resume`, on top of `feat/autotuner/cluster` (PR #989).

Problem: a search on a cluster can take hours or days, most of it in the queue. Today it ends with the tuner. Closing
the GUI cancels the Slurm jobs; after a crash or a restart of the computer the jobs go on, but the next search cancels
them and deletes their results. Which candidates were tried, and what the search would do next, is only in the memory
of the tuner.

Goal: a search can be left and resumed later. Finished candidates are never measured again, and submitted Slurm jobs
are picked up again.

Decided with the user:

- Closing the GUI during a search always asks what to do.
- All places are covered: this computer, `--executor slurm` and `--executor cluster`.
- One unfinished search per project is enough.
- The runs of a stage follow its builds by a dependency between the Slurm jobs, also while no tuner runs.

## 1. Record and replay

All searches pass their candidates to `Executor.run(stage)`, one stage after the other, and decide what comes next from
the results only. The executor therefore **records** every stage and result in a file. To resume, the search is
started from its beginning again, and `Executor.run` **replays** what is recorded instead of building and running it:

```
recorded:   Reference [done]   Generation 0 [done]   Generation 1 [7 of 12 results, Slurm job 4711]
resume:     replayed           replayed              7 results replayed, 5 collected from job 4711
            Generation 2: new, as in any search
```

The search algorithms do not know about it, so new ones are covered as well. The replay takes seconds. It emits the
usual progress events, from which the GUI rebuilds plot and stage graph.

The alternative, saving the state of each algorithm, would need code in every one of them and was dropped.

### The run file

`.discopop/auto_tuner/run.jsonl`, one JSON object per line, only appended to and written to the disk at once. A last
line cut off by a crash is ignored.

| Entry | Content |
|---|---|
| `run` | version of the format, all arguments, random seed, fingerprint of the inputs, start |
| `stage` | number, name and jobs |
| `exchange` | name of the exchange directory of the search |
| `copies` | ids of the copies of a stage |
| `phase`, `submitted` | an array is about to be submitted, was submitted; the id of the job is in the exchange directory |
| `result` | number of the stage, index and result of a job, in the order in which they ended, and the search clock (section 5) |
| `stored` | the execution records of a phase were added to the project (must not happen twice) |
| `interrupt` | the user stopped the search during this stage: a replay raises the same interrupt at this point |
| `renew` | the jobs of a stage cannot be picked up, e.g. as the exchange directory is gone: from here on, its copies and phases are those of the jobs without a result, under other names |
| `redo` | a stage and what follows are not valid any more, as copies the search reads are gone (`-s`) |
| `end` | the search has ended: finished, stopped by the user or discarded |

A file without `end` whose lock is free is an unfinished search. The lock is held by the running tuner and released by
the system when it ends in any way.

### What a replay relies on

- **Same decisions.** The evolutionary search draws random numbers: the seed is recorded. Each replayed stage is
  compared with the recorded one (name and jobs, including the time limits derived from the reference, but not the
  deadline of the stage, which is a point in time). If they
  differ, the tuner ends with an error and leaves run file and Slurm jobs as they are. Results are never matched by
  guessing.
- **Same clock.** Some searches also decide by durations (`-A 5`, `-A 7`, the time limits). They read the search clock
  instead of `time.time()`; a replay sets it to the recorded times.
- **Nothing left out.** Jobs with `keep_tree` (`-s`) leave a copy that the caller reads. Such a stage is only replayed
  if all its copies still exist, otherwise it is run again.
- **Same inputs.** Recorded are the parts of the build fingerprint (sources, scripts, settings, compilers; for a
  cluster without the local compilers, which are not used), `execute.sh`, `validate.sh`, `execution_time.json`, the
  detection result (by size and time: it can have many GB), the hotspot results, the patches and the approvals. If one
  changed, resuming is refused and the message names it. The header of the job files is not among them: raising the
  memory or time limit of the Slurm jobs and resuming is a likely wish.
- **Fresh names.** Ids of copies continue after the recorded ones, and every submission has a name of its own.
- **Same place.** A search on a cluster is resumed on this cluster, as its times cannot be compared with others.

The working copy on the cluster is synchronized again on resume, without asking. As the sources are the same, this
changes nothing, unless the cluster deleted files.

## 2. Leaving a search

As the file is always up to date, leaving needs no farewell: **closing the GUI and a crash are the same case**, with
one way to resume. What differs is how the tuner is ended:

| | Slurm jobs | Search |
|---|---|---|
| **Stop** (Ctrl-C), as today | cancelled | ends, the best measured combination is the result |
| **Resume later** (GUI), `SIGTERM` | go on | unfinished |
| crash, restart, power failure | go on | unfinished |

Errors of Slurm or the cluster leave the search unfinished as well, since their cause may be temporary. A reference
that fails ends it.

Ctrl-C takes effect only while a stage runs, as a replay can repeat it only there; at any other time it is held back
until the next stage (`leaving.py`). It never interrupts the recording of a result.

If the GUI is closed with *End the Search*, a stopped search does without its output and measures nothing more: its
result is the best measurement so far, and Slurm jobs that were already submitted for the best combination are
cancelled. Without a Ctrl-C before, a closed output is a crash of the GUI and leaves the search.

A search that was stopped may still be measuring the best combination. It can be left and resumed like any other.

On `SIGTERM`, sent to the tuner only and not to its process group, the tuner exits without reporting a result; a
submission in progress is completed first, so that its id is recorded. On this computer, the running program is ended with it: a measurement nobody waits for cannot be
used, and the candidate is measured again on resume.

What the user loses:

- cluster and Slurm: nothing that was submitted
- this computer: the candidate being built or run

## 3. Picking up Slurm jobs

A phase of a stage is an exchange directory with packages, states and results. `cluster_remote.py` already works
without a memory of its own: every request is a new process that reads this directory. To resume, the tuner goes
through the unfinished stage once more, with the same names and copies: `Site.submit` finds what was submitted already
and only returns its id, and the results are read again. The records of a phase are stored once (`stored`). The cases:

| Found | Action |
|---|---|
| job waiting or running | collect results until it ends |
| job ended, results complete | collect them |
| job ended, results missing | as today: submit the missing ones once more |
| `sbatch` reported a timeout | the job may exist, but its id is unknown: its files are deleted, so that it ends at once, and it is submitted again under another name |
| `phase` without `submitted` (crash in between) | the program on the login node knows whether it was submitted. With `--executor slurm`, a tuner killed during `sbatch` does not: the files of the phase are deleted, so that such a job ends at once, and it is submitted again |
| exchange directory gone (scratch directories are cleaned on many clusters) | submit what has no result again |

For `--executor slurm`, the exchange directory gets the same `submitted` file that the cluster mode has.

`tidy`, which today removes what a killed search left behind, must not touch an unfinished search. It runs only after
the user discarded it. The same holds for cleaning or changing a cluster (`change_project`).

## 4. Runs that follow the builds by themselves

By default a stage has two arrays: builds on shared nodes, then runs on exclusive ones. Today the tuner submits the
runs when the builds have ended. Without a tuner they would wait for the resume. Both arrays are therefore submitted
together, the second one with

```
#SBATCH --dependency=afterany:<job id of the builds>
```

- `afterany` and not `afterok`: a package with one candidate that does not compile must not keep the others from
  being run.
- The packages of the runs are fixed before the outcome of the builds is known. The program on the node reads the
  results of the builds and skips candidates that were not built. A package with none left ends at once.
- Candidates whose build got lost are submitted once more, builds and runs together, as today.
- Stop cancels the runs first, then the builds; otherwise the runs would start as soon as the builds are cancelled.
- If only the second submission fails, e.g. because of a limit on submitted jobs, the runs are submitted after the
  builds, as today.
- If no build succeeded and the tuner is there, it cancels the runs: they would queue for an exclusive node for
  nothing.
- A `--dependency` in the user's header is kept: it applies to the builds, and the runs depend on these.
- Usually waiting for a dependency does not count as waiting time for the priority (Slurm's `ACCRUE_ALWAYS`), so the
  gain is that nobody has to be there, not a shorter queue.

What still needs a tuner is the next stage, as it depends on the results:

| Search | Goes on without a tuner |
|---|---|
| measure only (`-A 0`) | all candidates, once the reference is done; the final run of the best one follows on resume |
| evolutionary (`-A 3`) | the current generation |
| one candidate after the other (`-A 1`, `4` to `6`) | the current candidate |

## 5. Time limit of the searches

`-A 3` and `-A 6` end after a fixed hour, which includes the time in the queue. On a busy cluster a search ends after
a few candidates. New option `--search-time-limit SECONDS`, 0 for none. Default: one hour on this computer as before,
none with Slurm. The time a search was left does not count. While stages are replayed, the limit is not checked, as
the recorded search went on at these points. `-A 7` has its own budget, which counts the same way when resumed.

## 6. Command line

```
discopop_auto_tuner --resume              # go on with the unfinished search, with its own arguments
discopop_auto_tuner --discard-unfinished  # cancel its Slurm jobs and delete what it left behind
```

A new search ends with an error that names both options while there is an unfinished one. `--resume` accepts no other
options of the search: they are those of the run file.

## 7. GUI

- **Closing the window** during a search asks each time:
  - *Resume Later*: the text says what happens to the Slurm jobs, or that the current candidate is measured again
  - *End the Search*: cancels the Slurm jobs, as today
  - *Keep Open*
- **Unfinished search**: when a project is opened, a banner in the Autotuning stage says so, with the place, the
  configuration, the number of measured candidates and when it was left; **Resume** and **Discard**. A cluster is not
  contacted before one of them is pressed.
- **Run Autotuning** with an unfinished search asks whether to resume or discard it.
- **Resume** logs in if necessary, as for a new search. If an input changed, the message names it.
- The settings of the panel are not changed by a resumed search; the console and the banner name its arguments.

If the GUI is killed or the user logs out, the tuner ends too, or notices it when it writes to the closed output. Both
have to leave the search unfinished instead of stopping it.

## 8. Not covered

- New stages while no tuner runs. The tuner could go on in the background after the GUI was closed, but not while the
  computer is off, or be run on the login node, which clusters often do not want.
- Resuming on another computer: run file and project are on this one.
- Resuming after a change of the sources, reusing the results that are still valid.
- More than one unfinished search per project.

- An `execute.sh` whose tuner was killed (`kill -9`) on this computer goes on; it may disturb the first measurement of a
  search that is resumed at once.
- File systems that show the results of a build late to another node: the candidate is built and run once more.

## 9. Steps

Each with tests and checked on the test cluster.

1. `--search-time-limit`
2. Run file and replay for this computer: `--resume`, `--discard-unfinished`, checks of the inputs
3. Runs that depend on the builds. This comes before picking up jobs, as a stage then has two arrays at a time.
4. Picking up Slurm jobs, for `slurm` and `cluster`; `tidy` spares unfinished searches
5. GUI
6. `docs/tools/Autotuner.md`

Tests: a search is killed at each point (before, during and after a submission, while waiting, between the results,
while records are stored) and resumed in a new process with another `PYTHONHASHSEED`. The result has to be the one of
an uninterrupted search, without a candidate
measured twice, except the one running on this computer. The stand-in for Slurm of the present tests is extended by
`--dependency`.
