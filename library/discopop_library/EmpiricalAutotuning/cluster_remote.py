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
its directory is created by the first request, and the file ``submitted`` in it tells the others what became of it.
"""

import json
import shutil
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from discopop_library.EmpiricalAutotuning.ArgumentClasses import AutotunerArguments
from discopop_library.EmpiricalAutotuning.package import Package, job_of, write
from discopop_library.EmpiricalAutotuning.slurm import JobArray, SlurmError
from discopop_library.EmpiricalAutotuning.slurm_site import LocalSite
from discopop_library.ProjectManager.configurations.builds import BuildKey

ANSWER = "=== answer ==="
# sbatch is tried several times
SUBMIT_SECONDS = 150.0
LOG_SIZE = 100_000


def _site(request: Dict[str, Any], warnings: List[str]) -> LocalSite:
    """The Slurm of this computer, for the arrays below ``directory``."""
    return LocalSite(AutotunerArguments(**request["arguments"]), warnings.append, Path(request["directory"]))


def _submitted(phase: Path) -> Optional[Dict[str, Any]]:
    """What became of the submission; None if there was none."""
    if not phase.is_dir():
        return None
    deadline = time.time() + SUBMIT_SECONDS
    while not (phase / "submitted").exists():
        if time.time() > deadline:
            raise SlurmError("It is unknown whether the Slurm job of " + str(phase) + " was submitted, see squeue.")
        time.sleep(0.5)
    answer: Dict[str, Any] = json.loads((phase / "submitted").read_text())
    return answer


def _array(phase: Path) -> Optional[JobArray]:
    submitted = _submitted(phase)
    return None if submitted is None or "error" in submitted else JobArray(**submitted["array"])


def _submit(request: Dict[str, Any]) -> Dict[str, Any]:
    phase = Path(request["directory"], request["name"])
    known = _submitted(phase)
    if known is not None:
        return known
    warnings: List[str] = []
    site = _site(request, warnings)
    site.header_place = request["header_place"]
    packages = [Package.from_json(json.dumps(package)) for package in request["packages"]]
    answer: Dict[str, Any]
    try:
        array = site.submit(request["name"], packages, request["exclusive"], request["parallel"])
        answer = {"array": asdict(array), "logs": site.logs, "warnings": warnings}
    except FileExistsError:
        # by a request that is still being answered
        return _submitted(phase) or {}
    except Exception as error:  # noted for those who ask later
        answer = {"error": str(error)}
    write(phase / "submitted", json.dumps(answer))
    return answer


def _poll(request: Dict[str, Any]) -> Dict[str, Any]:
    phase = Path(request["directory"], request["name"])
    site = _site(request, [])
    site.resume(phase, _array(phase), request["packages"], request["known"], request["query"])
    update = site.poll()
    return {
        "states": update.states,
        "results": {index: json.loads(result.to_json()) for index, result in update.results.items()},
        "ended": update.ended,
        "queue": None if update.queue is None else asdict(update.queue),
    }


def _cancel(request: Dict[str, Any]) -> Dict[str, Any]:
    phase = Path(request["directory"], request["name"])
    site = _site(request, [])
    array = _array(phase)
    site.resume(phase, array, 0, [], False)
    return {"cancelled": site.cancel()}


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
    for file in root.glob("exchange/*/*/submitted"):
        array = _array(file.parent)
        if array is None:
            continue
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
    print("\n" + ANSWER + "\n" + json.dumps(answer))
