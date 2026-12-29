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

# Running the autotuner on a cluster from the local machine

Status: in work, steps 1 to 4 are implemented (branch `feat/autotuner/cluster`, on top of `feat/autotuner/executor`, PR
#988).

Problem: `--executor slurm` expects the tuner on a machine that can call `sbatch`, usually the login node of a
cluster. Patch repair and the blocker resolution need an LLM, and access to one is typically forbidden there. The
project would have to be moved back and forth by hand between the two steps.

Goal: project, GUI, search and LLM stay on the local machine. The cluster, reached via SSH, only compiles and runs.
This is a **third execution mode** besides the present two:

| | `local` (default) | `slurm` | `cluster` (new) |
|---|---|---|---|
| tuner runs on | this computer | this computer | this computer |
| candidates are built and run | here | in Slurm jobs submitted here | in Slurm jobs submitted via SSH |
| project | here | shared file system | here, with a working copy on the cluster |
| needs | nothing | `sbatch`, shared file system | `ssh`, `rsync`; on the cluster Python >= 3.11 and Slurm |

Stages, algorithms, events, stage graph, packages and job file headers are those of `autotuner_executor.md`.

## 1. Overview

```
local machine                                      cluster
  project, .discopop, GUI                            login node: ssh, rsync, sbatch, squeue
  LLM: patch repair, blocker resolution              <base>/<project>/   working copy, build trees
  tuner: search, results   -- one SSH connection -->   exchange directory
                                                     nodes: packages build and run candidates
```

1. **Connect**: the user logs in once; everything uses this connection.
2. **Prepare**: a small helper and the project are synchronized to the cluster.
3. **Per stage**: send the packages, submit the array, fetch states and results until it has ended.
4. **Collect**: results, records and the logs of failed packages are stored locally.
5. **Clean up**: as configured for the cluster.

No DiscoPoP process stays on the login node between requests.

## 2. Connection

The `ssh` of the system is used, with the user's `~/.ssh/config` (host names, keys, jump hosts). There is exactly one
connection per cluster, shared by all requests (OpenSSH's `ControlMaster`):

- A cluster with a second factor asks for it once and not per request.
- Clusters limit or block addresses with many logins; here, they see one.

Rules:

- **Only the login opens a connection.** `ssh` opens a new one by itself if the shared one is gone. Requests therefore
  carry `BatchMode=yes` and `ProxyCommand=false`: without the shared connection they fail at once and reach no server.
- **One request at a time.** A server may allow a single session per connection (`MaxSessions 1`).
- **DiscoPoP never sees a password or code.** `ssh` asks in a terminal. The GUI has no input field for them: it
  opens a terminal of the desktop with `discopop_cluster login`, and only looks whether there is a connection. Without
  a terminal, it names the command. (A window of DiscoPoP's own through `SSH_ASKPASS` was dropped; user, 2026-12-23.)
- **Keep-alive** (`ServerAliveInterval`) keeps firewalls from closing an idle connection and shows a lost one.
- The connection outlives a search, so that the next one needs no login, until it is idle for a configurable time (30
  min) or the user disconnects.

Checked with OpenSSH in a container (`MaxSessions 1`, password as the only login): 20 requests and an `rsync` over one
login given through `SSH_ASKPASS`; a second request at the same time is refused; a server that stops answering is
noticed after 14 s (keep-alive 2 x 5 s); a request without the shared connection fails without reaching the server.

Separate connections per request are deliberately left out: with a second factor, each would ask for it. All use of
`ssh` is in one module, so they can be added.

### Lost connection

After sleep or a change of the network, the connection is usually gone. The search **pauses**: submitted Slurm jobs go
on and write their results on the cluster. The tuner reports `Connection lost`, waits for a new login, and then
collects what is there. No further stage is submitted meanwhile, so a search over night needs a computer that stays
awake and online.

A submission whose answer was lost must not be repeated blindly. The program on the login node therefore writes the id
of the Slurm job into the exchange directory, and refuses to submit the same phase twice; after the next login, the
tuner reads the id.

Not covered: a restart of the tuner. The ids of submitted Slurm jobs are in the exchange directory: the next search,
`sync` or `clean` cancels jobs left behind and deletes their copies. A lock on the local machine makes sure that no
other search is alive. Resuming a search is a possible extension.

## 3. Cluster settings

A cluster is described once per user, in `~/.discopop_config/clusters/<name>/cluster.json`:

| Setting | Default | |
|---|---|---|
| host | | as for `ssh`: `user@host` or a name of `~/.ssh/config` |
| directory | none, has to be given | base directory on the cluster; has to be visible on the nodes, which the home directory not always is |
| python, setup | `python3` | interpreter for the helper, and the commands that make it available (`module load python`) |
| ssh options | | further arguments of `ssh`, e.g. `-p 2222` |
| clean-up | keep all | see section 7 |

What depends on project and cluster is in `.discopop/project/clusters/<name>/`:

- `header.sh`, `header_build.sh`: the job file header. Like today, one of the project replaces the user's default for
  this cluster completely (next to `cluster.json`). The headers for `--executor slurm` are not used: they belong to
  another machine.
- `seq_settings.json`, `par_settings.json`: replace the settings of the project if the compiler or flags differ.

Different paths of libraries are set with modules or `export` in the header. Scripts can tell where they run by a new
variable `DP_CLUSTER` (name of the cluster, unset locally).

## 4. Preparation

Below the base directory:

```
<base>/helper/<version>/         the helper
<base>/helper/venv-<hash>/       its Python environment, shared by the versions
<base>/<project>-<id>/project/   working copy (the copies of candidates and the build trees are next to it, as today)
<base>/<project>-<id>/exchange/  packages, states, results, logs
<base>/<project>-<id>/owner.json marks the directory as DiscoPoP's; nothing without it is ever deleted
```

`<id>` is a hash of the local machine and path, so that equally named projects do not share a directory.

**Helper.** Something has to apply the suggestions, build, run, time and validate on the nodes. This is the existing
Python code of the executor and the project manager (about 0.5 MB), without GUI, profiler and LLM parts. The tuner
copies it from the local machine, also for released versions, and renews it by itself; `<version>` is a hash of it. It
imports four other packages (`filelock`, `networkx`, `termcolor`, `tqdm`), which are installed from PyPI into a
virtual environment.

- *Not `pip install discopop-library`*: it requires `discopop-hotspot-detection`, which is only published as source
  and needs LLVM to be built, and the GUI (PySide6, about 250 MB). Both sides also have to be the same version, and
  development versions are not on PyPI.
- *Not only a shell script*: incremental builds, time limits, timing and validation would exist twice and could behave
  differently from local runs.
- A small package of its own on PyPI could replace the copy for released versions later.

The helper must not grow unnoticed: a test imports it with nothing but the copied files and these four packages. The
one file it needs of the hotspot detection (`region_keys`) is copied. The files are found by following the imports,
so no list has to be maintained. Versions that were not used for 30 days are deleted.

**Project.** `rsync` transfers what a copy of the project holds today (`copy_exclusions.py`), including files git
ignores, as these may be inputs. Modification times are kept, so builds on the cluster stay current. What was deleted
locally is deleted in the working copy.

- Of `.discopop`, only what a build needs is sent (a list of allowed paths): `FileMapping.txt`, `patch_generator/`,
  and of `project/` the configurations and settings. A file
  `project/clusters/<cluster>/par_settings.json` (or `seq_settings.json`) replaces the one of the project there, as the
  compiler and its flags may differ. The data of the profiler, transcripts of agents and the LLM
  configuration stay local.
- `FileMapping.txt` holds absolute paths and is sent with those of the cluster (`rewrite_file_mapping`). The patches
  hold absolute paths as well, which already do not matter for the copies made today.
- Before the first transfer, the tuner shows the destination, the number of files and their size, and asks. It names
  the largest directories, which often belong into `copy_exclude.json`.
- Large inputs can stay on the cluster: excluded with `copy_exclude.json`, and their place exported in the header. The
  scripts of the project have to use that variable.
- Project directories outside the root (`included_directories.json`) are not transferred. The tuner refuses
  suggestions that change files in them.

One search at a time may use a working copy; a second one is refused with the name of the first. `discopop_cluster sync`
and `clean` have to respect the same lock (step 4).

## 5. Execution

Today `SlurmExecutor` reads and writes the exchange directory and calls Slurm directly. Both move behind an interface
with two implementations; dividing stages, repeating lost candidates and judging results remain shared.

```python
class Site(ABC):
    """A place with Slurm. One array of packages at a time."""

    def submit(self, name: str, packages: Sequence[Package], exclusive: bool, parallel: int) -> JobArray: ...
    # the state of the queue and what is new since the last call
    def poll(self) -> Update: ...
    def cancel(self) -> bool: ...
    def store_records(self) -> None: ...
    # what the executor no longer needs
    def delete_copy(self, job: Job, copy_id: int) -> None: ...
    def close(self, trees: Set[BuildKey], keep_logs: bool) -> None: ...
```

- On the login node, a small program of the helper answers each request (submission, question, cancelling,
  deletion) and ends. It returns the queue, states and new results in one answer.
- `poll` is sent after 2 s if something new arrived, then less often: every 10 s while something runs, and every 60
  s while everything waits in the queue. Results are written by the nodes to files, so nothing depends on being
  asked in time.
- **Paths of the cluster are never used locally.** Copies and build trees are therefore only deleted through
  the `Site`.
- **JSON instead of pickle.** Loading a pickle can execute code, and a file from a cluster must not be able to do that
  on the local machine. Both modes exchange JSON, with a check of the
  version.
- The number of threads has to be given (`-t`): the default comes from the CPUs of the local machine.
- The restrictions of `--executor slurm` apply (no `--time-budget`, `--local-workers`). In addition, `-s` measures the
  selection without its refinement at first (as with `--skip-removal-pass`, and says so): the refinement compares
  instrumented runs, which need the hotspot detection on the cluster.
- For the searches with one candidate per stage (`-A 1`, `4` to `7`), the way out of `--executor slurm` (the whole
  tuner in one Slurm job) does not exist here. They work, but wait in the queue for every candidate; the tuner warns
  and names `-A 0` and `-A 3`. See section 10.

*Ctrl-C* cancels the array, as today. Without a connection that is impossible: the tuner says so and ends, and the next
search cancels the job.

## 6. Results

Times of different machines must not be compared. Those of a cluster are therefore stored in a file of their own,
`.discopop/project/clusters/<cluster>/execution_results.json`: many reports and plots read the file of the project, and
none of them can mix the two by accident (a field `machine` in every entry was considered first). The result of the
tuner (`auto_tuner/results.json`) names the cluster as `machine`.

- Within a search nothing changes: reference and candidates run on the same cluster.
- The Report stage and `discopop_project_manager --report --report-cluster NAME` show one machine at a time.
- *Execute* and other local runs keep working with the selection the tuner found; the GUI names the machine it was
  measured on.

The hotspots stem from the local machine and still decide which suggestions are tried first. As the shares of loops
may differ on a cluster, `--hotspot-types yes,maybe,no` searches all suggestions.

## 7. Clean-up

Copies of candidates and the exchange directory of a finished search are always deleted, after the results and, if
candidates have none, the logs were fetched. For the rest, each cluster has a setting (`--cluster-cleanup` for one run):

| Value | Working copy | Build trees | |
|---|---|---|---|
| `keep` (default) | kept | kept | the next search sends only changes; with `--no-shared-builds`, it continues the builds |
| `keep-project` | kept | deleted | less space |
| `all` | deleted | deleted | nothing of the project remains |

The helper is kept in all cases. `discopop_cluster clean` and a button in the GUI delete everything of a project
(`--keep-project`: only the build trees). If the connection is lost during the clean-up, it is made up for at the
next login.

## 8. Use

```
discopop_cluster add lab --host user@login.example.org --directory /work/user/discopop
discopop_cluster login lab                                 # asks for password / second factor
discopop_cluster check lab --submit                        # see below
discopop_cluster sync lab --project .                      # transfer without a search, asks the first time
discopop_cluster clean lab --project .                     # delete the project on the cluster
discopop_auto_tuner -c large -A 0 -t 32 --executor cluster --cluster lab
```

`check` tests in this order and names the first problem: login; second request without a new login; `rsync`; Python;
base directory; the helper (created if missing); Slurm; and, with `--submit`, a small Slurm job that shows
whether the nodes see the base directory and the environment.

**GUI.** In the card *Execution*:

- *Run on*: **This computer**, **Slurm**, **Cluster (SSH)**, with a list of clusters and a chip for the
  state (*connected* / *log in*). Unlike Slurm, the cluster is always selectable; without one, the choice leads to
  *Settings > Clusters*.
- *Settings > Clusters* edits the settings and runs the check.
- The rows for Slurm (packages, job file header, shared nodes) are the same for both; the header belongs to the
  cluster.
- During a pause, a banner above the stage graph says *Connection lost* and has a button **Log in**; the states shown
  are the last known. The tuner reports it with the event `connection`, which is not part of `progress.jsonl`.
- Before the first transfer, the GUI asks and passes the consent on (`--confirm-transfer`).

As before, the GUI only starts the tuner and shows its events. The connection belongs to `ssh`, so the login of the
GUI serves the command line as well.

## 9. Security

- Passwords and codes are only typed into the terminal `ssh` runs in; DiscoPoP does not get to see them.
- The LLM configuration is never transferred.
- The code of the project is transferred. The first transfer to a cluster is therefore confirmed, naming what is sent.
- Answers of the cluster are data: JSON, checked, and names of files in them are never used as local paths.
- Deletion on the cluster is limited to directories with `owner.json` below the base directory. They are renamed first,
  so that an interrupted deletion can be repeated. Links in the place of these directories are refused.
- Requests do not use the user's options of `ssh`: with a `ProxyCommand` or `-J` among them, they could log in.

## 10. Later

- **Searches with one candidate per stage**: a package that asks for the next candidate, or the tuner in one Slurm job
  on the synchronized copy, as `--executor slurm` recommends. Both keep the LLM off the cluster, as the tuner itself
  needs none.
- **Remote builds for patch repair**, for code that only compiles on the cluster. Every answer of the LLM is followed
  by a build, i.e. possibly by a wait in the queue.
- **Profiling, hotspots and Execute on the cluster**; needs the profiler there.
- Resuming a search after a restart.

## 11. Steps

1. `Site` with today's behaviour, JSON instead of pickle (**done**: `slurm_site.py`, `package.py`). No visible change;
   the tests of `--executor slurm` have to pass.
2. Connection, settings of a cluster, `discopop_cluster add / login / check` (**done**: `discopop_library/Cluster`).
   To be tried on the real cluster.
3. Preparation: helper and project, clean-up (**done**).
4. `--executor cluster`: stages, pause and new login, cancelling, times per machine (**done**: `cluster_site.py`,
   `cluster_remote.py`).
5. GUI: clusters, login in a terminal, *Run on*, machine in the reports (**done**: `qt_gui/clusters_dialog.py`,
   `cluster_connection.py`, `execution_section.py`, `services/cluster_access.py`).

Tests: a fake `ssh` and `rsync` that use a second local directory (like today's fake Slurm), so that they run in the
CI; and two containers by hand, a login node with a second factor and `MaxSessions 1`, and the Slurm of the present
tests. The same search has to give the same stages and jobs in all three modes. To be tested in particular: loss of
the connection before and after the submission, during the transfer and during the clean-up.

Test cluster (user, 2026-12-23): Slurm 23.11 in containers, two nodes with 2 CPUs, in
`~/Software/slurm-ubuntu-cluster`; its `ssh/` adds a login with key and one-time code. Confirmed there: one login
serves all requests, `rsync` and `sbatch`; the home directory is not visible on the nodes, `/work` is.

## 12. Decisions

Decided (user, 2026-12-23): the local machine controls everything, the cluster only builds and runs; a mode of its own
besides `local` and `slurm`; one shared connection, no separate ones; a second factor has to be supported; the login
node can reach PyPI; drops of the connection and sleep have to be survived, a restart not yet; working copy and build
trees are kept by default, configurable; projects are built and profiled locally; a helper is copied to the cluster
instead of installing DiscoPoP.

Open:

1. Name of the mode: `cluster` is proposed.
2. Is `-s` without the refinement acceptable for the first version?
3. Does the shared connection work on the user's cluster, and is there a limit to its duration (step 2)?
