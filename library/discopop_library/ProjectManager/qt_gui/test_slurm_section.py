# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import pytest
from pytestqt.qtbot import QtBot

from discopop_library.EmpiricalAutotuning.slurm import SlurmStatus
from discopop_library.ProjectManager.qt_gui import slurm_section
from discopop_library.ProjectManager.qt_gui.slurm_section import SlurmSection

AVAILABLE = SlurmStatus(True, "partitions: main")


def _section(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, status: SlurmStatus) -> SlurmSection:
    monkeypatch.setattr(slurm_section, "slurm_status", lambda: status)
    section = SlurmSection()
    qtbot.addWidget(section)
    qtbot.waitUntil(lambda: section._status is not None)
    return section


def test_slurm_can_only_be_selected_if_it_is_accessible(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    section = _section(qtbot, monkeypatch, SlurmStatus(False, "Slurm does not answer (sinfo)."))
    assert not section.slurm_radio.isEnabled() and "sinfo" in section.slurm_radio.toolTip()
    assert "sinfo" in section.hint.text()
    assert section.request() is None


def test_without_slurm_nothing_is_said_about_it(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    section = _section(qtbot, monkeypatch, SlurmStatus(False, "Slurm was not found.", False))
    assert not section.slurm_radio.isEnabled() and section.hint.isHidden()


def test_slurm_is_offered_but_never_selected_by_itself(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    section = _section(qtbot, monkeypatch, AVAILABLE)
    assert section.slurm_radio.isEnabled() and section.hint.text() == slurm_section.FOUND_HINT
    assert section.request() is None and section.options.isHidden()

    section.slurm_radio.click()
    assert not section.options.isHidden() and section.hint.isHidden()
    section.set_independent_candidates(False)
    assert section.hint.text() == slurm_section.CHAIN_HINT


def test_the_two_ways_to_divide_exclude_each_other(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    section = _section(qtbot, monkeypatch, AVAILABLE)
    section.slurm_radio.click()
    section.options.setText("-p main ")
    request = section.request()
    assert request is not None and request.max_packages == 4 and request.jobs_per_package is None
    assert request.options == "-p main" and request.shared_builds
    assert not section.candidates.isEnabled() and section.max_parallel.isHidden()

    section.candidates_radio.click()
    section.candidates.setValue(6)
    section.shared_builds.setChecked(False)
    section.build_options.setText("-c 8")
    request = section.request()
    assert request is not None and request.jobs_per_package == 6 and request.max_parallel == 4
    assert not request.shared_builds and request.build_options == ""
    assert section.candidates.isEnabled() and not section.max_jobs.isEnabled()


def test_the_selection_is_remembered_and_falls_back(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    section = _section(qtbot, monkeypatch, AVAILABLE)
    section.slurm_radio.click()
    section.candidates_radio.click()
    section.options.setText("-p main")
    section.request()

    again = _section(qtbot, monkeypatch, AVAILABLE)
    assert again.request() == section.request() is not None

    elsewhere = _section(qtbot, monkeypatch, SlurmStatus(False, "Slurm was not found.", False))
    assert elsewhere.request() is None
    assert elsewhere.hint.text().startswith(slurm_section.FALLBACK_HINT)
    # it was not deselected by the user
    assert _section(qtbot, monkeypatch, AVAILABLE).selected
