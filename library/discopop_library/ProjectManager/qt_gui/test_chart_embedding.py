# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The look of the embedded charts: applied by ``redraw`` on top of what the plots drew."""

from PySide6.QtCore import QCoreApplication, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from pytestqt.qtbot import QtBot

from discopop_library.ProjectManager.plots import interaction
from discopop_library.ProjectManager.qt_gui import chart_embedding


def test_redraw_gives_the_axes_the_look_of_the_application(qtbot: QtBot) -> None:
    widget, figure, canvas, _ = chart_embedding.create_canvas()
    qtbot.addWidget(widget)
    ax = figure.add_subplot(111)
    ax.plot([0, 1], [0, 1])
    chart_embedding.redraw(canvas)
    assert not ax.spines["top"].get_visible() and not ax.spines["right"].get_visible()
    assert ax.spines["left"].get_visible() and ax.xaxis.get_gridlines()[0].get_visible()
    # twice is the same as once
    chart_embedding.redraw(canvas)
    assert ax.spines["left"].get_visible() and not ax.spines["top"].get_visible()


def test_an_empty_chart_keeps_only_its_message(qtbot: QtBot) -> None:
    widget, figure, canvas, _ = chart_embedding.create_canvas()
    qtbot.addWidget(widget)
    ax = figure.add_subplot(111)
    interaction.empty_message(ax, "Nothing yet")
    chart_embedding.redraw(canvas)
    assert not any(spine.get_visible() for spine in ax.spines.values())


def test_twin_and_polar_axes(qtbot: QtBot) -> None:
    widget, figure, canvas, _ = chart_embedding.create_canvas()
    qtbot.addWidget(widget)
    ax = figure.add_subplot(121)
    twin = ax.twinx()
    polar = figure.add_subplot(122, projection="polar")
    chart_embedding.redraw(canvas)  # no KeyError for the spines a polar axes lacks
    # the twin's axis is at the right
    assert twin.spines["right"].get_visible() and not twin.spines["left"].get_visible()
    assert ax.spines["left"].get_visible() and not ax.spines["right"].get_visible()
    assert polar.spines["polar"].get_visible()


def test_a_chart_scrolls_if_there_is_no_room_for_it(qtbot: QtBot) -> None:
    chart, _figure, canvas, _toolbar = chart_embedding.create_canvas(toolbar=False)
    area = chart_embedding.ScrollableChart(chart, canvas)
    qtbot.addWidget(area)
    area.set_needed_size(600, 800)
    area.resize(300, 200)
    area.show()
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() > 0 and area.horizontalScrollBar().maximum() > 0)
    # also with the wheel above the chart
    center = QPointF(canvas.rect().center())
    no_button, no_modifier = Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier
    phase = Qt.ScrollPhase.NoScrollPhase
    wheel = QWheelEvent(center, center, QPoint(), QPoint(0, -120), no_button, no_modifier, phase, False)
    QCoreApplication.sendEvent(canvas, wheel)
    assert area.verticalScrollBar().value() > 0
    area.resize(700, 900)
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() == 0)


def test_a_chart_grows_only_up_to_its_maximum_size(qtbot: QtBot) -> None:
    chart, _figure, canvas, _toolbar = chart_embedding.create_canvas(toolbar=False)
    area = chart_embedding.ScrollableChart(chart, canvas)
    qtbot.addWidget(area)
    area.set_needed_size(300, 200, max_width=600, max_height=400)
    area.resize(3000, 1000)
    area.show()
    qtbot.waitUntil(lambda: (chart.width(), chart.height()) == (600, 400))
    # what the chart needs wins
    area.set_needed_size(300, 800, max_width=600, max_height=400)
    qtbot.waitUntil(lambda: (chart.width(), chart.height()) == (600, 800))
