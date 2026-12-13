# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from enum import Enum, auto


class FrameType(Enum):
    BASE = auto()
    MULTI_FRAME = auto()
    CANVAS_VIEWER_WITH_TREES = auto()
    TASK_GRAPH_VIEWER = auto()
    CANVAS_VIEWER = auto()
