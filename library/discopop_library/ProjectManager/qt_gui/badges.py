# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Filled circles with a symbol for a state. The symbols are drawn: glyphs sit differently in every font, so they would
not be in the center of the circle."""

from typing import Dict, List, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from discopop_library.ProjectManager.qt_gui import widgets

_Points = List[Tuple[float, float]]

# relative to the radius of the circle, whose center is (0, 0)
_LINE_WIDTH = 0.2
_DOT_RADIUS = 0.13
_LINES: Dict[str, List[_Points]] = {
    "✓": [[(-0.42, 0.03), (-0.12, 0.33), (0.42, -0.33)]],
    "✗": [[(-0.3, -0.3), (0.3, 0.3)], [(-0.3, 0.3), (0.3, -0.3)]],
    "!": [[(0, -0.48), (0, 0.1)]],
}
# the triangles have their centroid in the center, which looks centered (the middle of their width does not)
_AREAS: Dict[str, _Points] = {
    "▶": [(-0.26, -0.44), (-0.26, 0.44), (0.52, 0)],
    "▾": [(-0.44, -0.26), (0.44, -0.26), (0, 0.52)],
    "■": [(-0.32, -0.32), (0.32, -0.32), (0.32, 0.32), (-0.32, 0.32)],
}
_DOTS: Dict[str, _Points] = {"…": [(-0.42, 0), (0, 0), (0.42, 0)], "!": [(0, 0.44)], "?": [(0, 0.48)]}
SYMBOLS = {*_LINES, *_AREAS, *_DOTS, "○"}


def draw_badge(painter: QPainter, circle: QRectF, color: QColor, symbol: str) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(circle)

    painter.translate(circle.center())
    painter.scale(circle.width() / 2, circle.height() / 2)
    mark = widgets.mark_color(color)
    painter.setBrush(mark)
    for point in _DOTS.get(symbol, []):
        painter.drawEllipse(QPointF(*point), _DOT_RADIUS, _DOT_RADIUS)
    if symbol in _AREAS:
        painter.drawPolygon([QPointF(*point) for point in _AREAS[symbol]])

    lines = QPainterPath()
    for first, *others in _LINES.get(symbol, []):
        lines.moveTo(*first)
        for point in others:
            lines.lineTo(*point)
    if symbol == "?":
        # from the left over the top to the bottom of a circle, then down
        lines.arcMoveTo(-0.26, -0.54, 0.52, 0.52, 180)
        lines.arcTo(-0.26, -0.54, 0.52, 0.52, 180, -270)
        lines.lineTo(0, 0.14)
    elif symbol == "○":
        lines.addEllipse(QPointF(0, 0), 0.38, 0.38)
    pen = QPen(mark, _LINE_WIDTH)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(lines)
    painter.restore()
