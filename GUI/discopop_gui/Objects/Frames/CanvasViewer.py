# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from typing import Any

from matplotlib.axes import Axes
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT  # type: ignore
from matplotlib.figure import Figure
from PySide6.QtWidgets import QVBoxLayout, QWidget

from discopop_gui.Objects.Frames.Base import Base


class CanvasViewer(Base):
    def __init__(self, parent: QWidget, *args: Any, **kwargs: Any) -> None:
        super().__init__(parent, *args, **kwargs)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._figure = Figure()
        self._axes = self._figure.add_subplot(111)
        self._canvas = FigureCanvasQTAgg(self._figure)
        self._toolbar = NavigationToolbar2QT(self._canvas, self)

        layout.addWidget(self._canvas, 1)
        layout.addWidget(self._toolbar)

    def get_axes(self) -> Axes:
        return self._axes
