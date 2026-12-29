# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""A login node without a network: ``ssh`` and ``rsync`` are scripts that work on this computer (``fake_ssh``)."""

import os
import sys
from pathlib import Path

import pytest

# state/connected: there is a shared connection; state/log: one line per login
_SSH = """#!/bin/bash
state={state}
case " $* " in
  *" -O check "*) [ -e $state/connected ]; exit ;;
  *" -O exit "*) rm $state/connected 2>/dev/null || exit 255; exit 0 ;;
  *" ControlMaster=yes "*)
    echo login >> $state/log; [ -e $state/wrong_code ] && exit 255; touch $state/connected; exit 0 ;;
esac
# a request that could log in
case " $* " in *" BatchMode=yes "*" ProxyCommand=false "*) ;; *) exit 99 ;; esac
[ -e $state/connected ] || exit 255
if [ -e $state/drop ]; then rm $state/drop $state/connected; exit 255; fi
echo "Welcome to the cluster"
# /etc/profile may set another one
export KEPT_PATH="$PATH"
if [ -e $state/lose_answer ] && [[ "${{@: -1}}" == *base64* ]]; then
  rm $state/lose_answer; bash -c "${{@: -1}}" > /dev/null 2>&1; rm $state/connected; exit 255
fi
exec bash -c "${{@: -1}}"
"""
_RSYNC = """#!/bin/bash
echo "$*" >> {state}/rsync
source="${{@: -2:1}}"; target="${{@: -1}}"; target="${{target#*:}}"
[ -d "$source" ] || exec cp "$source" "$target"
mkdir -p "$target"
# like rsync, it does not touch what is the same: Slurm jobs may be reading it
diff -rq --exclude=builds "$source" "$target" > /dev/null && exit
find "$target" -type f -not -path "*/.discopop/project/builds/*" -delete
cp -rLp "$source/." "$target"
"""
# creates environments without installing anything: the packages are those of the tests
_PYTHON = """#!/bin/bash
case "$1 $2" in
  "-m venv") mkdir -p "$3/bin" && cp "$0" "$3/bin/python"; echo venv >> {state}/log ;;
  "-m pip") shift 2; echo "$*" >> {state}/pip ;;
  *) exec {python} "$@" ;;
esac
"""
_SLURM = """#!/bin/bash
case $(basename $0) in
  sinfo) echo main ;;
  sbatch) cat > {state}/job.sh; output=$(sed -n 's/^#SBATCH --output=//p' {state}/job.sh | tail -1)
          [ -e {state}/blind ] || bash {state}/job.sh > "$output" 2>&1; echo 7 ;;
esac
"""


@pytest.fixture
def fake_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The directory of its state."""
    state = tmp_path / "state"
    commands = tmp_path / "bin"
    for directory in (state, commands, tmp_path / "home", tmp_path / "run"):
        directory.mkdir(mode=0o700)
    scripts = {
        "ssh": _SSH,
        "rsync": _RSYNC,
        "cluster_python": _PYTHON,
        **dict.fromkeys(("sinfo", "sbatch", "squeue", "scancel"), _SLURM),
    }
    for name, text in scripts.items():
        (commands / name).write_text(text.format(state=state, python=sys.executable))
        (commands / name).chmod(0o755)
    (tmp_path / "home" / ".bash_profile").write_text('export PATH="$KEPT_PATH"\n')
    monkeypatch.setenv("PATH", str(commands) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    return state
