# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Set

import pytest

from discopop_library.Cluster import check as check_module
from discopop_library.Cluster.__main__ import main
from discopop_library.Cluster.connection import Connection, ConnectionLost
from discopop_library.Cluster.settings import (
    Cluster,
    ClusterError,
    cluster_names,
    clusters_directory,
    load_cluster,
    save_cluster,
)

pytestmark = pytest.mark.usefixtures("fake_ssh")


def _cluster(tmp_path: Path, **settings: Any) -> Cluster:
    return Cluster(**{"name": "lab", "host": "me@login", "directory": str(tmp_path / "base"), **settings})


def _command(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> int:
    monkeypatch.setattr(sys, "argv", ["discopop_cluster", *arguments])
    with pytest.raises(SystemExit) as ended:
        main()
    return int(ended.value.code or 0)


def _logins(state: Path) -> int:
    return (state / "log").read_text().count("login") if (state / "log").exists() else 0


def test_settings_are_stored_and_changed(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert _command(monkeypatch, "add", "lab", "--host", "me@login") == 1
    assert "--directory" in capsys.readouterr().err
    assert _command(monkeypatch, "add", "lab", "--host", "me@login", "--directory", "/work/dp") == 0
    assert _command(monkeypatch, "add", "lab", "--host", "other", "--directory", "/work/dp") == 1
    assert _command(monkeypatch, "change", "lab", "--cleanup", "all", "--ssh-options=-p 2222") == 0
    assert load_cluster("lab") == Cluster("lab", "me@login", "/work/dp", cleanup="all", ssh_options="-p 2222")
    assert _command(monkeypatch, "list") == 0
    assert "lab: me@login, /work/dp (not connected)" in capsys.readouterr().out
    assert _command(monkeypatch, "remove", "lab") == 0
    assert cluster_names() == []
    assert _command(monkeypatch, "login", "lab") == 1


@pytest.mark.parametrize(
    "settings",
    [
        {"name": "../x"},
        {"host": "-oProxyCommand=x"},
        {"host": ""},
        {"directory": "~/x"},
        {"directory": "//"},
        {"directory": "/x/.."},
        {"ssh_options": "'"},
    ],
)
def test_settings_that_cannot_work_are_refused(tmp_path: Path, settings: Any) -> None:
    with pytest.raises(ClusterError):
        save_cluster(_cluster(tmp_path, **settings))


def test_unreadable_settings_are_named(tmp_path: Path) -> None:
    save_cluster(_cluster(tmp_path))
    (Path(clusters_directory()) / "lab" / "cluster.json").write_text("{")
    with pytest.raises(ClusterError, match="cluster.json"):
        load_cluster("lab")


def test_all_requests_share_one_login(tmp_path: Path, fake_ssh: Path) -> None:
    connection = Connection(_cluster(tmp_path))
    connection.login()
    connection.login()
    # another program of DiscoPoP
    other = Connection(_cluster(tmp_path))
    # what the shell profile prints is no part of the answer
    assert connection.run("cat; echo done; exit 3", "text ").stdout == "text done\n"
    assert connection.run("exit 3").returncode == 3
    assert other.connected() and other.run("echo 'a  b'").stdout == "a  b\n"
    assert _logins(fake_ssh) == 1
    assert connection.logout() and not connection.logout() and not other.connected()


def test_a_request_never_logs_in(tmp_path: Path, fake_ssh: Path) -> None:
    connection = Connection(_cluster(tmp_path))
    with pytest.raises(ConnectionLost, match="discopop_cluster login lab"):
        connection.run("true")
    connection.login()
    (fake_ssh / "drop").touch()
    with pytest.raises(ConnectionLost):
        connection.run("true")
    with pytest.raises(ConnectionLost):
        connection.rsync(["a", "b"])
    assert _logins(fake_ssh) == 1


def test_the_login_does_not_take_input_meant_for_others(tmp_path: Path, fake_ssh: Path) -> None:
    script = tmp_path / "bin" / "ssh"
    script.write_text(script.read_text().replace("echo login", "cat; echo login"))
    program = "import sys; from discopop_library.Cluster.connection import Connection; "
    program += "from discopop_library.Cluster.settings import load_cluster; "
    program += "Connection(load_cluster('lab')).login(); print('left: ' + sys.stdin.read())"
    save_cluster(_cluster(tmp_path))
    done = subprocess.run(
        [sys.executable, "-c", program], input="y", capture_output=True, text=True, env={**os.environ, **_import_path()}
    )
    assert "left: y" in done.stdout


def _import_path() -> Dict[str, str]:
    return {"PYTHONPATH": os.pathsep.join(path for path in sys.path if path)}


def test_a_failed_login_is_an_error(tmp_path: Path, fake_ssh: Path) -> None:
    (fake_ssh / "wrong_code").touch()
    with pytest.raises(ClusterError, match="failed"):
        Connection(_cluster(tmp_path)).login()


def test_no_answer_is_an_error(tmp_path: Path) -> None:
    connection = Connection(_cluster(tmp_path))
    connection.login()
    with pytest.raises(ClusterError, match="did not answer"):
        connection.run("sleep 5", timeout=0.2)


def test_the_directory_of_the_socket_belongs_to_the_user(tmp_path: Path) -> None:
    (tmp_path / "run" / "discopop").mkdir()
    (tmp_path / "run" / "discopop").chmod(0o777)
    with pytest.raises(ClusterError, match="only you"):
        Connection(_cluster(tmp_path))


def test_the_options_ssh_gets_are_valid(tmp_path: Path) -> None:
    """The real one: it only prints its configuration."""
    real = "/usr/bin/ssh"
    if not Path(real).exists():
        pytest.skip("no ssh")
    connection = Connection(_cluster(tmp_path, ssh_options="-p 2222 -J jump"))

    def configuration(command: Sequence[str]) -> Set[str]:
        command = [real, "-F", "/dev/null", "-G", *command[1:], "me@login"]
        return set(subprocess.run(command, capture_output=True, text=True, check=True).stdout.splitlines())

    assert {"port 2222", "proxyjump jump"} <= configuration(connection._login)
    # no option of the user can make a request log in
    assert {"proxycommand false", "batchmode yes", "controlmaster false"} <= configuration(connection._request)


def _check(connection: Connection, submit: bool = False) -> List[str]:
    steps: List[str] = []
    check_module.check(connection, submit, 5, lambda step, ok, text: steps.append(f"{step} {ok}: {text}"))
    return steps


def test_a_usable_cluster_passes_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    save_cluster(_cluster(tmp_path, python="cluster_python", setup="export FROM_SETUP=1"))
    assert _command(monkeypatch, "check", "lab") == 1
    assert _command(monkeypatch, "login", "lab") == 0
    assert _command(monkeypatch, "check", "lab", "--submit") == 0
    printed = capsys.readouterr().out
    assert "partitions: main" in printed and "a test job ran on" in printed
    # nothing is left behind
    assert [path.name for path in (tmp_path / "base").iterdir()] == ["helper"]


def test_the_check_names_the_first_problem(tmp_path: Path, fake_ssh: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Connection(_cluster(tmp_path, python="python_that_is_missing"))
    connection.login()
    assert _check(connection)[-1].startswith("Python False: Python 3.11 or newer is needed")

    monkeypatch.setattr(check_module.time, "sleep", lambda _seconds: None)  # type: ignore[attr-defined]
    (fake_ssh / "blind").touch()
    mine = [tmp_path / "base" / ".check", tmp_path / "base" / ".check_rsync"]
    for path in mine:
        path.write_text("precious")
    steps = _check(Connection(_cluster(tmp_path, python="cluster_python")), submit=True)
    assert [path.read_text() for path in mine] == ["precious", "precious"]
    assert "is not visible on the nodes" in steps[-1]


def test_the_header_of_the_cluster_is_used(tmp_path: Path, fake_ssh: Path) -> None:
    cluster = _cluster(tmp_path, python="cluster_python")
    save_cluster(cluster)
    (Path(clusters_directory()) / "lab" / "header.sh").write_text("#SBATCH -A p001\n#SBATCH -o elsewhere.txt\n")
    connection = Connection(cluster)
    connection.login()
    assert _check(connection, submit=True)[-1].startswith("Nodes True")
    script = (fake_ssh / "job.sh").read_text()
    assert "--account=p001" in script and "elsewhere" not in script
