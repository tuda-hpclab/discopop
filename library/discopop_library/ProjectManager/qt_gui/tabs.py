# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The names of the tabs of the main window (the keys of :class:`TabHost`)."""

from discopop_library.ProjectManager.services.workflow_status import (
    STAGE_APPLY,
    STAGE_AUTOTUNING,
    STAGE_BUILD,
    STAGE_EDITOR,
    STAGE_EXECUTE,
    STAGE_HOTSPOT,
    STAGE_PATCH_REPAIR,
    STAGE_PATTERN_DETECTION,
    STAGE_PROFILING,
    STAGE_REPORT,
    STAGE_SETUP,
    STAGE_BLOCKER_RESOLUTION,
)

# the tabs are the stages of the workflow (services/workflow_status.py defines the keys, toolkit-free)
TAB_SETUP = STAGE_SETUP
TAB_EDITOR = STAGE_EDITOR
TAB_BUILD = STAGE_BUILD
TAB_PROFILING = STAGE_PROFILING
TAB_EXECUTE = STAGE_EXECUTE
TAB_REPORT = STAGE_REPORT
TAB_APPLY = STAGE_APPLY
TAB_HOTSPOT = STAGE_HOTSPOT
TAB_PATTERN_DETECTION = STAGE_PATTERN_DETECTION
TAB_BLOCKER_RESOLUTION = STAGE_BLOCKER_RESOLUTION
TAB_PATCH_REPAIR = STAGE_PATCH_REPAIR
TAB_AUTOTUNING = STAGE_AUTOTUNING
# the order of the tabs, as in the sidebar: the setup of the project and its configurations first, then the Build
# (compiling is a stage of its own; the stages after it run what it built); hotspots and profiling are measured
# before, and feed into, pattern detection and the autotuner; the blocker resolution follows the pattern detection,
# whose unsure suggestions it hands to an LLM agent (an approval it publishes becomes a suggestion of the later stages);
# patch repair sits between them and the tuner, a suggestion that does not build is one the tuner can only record as a
# failure; Execute measures the configurations
# with or without the suggestions, the report shows the measurements; the last stage writes suggestions into the sources
TAB_ORDER = (
    TAB_SETUP,
    TAB_EDITOR,
    TAB_BUILD,
    TAB_HOTSPOT,
    TAB_PROFILING,
    TAB_PATTERN_DETECTION,
    TAB_BLOCKER_RESOLUTION,
    TAB_PATCH_REPAIR,
    TAB_AUTOTUNING,
    TAB_EXECUTE,
    TAB_REPORT,
    TAB_APPLY,
)

# the stages that work on the selected configuration: the configuration selector is at the top of their pages (and
# nowhere else); Hotspots has a list of its own (measuring several configurations), Pattern Detection works on the
# profiling data, the Blocker Resolution on its unsure suggestions, the Report and the Project Setup on all
# configurations (Apply Suggestions uses the configuration for the autotuner's best combination)
CONFIG_STAGES = (TAB_EDITOR, TAB_BUILD, TAB_PROFILING, TAB_PATCH_REPAIR, TAB_AUTOTUNING, TAB_EXECUTE, TAB_APPLY)

# the workflow sidebar: sections of (tab, title) in display order; the setup first, the results last
NAV_SECTIONS = (
    ("Setup", ((TAB_SETUP, "Project Setup"), (TAB_EDITOR, "Configuration Setup"))),
    (
        "Pipeline",
        (
            (TAB_BUILD, "Build"),
            (TAB_HOTSPOT, "Hotspots"),
            (TAB_PROFILING, "Profiling"),
            (TAB_PATTERN_DETECTION, "Pattern Detection"),
            (TAB_BLOCKER_RESOLUTION, "Blocker Resolution"),
            (TAB_PATCH_REPAIR, "Patch Repair"),
            (TAB_AUTOTUNING, "Autotuning"),
            (TAB_EXECUTE, "Execute"),
        ),
    ),
    ("Results", ((TAB_REPORT, "Report"), (TAB_APPLY, "Apply Suggestions"))),
)
