# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""A script stopped by its timeout is recorded as such.

The limit is enforced by coreutils' ``timeout`` (exit status 124), so the script's process simply ends; the result
used to say ``timeout_expired: False`` for it.
"""

import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import List

import pytest

from discopop_library.ProjectManager.configurations.execution import TIMEOUT_EXIT_CODE, _run_once


def _script(tmp_path: Path, body: str) -> str:
    path = tmp_path / "script.sh"
    path.write_text("#!/bin/bash\n" + body + "\n")
    return str(path)


def test_a_script_stopped_by_the_timeout_is_recorded_as_timed_out(tmp_path: Path) -> None:
    script = _script(tmp_path, "echo started; sleep 30")

    outcome = _run_once(script, str(tmp_path), dict(os.environ), 1, 0.5, None, None)

    assert outcome.returncode == TIMEOUT_EXIT_CODE
    assert outcome.timeout_expired is True
    # what it printed before tells how far it got
    assert outcome.stdout == "started\n"


def test_a_script_within_its_timeout_is_not(tmp_path: Path) -> None:
    outcome = _run_once(_script(tmp_path, "exit 3"), str(tmp_path), dict(os.environ), 1, 30.0, None, None)

    assert outcome.returncode == 3
    assert outcome.timeout_expired is False


def test_exit_status_124_without_a_timeout_is_an_ordinary_failure(tmp_path: Path) -> None:
    outcome = _run_once(_script(tmp_path, "exit 124"), str(tmp_path), dict(os.environ), 1, None, None, None)

    assert outcome.timeout_expired is False


def _living_members(group: int) -> List[str]:
    """Of a process group, without zombies: in a container, nobody may care for the ended children of ended programs."""
    members = []
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, _parent, process_group = path.read_text().rpartition(")")[2].split()[:3]
        except (OSError, ValueError):
            continue  # ended meanwhile
        if int(process_group) == group and state != "Z":
            members.append(path.parent.name)
    return members


@pytest.mark.parametrize("ignores_sigterm", [False, True])
def test_an_interrupt_ends_a_script_with_a_timeout(tmp_path: Path, ignores_sigterm: bool) -> None:
    """``timeout`` runs the script in a process group of its own, which the SIGINT of a terminal does not reach."""
    script = tmp_path / "execute.sh"
    trap = "trap '' TERM\n" if ignores_sigterm else ""
    script.write_text("#!/bin/bash\n" + trap + "touch started\nsleep 20\ntouch survived\n")
    started: List["subprocess.Popen[bytes]"] = []

    def interrupt() -> None:
        for _ in range(100):
            if (tmp_path / "started").exists():
                break
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    thread = threading.Thread(target=interrupt)
    thread.start()
    with pytest.raises(KeyboardInterrupt):
        _run_once(str(script), str(tmp_path), dict(os.environ), 1, 60.0, None, started.append)
    thread.join()
    time.sleep(0.2)
    assert not _living_members(started[0].pid)
