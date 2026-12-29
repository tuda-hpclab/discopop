# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Stands in for the commands of Slurm in tests: started under the name of one of them, with ``FAKE_SLURM`` naming a
directory for its state. Jobs are processes of this computer, started with another working directory and, like in Slurm,
in the order of the array and no more at a time than allowed, and not before the job they depend on (``--dependency``,
only ``afterany``) has ended; an ended job is not known any more.

Files in the directory change what it does: ``pending`` (nothing starts), ``refuse`` (sbatch fails), ``mute`` (squeue
fails), ``slow_submit`` (sbatch needs a second to answer), ``refuse_dependency`` (sbatch fails for a job that depends
on another one), ``lose_answer`` (the next sbatch submits, but reports a timeout), ``kill*`` (the first job of an array
whose directory
contains the text of such a file is killed after its first result, once per file). The ids of cancelled jobs are
appended to ``cancels``.
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List

STATE = Path(os.environ["FAKE_SLURM"])


def options_in(script: str) -> List[str]:
    return [line.partition(" ")[2] for line in Path(script).read_text().splitlines() if line.startswith("#SBATCH ")]


def sbatch(arguments: List[str]) -> None:
    if arguments[0] == "--test-only":
        if "wrong" in Path(arguments[1]).read_text():
            sys.exit("sbatch: error: Batch job submission failed: Invalid account")
        sys.exit(print("sbatch: Job 7 to start at 2026-12-22T17:00:00", file=sys.stderr))
    if (STATE / "refuse").exists():
        sys.exit("sbatch: error: Batch job submission failed: Invalid partition name specified")
    if (STATE / "refuse_dependency").exists() and any(a.startswith("--dependency=") for a in arguments):
        sys.exit("sbatch: error: QOSMaxSubmitJobPerUserLimit")
    job_id = str(100 + len(list(STATE.glob("job_*"))))
    (STATE / ("job_" + job_id)).mkdir()
    with open(STATE / "calls.jsonl", "a") as f:
        f.write(json.dumps(options_in(arguments[-1]) + arguments) + "\n")
    subprocess.Popen(
        [sys.executable, __file__, "schedule", job_id, *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    if (STATE / "lose_answer").exists():
        (STATE / "lose_answer").unlink()
        sys.exit("sbatch: error: Batch job submission failed: Socket timed out on send/recv operation")
    if (STATE / "slow_submit").exists():
        time.sleep(1)
    print(job_id)


def write_queue(directory: Path, lines: List[str]) -> None:
    (directory / "tmp").write_text("\n".join(lines))
    os.replace(directory / "tmp", directory / "queue")


def schedule(arguments: List[str]) -> None:
    job_id, script = arguments[0], arguments[-1]
    options = dict(
        option.split("=", 1) for option in options_in(script) + arguments if option.startswith("--") and "=" in option
    )
    array = re.fullmatch(r"0-(\d+)(?:%(\d+))?", options["--array"])
    assert array is not None
    waiting = list(range(int(array.group(1)) + 1))
    limit = int(array.group(2) or len(waiting))
    directory = STATE / ("job_" + job_id)
    running: Dict[int, "subprocess.Popen[bytes]"] = {}
    if "--dependency" in options:
        kind, _, other = options["--dependency"].partition(":")
        assert kind == "afterany"
        queue = STATE / ("job_" + other) / "queue"
        # a job that is not known is none to wait for
        while (
            queue.parent.is_dir()
            and not (directory / "cancelled").exists()
            and not (queue.exists() and not queue.read_text())
        ):
            write_queue(directory, ["PENDING Dependency"] * len(waiting))
            time.sleep(0.05)
    while (waiting or running) and not (directory / "cancelled").exists():
        running = {task: process for task, process in running.items() if process.poll() is None}
        while waiting and len(running) < limit and not (STATE / "pending").exists():
            task = waiting.pop(0)
            with open(options["--output"].replace("%a", str(task)).replace("%A", job_id), "w") as log:
                running[task] = subprocess.Popen(
                    ["bash", script],
                    cwd="/",
                    stdout=log,
                    stderr=log,
                    env={**os.environ, "SLURM_ARRAY_TASK_ID": str(task)},
                    start_new_session=True,
                )
            for kill in [path for path in STATE.glob("kill*") if path.read_text() in script]:
                kill.unlink()
                while not list(Path(script).parent.glob("result_*")):
                    time.sleep(0.01)
                os.killpg(running[task].pid, signal.SIGKILL)
        lines = ["RUNNING None"] * len(running) + ["PENDING Priority"] * len(waiting)
        write_queue(directory, lines)
        time.sleep(0.05)
    for process in running.values():
        os.killpg(process.pid, signal.SIGTERM)
    for process in running.values():
        process.wait()
    (directory / "queue").write_text("")


def squeue(arguments: List[str]) -> None:
    job_id = next(argument for argument in arguments if argument.startswith("--jobs=")).partition("=")[2]
    if (STATE / "mute").exists():
        sys.exit("squeue: error: Unable to contact slurm controller (connect failure)")
    queue = STATE / ("job_" + job_id) / "queue"
    text = queue.read_text() if queue.exists() else "PENDING None"
    if not text:
        sys.exit("slurm_load_jobs error: Invalid job id specified")
    print(text)


def scancel(arguments: List[str]) -> None:
    with open(STATE / "cancels", "a") as f:
        f.write(arguments[-1] + "\n")
    (STATE / ("job_" + arguments[-1]) / "cancelled").touch()


def sinfo(_arguments: List[str]) -> None:
    print("main")


if __name__ == "__main__":
    if sys.argv[1] == "schedule":
        schedule(sys.argv[2:])
    else:
        {"sbatch": sbatch, "squeue": squeue, "scancel": scancel, "sinfo": sinfo}[Path(sys.argv[0]).name](sys.argv[1:])
