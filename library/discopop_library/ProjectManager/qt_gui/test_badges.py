# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.plots import stage_graph
from discopop_library.ProjectManager.qt_gui.badges import SYMBOLS, draw_badge
from discopop_library.ProjectManager.qt_gui.workflow_nav import BADGES

_SIZE = 200


@pytest.mark.parametrize("symbol", sorted(SYMBOLS))
def test_symbols_are_in_the_center(qtbot: QtBot, symbol: str) -> None:
    image = QImage(_SIZE, _SIZE, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.black)
    painter = QPainter(image)
    draw_badge(painter, QRectF(0, 0, _SIZE, _SIZE), QColor("black"), symbol)
    painter.end()
    drawn = [(x, y) for x in range(_SIZE) for y in range(_SIZE) if image.pixelColor(x, y).lightness() > 127]
    assert drawn
    columns, rows = [x for x, _ in drawn], [y for _, y in drawn]
    if symbol in "▶▾":
        middle = sum(columns) / len(drawn), sum(rows) / len(drawn)
    else:
        middle = (min(columns) + max(columns)) / 2, (min(rows) + max(rows)) / 2
    assert middle == pytest.approx((_SIZE / 2, _SIZE / 2), abs=0.03 * _SIZE)


def test_every_state_has_a_symbol_that_can_be_drawn() -> None:
    states = [*stage_graph._STATE_STYLES, "unknown"]
    assert {stage_graph.state_symbol(state) for state in states} <= SYMBOLS
    assert {symbol for symbol, _color in BADGES.values() if symbol} <= SYMBOLS
