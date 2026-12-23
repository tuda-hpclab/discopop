# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Lookup of the reports the ProjectManager generated below ``<project_dir>/reports``."""

import json
import math
import os
from enum import Enum
from typing import Any, List, Optional, Sequence, Tuple

REPORT_PDF_NAME = "full_report.pdf"


class ReportProblem(Enum):
    NO_REPORTS_DIRECTORY = "no reports directory"
    NO_REPORT = "no report"
    NO_PDF = "no pdf"


def find_latest_report_pdf(project_dir: str) -> Tuple[Optional[str], Optional[ReportProblem]]:
    """The PDF of the newest report (the last one in name order), or why there is none."""
    reports_dir = os.path.join(project_dir, "reports")
    if not os.path.exists(reports_dir):
        return None, ReportProblem.NO_REPORTS_DIRECTORY
    report_dirs = sorted(d for d in os.listdir(reports_dir) if os.path.isdir(os.path.join(reports_dir, d)))
    if not report_dirs:
        return None, ReportProblem.NO_REPORT
    pdf_path = os.path.join(reports_dir, report_dirs[-1], REPORT_PDF_NAME)
    if not os.path.exists(pdf_path):
        return None, ReportProblem.NO_PDF
    return pdf_path, None


def results_directory(project_dir: str, machine: str = "") -> str:
    """Where ``execution_results.json`` with the times of ``machine`` is: the name of a cluster, or empty for this
    computer. Times of different machines cannot be compared."""
    return os.path.join(project_dir, "clusters", machine) if machine else project_dir


def results_path(project_dir: str, machine: str = "") -> str:
    return os.path.join(results_directory(project_dir, machine), "execution_results.json")


def measured_clusters(project_dir: str) -> List[str]:
    """The clusters with times of the project."""
    try:
        names = os.listdir(os.path.join(project_dir, "clusters"))
    except OSError:
        return []
    return sorted(name for name in names if os.path.isfile(results_path(project_dir, name)))


def has_execution_results(project_dir: str) -> bool:
    """Whether ``execution_results.json`` records at least one run, i.e. there is something to report."""
    try:
        with open(results_path(project_dir), "r") as f:
            results: Any = json.load(f)
    except (OSError, ValueError):
        return False
    # configuration -> script -> settings -> list of runs
    if not isinstance(results, dict):
        return False
    return any(
        isinstance(scripts, dict)
        and any(
            isinstance(settings, dict) and any(isinstance(runs, list) and runs for runs in settings.values())
            for settings in scripts.values()
        )
        for scripts in results.values()
    )


# ── formatting of the values of the result table ──────────────────────────────

NO_VALUE = "—"


def format_seconds(seconds: Optional[float]) -> str:
    """A time with three significant digits and its unit ("0.123 s", "12.3 s", "123 s", "1230 s"); "—" if missing."""
    if seconds is None or not math.isfinite(seconds):
        return NO_VALUE
    if seconds == 0:
        return "0 s"
    decimals = 2 - math.floor(math.log10(abs(seconds)))
    if decimals > 0:
        return f"{seconds:.{decimals}f} s"
    return f"{round(seconds, decimals):.0f} s"


def format_ratio(value: Optional[float]) -> str:
    """A speedup, efficiency or Amdahl bound with two decimals; "—" if missing."""
    if value is None or not math.isfinite(value):
        return NO_VALUE
    return f"{value:.2f}"


def format_limit(limit: Optional[float]) -> str:
    """An Amdahl limit: "unbounded" for infinity, otherwise like :func:`format_ratio`."""
    if limit is not None and limit == math.inf:
        return "unbounded"
    return format_ratio(limit)


def format_suggestion_ids(ids: Optional[Sequence[Any]]) -> str:
    """Suggestion ids as "3, 7"; "—" for none."""
    if not ids:
        return NO_VALUE
    return ", ".join(str(sid) for sid in ids)
