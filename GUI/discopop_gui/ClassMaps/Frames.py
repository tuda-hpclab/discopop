# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from discopop_gui.Enums.FrameType import FrameType

FramesMap = {
    "Base": FrameType.BASE,
    "MultiFrame": FrameType.MULTI_FRAME,
    "CanvasViewerWithTrees": FrameType.CANVAS_VIEWER_WITH_TREES,
    "TaskGraphViewer": FrameType.TASK_GRAPH_VIEWER,
    "CanvasViewer": FrameType.CANVAS_VIEWER,
}
