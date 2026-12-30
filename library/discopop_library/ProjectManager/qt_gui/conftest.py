# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Widget tests of the Qt GUI: offscreen, without modal dialogs.

The platform plugin is chosen when the QApplication is created, so it is set here, before pytest-qt creates it;
``QT_QPA_PLATFORM=xcb`` in the environment runs the tests on a real display instead.

Windows a test leaves open are deleted after it (see ``delete_leftover_widgets``).

A modal dialog would block a test (offscreen it is not even visible). Every function of ``qt_gui/dialogs.py`` is
replaced by a recorder: messages are recorded, questions are answered from ``dialog_answers`` and fail the test
when it has no answer. Any other modal ``exec()`` fails the test as well.
"""

import os
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Tuple

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from discopop_library.ProjectManager.qt_gui import dialogs  # noqa: E402

_QT_GUI_DIR = Path(__file__).parent

_QUESTIONS = {
    "ask_yes_no",
    "ask_action",
    "ask_save_discard",
    "ask_string",
    "ask_choice",
    "ask_open_file",
    "ask_directory",
    "ask_save_file",
    "review_build_changes",
}


def pytest_collection_modifyitems(items: List[pytest.Item]) -> None:
    for item in items:
        if _QT_GUI_DIR in Path(str(item.path)).parents:
            item.add_marker(pytest.mark.qt)


class DialogRecorder:
    """What the code under test showed (``calls``: name, title, message) and the answers it gets."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, str, str]] = []
        self._answers: Dict[str, Deque[Any]] = {}

    def answer(self, name: str, *answers: Any) -> None:
        """Queue the answers the next calls of the question ``name`` (e.g. "ask_yes_no") return."""
        self._answers.setdefault(name, deque()).extend(answers)

    def titles(self, name: Optional[str] = None) -> List[str]:
        return [title for called, title, _ in self.calls if name is None or called == name]

    def messages(self, name: Optional[str] = None) -> List[str]:
        return [message for called, _, message in self.calls if name is None or called == name]

    def make(self, name: str) -> Callable[..., Any]:
        def record(_parent: Any, title: str, message: str = "", *_args: Any, **_kwargs: Any) -> Any:
            self.calls.append((name, title, message))
            if name not in _QUESTIONS:
                return None
            pending = self._answers.get(name)
            if not pending:
                raise AssertionError(f"unexpected dialog {name}({title!r}, {message!r}): queue an answer first")
            return pending.popleft()

        return record


def _no_modal_exec(self: Any, *_args: Any) -> int:
    raise AssertionError(f"a modal {type(self).__name__} was opened; show dialogs through qt_gui.dialogs")


@pytest.fixture(autouse=True)
def dialog_answers(monkeypatch: pytest.MonkeyPatch) -> Iterator[DialogRecorder]:
    recorder = DialogRecorder()
    for name in dialogs.__all__:
        monkeypatch.setattr(dialogs, name, recorder.make(name))
    monkeypatch.setattr(QDialog, "exec", _no_modal_exec)
    monkeypatch.setattr(QMessageBox, "exec", _no_modal_exec)
    yield recorder


@pytest.fixture(autouse=True)
def no_double_click_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests click Run and Stop in quick succession; the guard against double clicks is tested on its own."""
    from discopop_library.ProjectManager.qt_gui import widgets

    monkeypatch.setattr(widgets, "SWITCH_GUARD_S", 0.0)


@pytest.fixture(autouse=True)
def theme_settings_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, qapp: QApplication) -> Iterator[None]:
    """The color theme is stored in a temporary file (never in the user's settings); a test that switched the theme
    leaves the desktop's palette behind."""
    from PySide6.QtCore import QSettings

    from discopop_library.ProjectManager.qt_gui import theme

    path = str(tmp_path / "theme_settings.ini")
    monkeypatch.setattr(theme, "settings_factory", lambda: QSettings(path, QSettings.Format.IniFormat))
    yield
    if theme.current_theme() != theme.THEME_SYSTEM:
        theme.apply_theme(qapp, theme.THEME_SYSTEM)


@pytest.fixture(autouse=True)
def update_settings_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The update settings are stored in a temporary file (never in the user's), and PyPI is never contacted: a
    test that checks for updates replaces ``update_notifier.check_for_updates`` (or the fetch) itself."""
    from discopop_library.tools.update_notifications import update_notifier

    path = tmp_path / "update_settings" / "settings.json"
    monkeypatch.setattr(update_notifier, "settings_path", lambda: str(path))

    def no_network(name: str) -> List[str]:
        raise ConnectionError(f"the tests do not contact PyPI (asked for {name})")

    monkeypatch.setattr(update_notifier, "fetch_release_versions", no_network)
    return path


@pytest.fixture(autouse=True)
def no_measurement_of_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A prediction does not start with it; a test of it replaces the function again."""
    from discopop_library.ProjectManager.services import computer_measurement

    monkeypatch.setattr(computer_measurement, "is_needed", lambda _dot_dp, _threads: False)


@pytest.fixture(autouse=True)
def no_slurm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The commands of Slurm are never started; a test shows a status with ``ExecutionSection.show_status``. The
    default header of the job files is in a temporary directory."""
    from discopop_library.EmpiricalAutotuning.slurm import SlurmStatus
    from discopop_library.EmpiricalAutotuning import slurm_header
    from discopop_library.ProjectManager.qt_gui import execution_section, slurm_header_dialog

    default = str(tmp_path / "default_slurm_header")
    monkeypatch.setattr(slurm_header, "default_header_directory", lambda: default)
    monkeypatch.setattr(slurm_header_dialog, "default_header_directory", lambda: default)
    monkeypatch.setattr(execution_section, "slurm_status", lambda: SlurmStatus(False, "Slurm was not found.", False))


@pytest.fixture(autouse=True)
def no_clusters(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> List[str]:
    """The clusters of the user are not touched, and ssh is never started: there is no connection until a login, which
    succeeds. Returns the names of the clusters with a connection."""
    from discopop_library.Cluster import settings
    from discopop_library.ProjectManager.services import cluster_access

    connected: List[str] = []
    monkeypatch.setattr(settings, "clusters_directory", lambda: str(tmp_path / "clusters_of_the_user"))
    monkeypatch.setattr(cluster_access, "is_connected", lambda name: name in connected)
    monkeypatch.setattr(cluster_access, "log_in", connected.append)
    monkeypatch.setattr(cluster_access, "log_out", connected.remove)
    monkeypatch.setattr(cluster_access, "first_transfer", lambda name, project: None)
    return connected


@pytest.fixture(autouse=True)
def delete_leftover_widgets(qapp: QApplication) -> Iterator[None]:
    """Delete the windows a test left behind, while the application still exists.

    A widget without a parent that only Python holds is otherwise destroyed at interpreter exit, after the
    QApplication, which corrupts the heap ("pure virtual method called", "malloc_consolidate()") at random.
    """
    yield
    for widget in QApplication.topLevelWidgets():
        # hidden, not closed: a close handler asking a question would fail outside the test
        widget.hide()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(autouse=True)
def user_system_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The system of the user is stored in a temporary file, never in the home directory."""
    from discopop_library.discopop_optimizer.classes.system import system_store

    path = tmp_path / "home" / "system.json"
    monkeypatch.setattr(system_store, "user_path", lambda: str(path))
    return path
