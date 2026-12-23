# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import json
import sys
from pathlib import Path
from typing import Any, List, Tuple

import pytest
from pytestqt.qtbot import QtBot

from discopop_library.Cluster.settings import Cluster, cluster_directory, cluster_names, load_cluster, save_cluster
from discopop_library.EmpiricalAutotuning.slurm_header import read_header
from discopop_library.ProjectManager.qt_gui import clusters_dialog, dialogs
from discopop_library.ProjectManager.qt_gui.clusters_dialog import ClustersDialog
from discopop_library.ProjectManager.qt_gui.conftest import DialogRecorder
from discopop_library.ProjectManager.qt_gui.slurm_header_dialog import SlurmHeaderDialog
from discopop_library.ProjectManager.services import cluster_access
from discopop_library.ProjectManager.services.jobs import JobSpec

LAB = Cluster("lab", "user@login", "/work/user", setup="module load python")


@pytest.fixture
def dialog(qtbot: QtBot, tmp_path: Path) -> ClustersDialog:
    save_cluster(LAB)
    created = ClustersDialog(str(tmp_path / ".discopop" / "project"))
    qtbot.addWidget(created, before_close_func=lambda _dialog: created._show(created._name))
    created.show()
    return created


def test_a_cluster_is_described_and_changed(qtbot: QtBot, dialog: ClustersDialog) -> None:
    assert dialog.cluster() == LAB and not dialog.save_button.isEnabled() and dialog.name.isReadOnly()
    dialog.new_button.click()
    dialog.name.setText("lab")
    dialog.host.setText("me@other")
    dialog.save_button.click()
    assert "already" in dialog.message.text()
    dialog.name.setText("other")
    dialog.save_button.click()
    assert "absolute path" in dialog.message.text()
    dialog.directory.setText("/scratch/me/")
    with qtbot.waitSignal(dialog.saved):
        dialog.save_button.click()
    assert load_cluster("other") == Cluster("other", "me@other", "/scratch/me")
    assert dialog.listbox.currentItem().text() == "other"


def test_unsaved_changes_are_asked_about(dialog: ClustersDialog, dialog_answers: DialogRecorder) -> None:
    dialog.python.setText("python3.12")
    dialog_answers.answer("ask_save_discard", None, dialogs.SAVE)
    dialog.new_button.click()
    assert dialog.cluster().python == "python3.12" and load_cluster("lab") == LAB
    dialog.new_button.click()
    assert dialog.name.text() == "" and load_cluster("lab").python == "python3.12"


def test_unreadable_settings_are_shown_and_can_be_replaced(qtbot: QtBot, dialog: ClustersDialog) -> None:
    Path(cluster_directory("lab"), "cluster.json").write_text("{")
    dialog._fill_list("lab")
    assert "cannot be read" in dialog.message.text() and not dialog.check_button.isEnabled()
    dialog.host.setText("user@login")
    dialog.directory.setText("/work")
    dialog.save_button.click()
    assert load_cluster("lab").directory == "/work"


def test_the_cluster_of_a_running_search_is_not_changed(qtbot: QtBot, tmp_path: Path) -> None:
    save_cluster(LAB)
    dialog = ClustersDialog(str(tmp_path), lambda: "lab")
    qtbot.addWidget(dialog)
    assert not dialog.form.isEnabled() and not dialog.menu_button.isEnabled() and "search" in dialog.message.text()


def test_a_search_may_start_while_the_dialog_is_open(qtbot: QtBot, tmp_path: Path) -> None:
    save_cluster(LAB)
    used: List[str] = [""]
    dialog = ClustersDialog(str(tmp_path), lambda: used[0])
    qtbot.addWidget(dialog, before_close_func=lambda _dialog: dialog._show("lab"))
    dialog.host.setText("user@elsewhere")
    used[0] = "lab"
    assert not dialog.save() and "running" in dialog.message.text()
    # no question is asked
    dialog.remove()
    assert load_cluster("lab") == LAB


def test_the_check_logs_in_first(
    qtbot: QtBot, dialog: ClustersDialog, no_clusters: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    specs: List[Any] = []

    def spec(command: List[str], *args: Any, **kwargs: Any) -> Any:
        specs.append(command)
        return JobSpec([sys.executable, "-c", "print('ok      Slurm: partitions: cpu')"], *args, **kwargs)

    monkeypatch.setattr(clusters_dialog, "JobSpec", spec)
    dialog.check_button.click()
    qtbot.waitUntil(lambda: "Done." in dialog.console.text())
    assert no_clusters == ["lab"] and specs[0][-3:] == ["check", "lab", "--submit"]
    assert "partitions" in dialog.console.text() and not dialog.check_button.is_running()
    qtbot.waitUntil(lambda: dialog.connection.chip.text() == "connected")

    dialog.connection.button.click()
    qtbot.waitUntil(lambda: no_clusters == [])


def test_without_a_login_nothing_is_checked(
    qtbot: QtBot, dialog: ClustersDialog, dialog_answers: DialogRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_name: str) -> None:
        raise ValueError("wrong code")

    monkeypatch.setattr(cluster_access, "log_in", refuse)
    dialog.check_button.click()
    qtbot.waitUntil(lambda: dialog_answers.messages("show_error") == ["wrong code"])
    assert dialog.check_button.isEnabled() and dialog.console.text() == ""


def test_removing_a_cluster_logs_out(
    dialog: ClustersDialog, dialog_answers: DialogRecorder, no_clusters: List[str]
) -> None:
    no_clusters.append("lab")
    dialog_answers.answer("ask_yes_no", False, True)
    dialog.remove()
    assert cluster_names() == ["lab"]
    dialog.remove()
    assert cluster_names() == [] and no_clusters == [] and dialog.name.text() == ""


def test_the_header_belongs_to_the_cluster(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save_cluster(LAB)
    dialog = SlurmHeaderDialog(str(tmp_path / "project"), True, None, LAB)
    qtbot.addWidget(dialog)
    dialog.editor.setPlainText("#SBATCH -A p001\n#SBATCH -o ~/out.txt")
    preview = dialog.preview.toPlainText()
    # the home directory is the one on the cluster
    assert "module load python" in preview and str(Path.home()) not in preview
    dialog.editor.setPlainText("#SBATCH -A p001")
    assert "/work/user/" in dialog.preview.toPlainText()
    assert dialog.save_default_button.isHidden() and dialog.use_default_button.isHidden()

    asked: List[str] = []

    def accept(_cluster: Cluster, text: str) -> Tuple[bool, str]:
        asked.append(text)
        return True, "fine"

    monkeypatch.setattr(cluster_access, "check_job_file", accept)
    dialog.check()
    qtbot.waitUntil(lambda: "Build jobs: accepted. fine" in dialog.check_label.text())
    assert len(asked) == 2

    dialog.save_button.click()
    header = read_header(cluster_directory("lab"))
    assert header is not None and "p001" in header.measurement
    assert json.loads(Path(cluster_directory("lab"), "cluster.json").read_text())["host"] == "user@login"
