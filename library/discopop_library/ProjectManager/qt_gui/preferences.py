# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""GUI preferences kept between starts, next to the color theme (same store: ``theme.settings_factory``, which the
tests replace by a temporary file)."""

import json
from typing import Any, Dict

from discopop_library.ProjectManager.qt_gui import theme

_SHOW_EXPERT_KEY = "view/show_expert_stages"
_SLURM_KEY = "autotuning/slurm"


def show_expert_stages() -> bool:
    """Whether the expert stages (Blocker Resolution, Patch Repair) are always shown; off by default."""
    value = theme.settings_factory().value(_SHOW_EXPERT_KEY, False)
    return value is True or str(value).lower() == "true"


def set_show_expert_stages(show: bool) -> None:
    settings = theme.settings_factory()
    settings.setValue(_SHOW_EXPERT_KEY, bool(show))
    settings.sync()


def autotuning_slurm() -> Dict[str, Any]:
    """The last selections in ``slurm_section.SlurmSection``; empty if there are none."""
    try:
        stored = json.loads(str(theme.settings_factory().value(_SLURM_KEY, "{}")))
    except ValueError:
        return {}
    return stored if isinstance(stored, dict) else {}


def set_autotuning_slurm(values: Dict[str, Any]) -> None:
    settings = theme.settings_factory()
    settings.setValue(_SLURM_KEY, json.dumps(values))
    settings.sync()
