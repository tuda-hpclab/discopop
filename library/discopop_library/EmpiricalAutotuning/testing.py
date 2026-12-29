# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""What the tests of the executors share: a small project (fixture ``project``) whose scripts record when they run."""

from pathlib import Path
from typing import Dict, List, Tuple

from discopop_library.EmpiricalAutotuning.executor import Job, JobKind

# suggestion 3 does not build
SUGGESTIONS = (1, 2, 3, 4, 5)


def intervals(project: Path) -> List[Tuple[str, float, float]]:
    """(step, start, end) of every script that ran."""
    started: Dict[str, Tuple[str, float]] = {}
    intervals = []
    for line in (project.parent / "log.txt").read_text().splitlines():
        t, what, step, pid = line.split()
        if what == "start":
            started[pid] = (step, float(t))
        elif pid in started:  # otherwise killed before it wrote its start
            step, start = started.pop(pid)
            intervals.append((step, start, float(t)))
    assert not started, "a script did not end"
    return intervals


def overlaps(first: Tuple[str, float, float], second: Tuple[str, float, float]) -> bool:
    return first[1] < second[2] and second[1] < first[2]


def left_over(project: Path) -> List[str]:
    """The copies and build trees next to the project."""
    trees = project.parent / "proj_discopop_builds"
    copies = [p.name for p in project.parent.iterdir() if p.is_dir() and p not in (project, trees)]
    return sorted(copies + ([p.name for p in trees.iterdir()] if trees.is_dir() else []))


def jobs(kind: JobKind) -> List[Job]:
    return [Job((suggestion,), kind) for suggestion in SUGGESTIONS]
