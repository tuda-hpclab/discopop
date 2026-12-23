# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The times of clusters are stored apart from those of this computer (``services/reports.results_directory``)."""

import copy
import json
from pathlib import Path

import pytest

from discopop_library.ProjectManager.qt_gui.testing import make_arguments
from discopop_library.ProjectManager.reports.csv import generate_csv_report
from discopop_library.ProjectManager.services.reports import measured_clusters, results_path
from discopop_library.ProjectManager.utilities.reset import reset_project


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    project_dir = Path(make_arguments(tmp_path).project_dir)
    for machine, seconds in (("", 1.5), ("lab", 2.5)):
        path = Path(results_path(str(project_dir), machine))
        path.parent.mkdir(parents=True, exist_ok=True)
        run = {"applied_suggestions": [], "code": 0, "time": seconds, "thread_count": 1}
        path.write_text(json.dumps({"tiny": {"execute.sh": {"seq_settings.json": [run]}}}))
    (project_dir / "clusters" / "lab" / "par_settings.json").write_text("{}")
    (project_dir / "clusters" / "unused").mkdir()
    return project_dir


def test_a_report_is_about_one_machine(tmp_path: Path, project_dir: Path) -> None:
    assert measured_clusters(str(project_dir)) == ["lab"]
    arguments = copy.copy(make_arguments(tmp_path))
    generate_csv_report(arguments, "here")
    arguments.report_cluster = "lab"
    generate_csv_report(arguments, "there")
    here, there = ["".join(p.read_text() for p in (project_dir / "reports" / t).iterdir()) for t in ("here", "there")]
    assert "1.5" in here and "2.5" not in here and "2.5" in there and "1.5" not in there


def test_a_reset_keeps_the_settings_for_the_cluster(tmp_path: Path, project_dir: Path) -> None:
    arguments = make_arguments(tmp_path)
    arguments.reset_execution_results = True
    reset_project(arguments)
    assert measured_clusters(str(project_dir)) == [] and not Path(results_path(str(project_dir))).exists()
    assert (project_dir / "clusters" / "lab" / "par_settings.json").exists()
