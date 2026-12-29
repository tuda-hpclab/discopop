# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""What the login node of a cluster does for the autotuner (``--executor cluster``, cluster_site.py): a program of the
helper that answers one request and ends. Request and answer are JSON.

A request may be repeated, as its answer can get lost with the connection. A phase is therefore submitted once at most:
its directory is created by the first request, and the file ``submitted`` in it (slurm_site.py) tells the others what
became of it.
"""

import json
import shutil
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.package import Package, job_of
from discopop_library.EmpiricalAutotuning.slurm import JobArray, SlurmError, SlurmUnknown
from discopop_library.EmpiricalAutotuning.slurm_site import SUBMITTED, LocalSite, Phase
from discopop_library.ProjectManager.configurations.builds import BuildKey

ANSWER = "=== answer ==="
# sbatch is tried several times
SUBMIT_SECONDS = 150.0
LOG_SIZE = 100_000


def _site(request: Dict[str, Any], warnings: List[str]) -> LocalSite:
    """The Slurm of this computer, for the arrays below ``directory``."""
    return LocalSite(AutotunerArguments(**request["arguments"]), warnings.append, Path(request["directory"]))


def _wait_for_submission(phase: Path) -> bool:
    """False if there was none. Another request may still be answered."""
    if not phase.is_dir():
        return False
    deadline = time.time() + SUBMIT_SECONDS
    while not (phase / SUBMITTED).exists():
        if time.time() > deadline:
            raise SlurmUnknown("It is unknown whether the Slurm job of " + str(phase) + " was submitted, see squeue.")
        time.sleep(0.5)
    return True


def _submit(request: Dict[str, Any]) -> Dict[str, Any]:
    directory = Path(request["directory"], request["name"])
    site = _site(request, [])
    if not _wait_for_submission(directory):
        site.header_place = request["header_place"]
        packages = [Package.from_json(json.dumps(package)) for package in request["packages"]]
        phase = Phase(request["name"], len(packages))
        try:
            site.submit(phase, packages, request["exclusive"], request["parallel"], request["after"])
        except FileExistsError:
            # by a request that is still being answered
            _wait_for_submission(directory)
        except Exception:
            if not (directory / SUBMITTED).exists():
                raise
    return site.submitted(request["name"])


def _poll(request: Dict[str, Any]) -> Dict[str, Any]:
    site = _site(request, [])
    _wait_for_submission(Path(request["directory"], request["name"]))
    phase = Phase(request["name"], request["packages"], set(request["known"]))
    phase.next_query = 0.0 if request["query"] else float("inf")
    update = site.poll(phase)
    return {
        "states": update.states,
        "results": {index: json.loads(result.to_json()) for index, result in update.results.items()},
        "ended": update.ended,
        "queue": None if update.queue is None else asdict(update.queue),
        "logs": phase.logs,
    }


def _usable(request: Dict[str, Any]) -> Dict[str, Any]:
    try:
        _wait_for_submission(Path(request["directory"], request["names"][-1]))
    except SlurmUnknown:
        pass  # not usable
    return {"usable": _site(request, []).usable(request["names"])}


def _cancel(request: Dict[str, Any]) -> Dict[str, Any]:
    for name in request["names"]:
        _wait_for_submission(Path(request["directory"], name))
    cancelled = _site(request, []).cancel([Phase(name, 0) for name in request["names"]])
    return {"cancelled": [phase.name for phase in cancelled]}


def _records(request: Dict[str, Any]) -> Dict[str, Any]:
    phase = Path(request["directory"], request["name"])
    return {"records": [path.read_text() for path in sorted(phase.glob("records_*"))]}


def _logs(request: Dict[str, Any]) -> Dict[str, Any]:
    """The end of what each Slurm job of the search printed."""
    root = Path(request["directory"])
    return {"logs": {str(p.relative_to(root)): p.read_text(errors="replace")[-LOG_SIZE:] for p in root.glob("*/log_*")}}


def _delete_copies(request: Dict[str, Any]) -> Dict[str, Any]:
    site = _site(request, [])
    for copy in request["copies"]:
        site.delete_copy(job_of(copy["job"]), copy["copy_id"])
    return {}


def _close(request: Dict[str, Any]) -> Dict[str, Any]:
    site = _site(request, [])
    site.close(
        {BuildKey(**{**key, "suggestions": tuple(key["suggestions"])}) for key in request["trees"]},
        request["keep_logs"],
    )
    return {}


def _tidy(request: Dict[str, Any]) -> Dict[str, Any]:
    """Remove what a search left behind whose tuner was killed or lost its connection: its Slurm jobs, the copies of
    its candidates, and what was exchanged. The caller makes sure that no other search uses the project."""
    root = Path(request["root"])
    cancelled = []
    submitted = [json.loads(file.read_text()) for file in root.glob("exchange/*/*/" + SUBMITTED)]
    # what depends on other jobs first: it would start when they are cancelled
    for noted in sorted((n for n in submitted if "array" in n), key=lambda n: n.get("after") is None):
        array = JobArray(**noted["array"])
        state = array.query()
        if state is None:
            raise SlurmError("Slurm does not answer whether the Slurm job " + array.job_id + " still runs.")
        if state.running + state.waiting:
            cancelled.append(array.job_id)
            array.cancel()
            _wait_for_end(array)
    kept = ("owner.json", "project", "project_discopop_builds")
    for path in root.iterdir():
        if path.is_dir() and path.name not in kept:
            shutil.rmtree(path, ignore_errors=True)
    return {"cancelled": cancelled}


def _wait_for_end(array: JobArray) -> None:
    deadline = time.time() + 90
    while time.time() < deadline:
        state = array.query()
        if state is not None and state.running + state.waiting == 0:
            return
        time.sleep(1)
    raise SlurmError("The Slurm job " + array.job_id + " of an earlier search does not end.")


ACTIONS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "submit": _submit,
    "poll": _poll,
    "usable": _usable,
    "cancel": _cancel,
    "records": _records,
    "logs": _logs,
    "delete_copies": _delete_copies,
    "close": _close,
    "tidy": _tidy,
}


def main() -> None:
    request = json.load(sys.stdin)
    try:
        answer = ACTIONS[request["action"]](request)
    except Exception as error:
        answer = {"error": str(error) if isinstance(error, SlurmError) else type(error).__name__ + ": " + str(error)}
        answer["unknown"] = isinstance(error, SlurmUnknown)
    print("\n" + ANSWER + "\n" + json.dumps(answer))
