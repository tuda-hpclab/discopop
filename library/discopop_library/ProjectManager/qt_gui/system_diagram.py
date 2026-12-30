# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The drawing of the window "Set Up System": the host at the left, connected to the other devices at the right."""

from typing import Dict, List, Optional

from PySide6.QtCore import QEvent, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView, QWidget

from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.services.system_setup import FROM_DEVICE, SPEEDUP, TO_DEVICE, SystemDraft

_WIDTH, _HEIGHT, _GAP = 160, 62, 18
_CONNECTION_WIDTH = 130
_BUS_X = _WIDTH + 24
_DEVICE_ID = 0  # the key of an item's data


class _Connection(QGraphicsPathItem):
    """A line which is easier to click than its width."""

    def shape(self) -> QPainterPath:
        stroker = QPainterPathStroker()
        stroker.setWidth(14)
        return stroker.createStroke(self.path())


class SystemDiagram(QGraphicsView):
    """A click on a device or its connection, or an arrow key, selects the device."""

    selected = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setMinimumSize(_WIDTH + _CONNECTION_WIDTH + _WIDTH + 40, 190)
        self.setAccessibleName("Devices of the system")
        self.device_items: Dict[int, QGraphicsItem] = {}
        self.texts: Dict[int, str] = {}
        self._draft: Optional[SystemDraft] = None
        self._selected = -1

    def show_system(self, draft: SystemDraft, selected: int) -> None:
        self._draft, self._selected = draft, selected
        scene = self.scene()
        scene.clear()
        self.device_items, self.texts = {}, {}
        host, *others = draft.device_ids
        height = max(1, len(others)) * (_HEIGHT + _GAP) - _GAP
        host_y = (height - _HEIGHT) / 2
        for index, device_id in enumerate(others):
            y = index * (_HEIGHT + _GAP)
            self._draw_connection(device_id, host_y + _HEIGHT / 2, y + _HEIGHT / 2)
            self._draw_device(device_id, _WIDTH + _CONNECTION_WIDTH, y, f"{_format(draft.get(device_id, SPEEDUP))}x")
        self._draw_device(host, 0, host_y, f"{draft.threads} threads, {_format(draft.get(host, SPEEDUP))}x")
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-8, -8, 8, 8))
        self.ensureVisible(self.device_items[selected], 8, 8)

    def _draw_device(self, device_id: int, x: float, y: float, detail: str) -> None:
        assert self._draft is not None
        enabled = self._draft.is_enabled(device_id)
        name = self._draft.get_name(device_id)
        path = QPainterPath()
        path.addRoundedRect(QRectF(x, y, _WIDTH, _HEIGHT), 10, 10)
        item = self.scene().addPath(
            path, self._pen(device_id), self.palette().alternateBase() if enabled else Qt.BrushStyle.NoBrush
        )
        item.setData(_DEVICE_ID, device_id)
        self.device_items[device_id] = item
        self.texts[device_id] = f"{name}\n{detail if enabled else 'not used'}"
        color = self._text_color(enabled)
        for line, text in enumerate(self.texts[device_id].split("\n")):
            label = self.scene().addSimpleText("")
            font = label.font()
            font.setBold(line == 0)
            label.setFont(font)
            metrics = self.fontMetrics()
            label.setText(metrics.elidedText(text, Qt.TextElideMode.ElideRight, _WIDTH - 32))
            label.setBrush(color)
            label.setPos(x + (_WIDTH - label.boundingRect().width()) / 2, y + 12 + line * 20)
            label.setData(_DEVICE_ID, device_id)

    def _draw_connection(self, device_id: int, host_y: float, y: float) -> None:
        assert self._draft is not None
        path = QPainterPath()
        path.moveTo(_WIDTH, host_y)
        path.lineTo(_BUS_X, host_y)
        path.lineTo(_BUS_X, y)
        path.lineTo(_WIDTH + _CONNECTION_WIDTH, y)
        item = _Connection(path)
        item.setPen(self._pen(device_id))
        item.setData(_DEVICE_ID, device_id)
        # the lines of several devices share a part: the one of the selected device is on top
        item.setZValue(-1 if device_id == self._selected else -2)
        self.scene().addItem(item)
        speeds = [self._draft.get(device_id, field) for field in (TO_DEVICE, FROM_DEVICE)]
        for speed, arrow, offset in zip(speeds, "→←", (-20, 3)):
            if speed is not None:
                label = self.scene().addSimpleText(f"{arrow} {_format_speed(speed)}")
                label.setBrush(self._text_color(self._draft.is_enabled(device_id)))
                label.setPos(_BUS_X + 8, y + offset)
                label.setData(_DEVICE_ID, device_id)

    def _text_color(self, enabled: bool) -> QColor:
        return self.palette().text().color() if enabled else self.palette().placeholderText().color()

    def _pen(self, device_id: int) -> QPen:
        assert self._draft is not None
        if device_id == self._selected:
            pen = QPen(QColor(widgets.ACCENT), 2)
        else:
            pen = QPen(self.palette().mid().color(), 1.2)
        if not self._draft.is_enabled(device_id):
            pen.setStyle(Qt.PenStyle.DashLine)
        return pen

    def mousePressEvent(self, event: QMouseEvent) -> None:
        item = self.itemAt(event.position().toPoint())
        if item is not None and event.button() == Qt.MouseButton.LeftButton:
            self._select(int(item.data(_DEVICE_ID)))
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        steps = {Qt.Key.Key_Up: -1, Qt.Key.Key_Left: -1, Qt.Key.Key_Down: 1, Qt.Key.Key_Right: 1}
        if self._draft is None or event.key() not in steps:
            super().keyPressEvent(event)
            return
        ids: List[int] = self._draft.device_ids
        self._select(ids[max(0, min(len(ids) - 1, ids.index(self._selected) + steps[Qt.Key(event.key())]))])

    def _select(self, device_id: int) -> None:
        if device_id != self._selected:
            self.selected.emit(device_id)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and self._draft is not None:
            self.show_system(self._draft, self._selected)


def _format(value: Optional[float]) -> str:
    return "?" if value is None or value != value else f"{value:.4g}"


def _format_speed(megabytes: float) -> str:
    if megabytes != megabytes:
        return "?"
    return f"{megabytes / 1000:.3g} GB/s" if megabytes >= 1000 else f"{megabytes:.3g} MB/s"
