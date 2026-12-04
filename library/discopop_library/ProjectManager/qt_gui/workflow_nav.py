# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The workflow sidebar: the stages of the pipeline with what each one has done, instead of a row of equal tabs.

Every stage shows its title, a badge (✓ done, ! stale, ○ not run, a crossed-out circle: locked) and a line of
detail ("12 suggestions", "sources changed", "needs profiling data"); the stages are grouped into setup, pipeline
and results. A locked stage cannot be selected; its reason is its detail line and tooltip.
"""

from typing import Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.services.workflow_status import StageState, StageStatus

# item data roles
_NAME_ROLE = Qt.ItemDataRole.UserRole
_DETAIL_ROLE = Qt.ItemDataRole.UserRole + 1
_STATE_ROLE = Qt.ItemDataRole.UserRole + 2
_SECTION_ROLE = Qt.ItemDataRole.UserRole + 3
_RUNNING_ROLE = Qt.ItemDataRole.UserRole + 4
_MARK_ROLE = Qt.ItemDataRole.UserRole + 5  # (kind, text) of the pill after the title, or None

# the pills after a title: the recommended next stage (quiet, in the accent color) and a stage that wants attention
# (e.g. blocked loops to check)
MARK_NEXT = "next"
MARK_ATTENTION = "attention"
NEXT_TEXT = "NEXT"
ATTENTION_TEXT = "CHECK"

# the spinner of a running stage: an arc of this many degrees, turned by _SPINNER_STEP every _SPINNER_INTERVAL_MS
_SPINNER_SPAN = 270
_SPINNER_STEP = 30
_SPINNER_INTERVAL_MS = 80
RUNNING_TEXT = "running…"

# glyph and color of the badge; a stage that was not run gets an outlined circle, a locked one an outlined circle
# crossed out at 45 degrees (drawn, not a glyph: a lock emoji needs an emoji font on the host running the GUI, which
# e.g. a host reached by X forwarding often lacks), the others a filled one
BADGES: Dict[Optional[StageState], Tuple[str, str]] = {
    StageState.DONE: ("✓", widgets.STATUS_OK),
    StageState.STALE: ("!", widgets.STATUS_STOP),
    StageState.NOT_RUN: ("", "#9a9a9a"),
    StageState.LOCKED: ("", "#9a9a9a"),
    None: ("", "#9a9a9a"),
}
_BADGE_DIAMETER = 18

# the detail line of a stage whose status has no detail of its own
_STATE_TEXTS: Dict[Optional[StageState], str] = {
    StageState.DONE: "done",
    StageState.STALE: "out of date",
    StageState.NOT_RUN: "not run yet",
    StageState.LOCKED: "locked",
}

_ITEM_HEIGHT = 46
_SECTION_HEIGHT = 26
_BADGE_WIDTH = 26


class _StageDelegate(QStyledItemDelegate):
    """Draws a stage as badge | title over detail, and a section heading as small gray capitals.

    A running stage shows a spinner (an arc turned by ``angle``) in place of its badge.
    """

    angle = 0

    def sizeHint(  # noqa: N802 (Qt's name)
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        height = _SECTION_HEIGHT if index.data(_SECTION_ROLE) else _ITEM_HEIGHT
        return QSize(option.rect.width(), height)

    def paint(
        self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        painter.save()
        try:
            rect: QRect = option.rect  # type: ignore[attr-defined]
            palette: QPalette = option.palette  # type: ignore[attr-defined]
            state = option.state  # type: ignore[attr-defined]
            font = QFont(option.font)  # type: ignore[attr-defined]
            if index.data(_SECTION_ROLE):
                font.setPointSize(max(font.pointSize() - 1, 7))
                font.setBold(True)
                painter.setFont(font)
                painter.setPen(palette.color(QPalette.ColorRole.PlaceholderText))
                painter.drawText(
                    rect.adjusted(12, 6, -8, 0),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    str(index.data(Qt.ItemDataRole.DisplayRole)).upper(),
                )
                return
            enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
            selected = bool(state & QStyle.StateFlag.State_Selected)
            hovered = bool(state & QStyle.StateFlag.State_MouseOver) and enabled
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if enabled and not selected:
                # a stage that can be selected: a faint tile of the page color on the darker sidebar, in a faint frame
                # (a locked stage has none), so the stages read as things to click
                app_palette = QApplication.palette()
                tile = QColor(app_palette.color(QPalette.ColorRole.Window))
                tile.setAlpha(255 if hovered else 120)
                frame = widgets.border_color(app_palette)
                frame.setAlpha(255 if hovered else 110)
                painter.setPen(QPen(frame, 1))
                painter.setBrush(tile)
                painter.drawRoundedRect(QRectF(rect.adjusted(6, 2, -6, -2)).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
            if selected:
                # the selected stage: a light shade of the highlight with a bar in it at the left (as the selected
                # configuration in the selector); from the application's palette: the sidebar's transparent
                # background makes its own base color a transparent black
                background = widgets.selection_color(QApplication.palette())
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(background)
                painter.drawRoundedRect(rect.adjusted(6, 2, -6, -2), 6, 6)
                painter.setBrush(palette.color(QPalette.ColorRole.Highlight))
                painter.drawRoundedRect(QRect(rect.left() + 6, rect.top() + 8, 3, rect.height() - 16), 1.5, 1.5)
            text_color = (
                widgets.accent_text_color(QApplication.palette())
                if selected
                else palette.color(QPalette.ColorRole.WindowText)
            )
            if not enabled:
                text_color = palette.color(QPalette.ColorRole.PlaceholderText)
            state_value = index.data(_STATE_ROLE)
            running = bool(index.data(_RUNNING_ROLE))
            badge, badge_color = BADGES.get(state_value, BADGES[None])
            badge_rect = QRect(rect.left() + 10, rect.top(), _BADGE_WIDTH, rect.height())
            circle = QRect(0, 0, _BADGE_DIAMETER, _BADGE_DIAMETER)
            circle.moveCenter(badge_rect.center())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = QColor(badge_color)
            if running:
                pen = QPen(
                    widgets.accent_text_color(QApplication.palette()) if selected else QColor(widgets.STATUS_BUSY)
                )
                pen.setWidthF(2.2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                # drawArc takes sixteenths of a degree, counter-clockwise: negative angles turn clockwise
                painter.drawArc(circle.adjusted(2, 2, -2, -2), -self.angle * 16, -_SPINNER_SPAN * 16)
            elif state_value == StageState.LOCKED:
                # blocked: the outlined circle of a stage that was not run, crossed out from top left to bottom right
                pen = QPen(text_color if selected else color)
                pen.setWidthF(1.6)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                ring = QRectF(circle.adjusted(2, 2, -2, -2))
                painter.drawEllipse(ring)
                offset = ring.width() / 2 * 0.7071  # cos(45°): the line ends on the circle
                center = ring.center()
                painter.drawLine(
                    QPointF(center.x() - offset, center.y() - offset), QPointF(center.x() + offset, center.y() + offset)
                )
            elif badge:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(circle)
                badge_font = QFont(font)
                badge_font.setBold(True)
                badge_font.setPointSize(max(font.pointSize() - 1, 7))
                painter.setFont(badge_font)
                painter.setPen(QColor("white"))
                painter.drawText(circle, int(Qt.AlignmentFlag.AlignCenter), badge)
            else:
                pen = QPen(text_color if selected else color)
                pen.setWidthF(1.6)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(circle.adjusted(2, 2, -2, -2))

            text_left = badge_rect.right() + 6
            title_rect = QRect(text_left, rect.top() + 5, rect.right() - text_left - 8, rect.height() // 2 - 3)
            mark = index.data(_MARK_ROLE)
            if mark and enabled and not running:
                title_rect.setRight(title_rect.right() - self._paint_mark(painter, title_rect, font, mark, selected))
            detail_rect = QRect(text_left, rect.top() + rect.height() // 2, title_rect.width(), rect.height() // 2 - 5)
            title_font = QFont(font)
            title_font.setBold(selected)
            painter.setFont(title_font)
            painter.setPen(text_color)
            title = str(index.data(Qt.ItemDataRole.DisplayRole))
            painter.drawText(
                title_rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, title_rect.width()),
            )
            detail_font = QFont(font)
            detail_font.setPointSize(max(font.pointSize() - 1, 7))
            painter.setFont(detail_font)
            detail_color = QColor(text_color)
            detail_color.setAlpha(170)
            painter.setPen(detail_color)
            detail = (
                RUNNING_TEXT if running else str(index.data(_DETAIL_ROLE) or "") or _STATE_TEXTS.get(state_value, "")
            )
            painter.drawText(
                detail_rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                painter.fontMetrics().elidedText(detail, Qt.TextElideMode.ElideRight, detail_rect.width()),
            )
        finally:
            painter.restore()

    @staticmethod
    def _paint_mark(painter: QPainter, title_rect: QRect, font: QFont, mark: Tuple[str, str], selected: bool) -> int:
        """A small outlined pill at the right end of the title row; returns the width it took (with a gap)."""
        kind, text = mark
        palette = QApplication.palette()
        if kind == MARK_ATTENTION:
            color = QColor(widgets.STATUS_STOP)
        else:
            color = widgets.accent_text_color(palette)
        mark_font = QFont(font)
        mark_font.setBold(True)
        mark_font.setPointSize(max(font.pointSize() - 2, 6))
        painter.setFont(mark_font)
        width = painter.fontMetrics().horizontalAdvance(text) + 12
        pill = QRect(title_rect.right() - width + 1, title_rect.top() + 2, width, title_rect.height() - 4)
        fill = QColor(color)
        fill.setAlpha(40)
        outline = QColor(color)
        outline.setAlpha(150)
        painter.setPen(QPen(outline, 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(pill).adjusted(0.5, 0.5, -0.5, -0.5), pill.height() / 2, pill.height() / 2)
        painter.setPen(color)
        painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), text)
        return width + 6


class WorkflowNav(QListWidget):
    """The stages as a list; ``stage_selected`` carries the key of the stage the user picked.

    ``sections``: ``(heading, [(key, title), ...])`` in display order.
    """

    stage_selected = Signal(str)

    def __init__(self, sections: Sequence[Tuple[str, Sequence[Tuple[str, str]]]], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._delegate = _StageDelegate(self)
        self.setItemDelegate(self._delegate)
        self._spinner = QTimer(self)
        self._spinner.setInterval(_SPINNER_INTERVAL_MS)
        self._spinner.timeout.connect(self._advance_spinner)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setMouseTracking(True)
        self.setFrameShape(QListWidget.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QListWidget { background: transparent; outline: none; }")
        self._items: Dict[str, QListWidgetItem] = {}
        self._titles: Dict[str, str] = {}
        self._enabled: Dict[str, bool] = {}
        self._locked_reason: Dict[str, str] = {}
        self._recommended: Optional[str] = None
        self._attention: Dict[str, str] = {}
        for heading, stages in sections:
            section = QListWidgetItem(heading)
            section.setData(_SECTION_ROLE, True)
            section.setFlags(Qt.ItemFlag.NoItemFlags)
            self.addItem(section)
            for key, title in stages:
                item = QListWidgetItem(title)
                item.setData(_NAME_ROLE, key)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.addItem(item)
                self._items[key] = item
                self._titles[key] = title
                self._enabled[key] = True
        self.currentItemChanged.connect(self._on_current_changed)
        self.setMinimumWidth(200)
        self.setMaximumWidth(260)

    # --- what the main window asks ---

    def stages(self) -> List[str]:
        return list(self._items)

    def title(self, key: str) -> str:
        return self._items[key].text()

    def default_title(self, key: str) -> str:
        return self._titles[key]

    def detail(self, key: str) -> str:
        return str(self._items[key].data(_DETAIL_ROLE) or "")

    def stage_state(self, key: str) -> Optional[StageState]:
        value = self._items[key].data(_STATE_ROLE)
        return value if isinstance(value, StageState) else None

    def item_tooltip(self, key: str) -> str:
        return self._items[key].toolTip()

    def is_stage_enabled(self, key: str) -> bool:
        return self._enabled[key]

    def current_stage(self) -> str:
        item = self.currentItem()
        return str(item.data(_NAME_ROLE)) if item is not None and item.data(_NAME_ROLE) else ""

    def is_stage_hidden(self, key: str) -> bool:
        return self._items[key].isHidden()

    def visible_stages(self) -> List[str]:
        return [key for key, item in self._items.items() if not item.isHidden()]

    def recommended_stage(self) -> Optional[str]:
        return self._recommended

    def mark_text(self, key: str) -> str:
        """The text of the pill after the title of ``key`` ("" if none)."""
        mark = self._items[key].data(_MARK_ROLE)
        return str(mark[1]) if mark else ""

    # --- changes ---

    def set_stage_hidden(self, key: str, hidden: bool) -> None:
        """Hide / show a stage in the list (the stage keeps its state and can be shown again)."""
        item = self._items[key]
        if item.isHidden() == hidden:
            return
        if hidden and self.currentItem() is item:
            # leaving a hidden stage is the caller's business; just stop selecting it
            self.setCurrentRow(-1)
        item.setHidden(hidden)

    def set_recommended(self, key: Optional[str]) -> None:
        """Mark ``key`` as the recommended next stage (None: no stage)."""
        self._recommended = key
        self._update_marks()

    def set_attention(self, key: str, hint: str) -> None:
        """Mark stage ``key`` as wanting attention, with ``hint`` as its tooltip ("": no mark)."""
        if hint:
            self._attention[key] = hint
        else:
            self._attention.pop(key, None)
        self._update_marks()

    def _update_marks(self) -> None:
        for key, item in self._items.items():
            mark = None
            if key in self._attention:
                mark = (MARK_ATTENTION, ATTENTION_TEXT)
            elif key == self._recommended:
                mark = (MARK_NEXT, NEXT_TEXT)
            if item.data(_MARK_ROLE) != mark:
                item.setData(_MARK_ROLE, mark)
            self._apply_tooltip(key)

    def _apply_tooltip(self, key: str) -> None:
        item = self._items[key]
        if not self._enabled[key]:
            return
        parts = [str(item.data(_DETAIL_ROLE) or "")]
        if key in self._attention:
            parts.append(self._attention[key])
        elif key == self._recommended:
            parts.append("Recommended next step")
        item.setToolTip("\n".join(part for part in parts if part))

    def select_stage(self, key: str) -> None:
        self.setCurrentItem(self._items[key])

    def set_title(self, key: str, title: str) -> None:
        self._items[key].setText(title)

    def set_stage_enabled(self, key: str, enabled: bool, reason: str = "") -> None:
        """A disabled stage cannot be selected; ``reason`` is its detail line and tooltip."""
        item = self._items[key]
        self._enabled[key] = enabled
        self._locked_reason[key] = "" if enabled else reason
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        item.setFlags(flags if enabled else Qt.ItemFlag.NoItemFlags)
        item.setToolTip(reason)
        if not enabled:
            item.setData(_STATE_ROLE, StageState.LOCKED)
            item.setData(_DETAIL_ROLE, reason.splitlines()[-1] if reason else "")

    def set_status(self, key: str, status: StageStatus) -> None:
        """Show ``status``; a stage disabled by its panel keeps its lock and reason."""
        item = self._items[key]
        if not self._enabled[key]:
            return
        item.setData(_STATE_ROLE, status.state)
        item.setData(_DETAIL_ROLE, status.detail)
        self._apply_tooltip(key)

    def set_running(self, key: str, running: bool) -> None:
        """Show a spinner on stage ``key`` while a job of it runs; the timer only runs while some stage does."""
        item = self._items[key]
        if bool(item.data(_RUNNING_ROLE)) == running:
            return
        item.setData(_RUNNING_ROLE, running)
        if any(bool(i.data(_RUNNING_ROLE)) for i in self._items.values()):
            if not self._spinner.isActive():
                self._spinner.start()
        else:
            self._spinner.stop()
            self._delegate.angle = 0

    def is_running(self, key: str) -> bool:
        return bool(self._items[key].data(_RUNNING_ROLE))

    def _advance_spinner(self) -> None:
        self._delegate.angle = (self._delegate.angle + _SPINNER_STEP) % 360
        for key, item in self._items.items():
            if item.data(_RUNNING_ROLE):
                self.update(self.indexFromItem(item))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt's name)
        # a pointing hand over the stages that can be selected (not over headings and locked stages)
        item = self.itemAt(event.position().toPoint())
        clickable = item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def _on_current_changed(self, current: Optional[QListWidgetItem], _previous: Optional[QListWidgetItem]) -> None:
        if current is not None and current.data(_NAME_ROLE):
            self.stage_selected.emit(str(current.data(_NAME_ROLE)))
