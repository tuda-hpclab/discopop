# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The login the GUI starts (``ProjectManager/services/cluster_access.py``)."""

from pathlib import Path

import pytest

from discopop_library.Cluster.settings import Cluster, ClusterError, cluster_directory, delete_cluster, save_cluster
from discopop_library.ProjectManager.services import cluster_access


@pytest.fixture
def terminal(tmp_path: Path, fake_ssh: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Shows nothing, but executes the script; ``ran`` lists its arguments."""
    save_cluster(Cluster("lab", "user@login", str(tmp_path / "work")))
    command = tmp_path / "bin" / "some-terminal"
    command.write_text('#!/bin/sh\necho "$*" >> ' + str(tmp_path / "ran") + '\nshift\nexec "$@" < /dev/null\n')
    command.chmod(0o755)
    monkeypatch.setattr(cluster_access, "TERMINALS", (("not-there", "-x"), ("some-terminal", "-e")))
    return tmp_path


def test_the_login_happens_in_a_terminal(terminal: Path, fake_ssh: Path) -> None:
    assert not cluster_access.is_connected("lab")
    cluster_access.log_in("lab")
    assert cluster_access.is_connected("lab")
    # and only if there is no connection
    cluster_access.log_in("lab")
    assert len((terminal / "ran").read_text().splitlines()) == 1
    assert (fake_ssh / "log").read_text().split() == ["login"]
    # nothing is left behind
    assert not list((terminal / "run").glob("discopop/login_*"))


def test_a_failed_login_says_what_to_do(terminal: Path, fake_ssh: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (fake_ssh / "wrong_code").touch()
    with pytest.raises(ClusterError, match="discopop_cluster login lab"):
        cluster_access.log_in("lab")
    monkeypatch.setattr(cluster_access, "TERMINALS", ())
    monkeypatch.setattr("sys.platform", "linux")
    with pytest.raises(ClusterError, match="No terminal.*discopop_cluster login lab"):
        cluster_access.log_in("lab")


def test_unreadable_settings_can_be_removed(terminal: Path) -> None:
    Path(cluster_directory("lab"), "cluster.json").write_text("{")
    delete_cluster("lab")
    assert not Path(cluster_directory("lab")).exists()
