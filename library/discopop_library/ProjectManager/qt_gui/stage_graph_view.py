# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Draws the stages of an autotuner run (``plots/stage_graph.py``): a box per stage, a tile per job.

The boxes are added when a stage is entered; an event only changes the items it concerns. The view follows the running
stage until the user scrolls away from it.
"""

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPalette, QPen, QResizeEvent, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractSlider,
    QCheckBox,
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QLabel,
    QStackedWidget,
    QStyleOptionGraphicsItem,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.plots.stage_graph import (
    SearchStage,
    StageGraphModel,
    StageJob,
    grid_columns,
    state_color,
    state_symbol,
)
from discopop_library.ProjectManager.qt_gui import widgets

NO_STAGES_TEXT = "Run the autotuner to see the stages of its search here."
SELECT_JOB_TEXT = "Click a job to see its details."

_TILE_WIDTH = 124.0
_TILE_HEIGHT = 44.0
_GAP = 8.0
_PADDING = 12.0
_HEADER_HEIGHT = 46.0
_STAGE_GAP = 44.0
_MIN_STAGE_WIDTH = 190.0
_BADGE = 20.0


class _JobItem(QGraphicsItem):
    """The tile of a job."""

    def __init__(self, model: StageGraphModel, job: StageJob, parent: QGraphicsItem) -> None:
        super().__init__(parent)
        self._model = model
        self.job = job
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh()

    def refresh(self) -> None:
        self.setToolTip(self.job.details())
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-1.5, -1.5, _TILE_WIDTH + 3, _TILE_HEIGHT + 3)

    def paint(self, painter: QPainter, _option: QStyleOptionGraphicsItem, _widget: Optional[QWidget] = None) -> None:
        palette = QGuiApplication.palette()
        color = QColor(state_color(self.job.state))
        rect = QRectF(0, 0, _TILE_WIDTH, _TILE_HEIGHT)
        best = self._model.is_result(self.job)
        frame = palette.color(QPalette.ColorRole.Highlight) if self.isSelected() else widgets.border_color(palette)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(
            QPen(color if best and not self.isSelected() else frame, 2.5 if best or self.isSelected() else 1)
        )
        painter.setBrush(
            widgets.selection_color(palette) if self.isSelected() else palette.color(QPalette.ColorRole.Base)
        )
        painter.drawRoundedRect(rect, 6, 6)

        badge = QRectF(8, (_TILE_HEIGHT - _BADGE) / 2, _BADGE, _BADGE)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(badge)
        painter.setPen(widgets.mark_color(color))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, state_symbol(self.job.state))

        left = badge.right() + 7
        title = QRectF(left, 5, _TILE_WIDTH - left - 6, 17)
        font = QFont(painter.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.ColorRole.Text))
        painter.drawText(title, _LEFT, _elided(painter, self.job.title(), title.width()))
        outcome = self.job.outcome() + (" • best" if best else "")
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.ColorRole.PlaceholderText))
        painter.drawText(title.translated(0, 17), _LEFT, _elided(painter, outcome, title.width()))


_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


def _elided(painter: QPainter, text: str, width: float) -> str:
    return painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(width))


class _StageItem(QGraphicsItem):
    """The box of a stage with the tiles of its jobs, and the arrow from the stage before."""

    def __init__(self, model: StageGraphModel, stage: SearchStage, first: bool) -> None:
        super().__init__()
        self.stage = stage
        self._first = first
        self.jobs = [_JobItem(model, job, self) for job in stage.jobs]
        self.width = 0.0
        self.height = 0.0

    def arrange(self, rows: int) -> None:
        """Place the tiles, row by row."""
        self.prepareGeometryChange()
        columns = grid_columns(len(self.jobs), rows)
        for index, item in enumerate(self.jobs):
            row, column = divmod(index, columns)
            item.setPos(
                _PADDING + column * (_TILE_WIDTH + _GAP),
                _HEADER_HEIGHT + row * (_TILE_HEIGHT + _GAP),
            )
        used_rows = -(-len(self.jobs) // columns)
        self.width = max(_MIN_STAGE_WIDTH, 2 * _PADDING + columns * (_TILE_WIDTH + _GAP) - _GAP)
        self.height = _HEADER_HEIGHT + used_rows * (_TILE_HEIGHT + _GAP) - _GAP + _PADDING

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-_STAGE_GAP, -2, self.width + _STAGE_GAP + 2, self.height + 4)

    def paint(self, painter: QPainter, _option: QStyleOptionGraphicsItem, _widget: Optional[QWidget] = None) -> None:
        palette = QGuiApplication.palette()
        running = self.stage.ended is None and not self.stage.cancelled
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = palette.color(QPalette.ColorRole.Highlight) if running else widgets.border_color(palette)
        painter.setPen(QPen(frame, 1.5))
        painter.setBrush(widgets.surface_color(palette))
        painter.drawRoundedRect(QRectF(0, 0, self.width, self.height), 10, 10)
        if not self._first:
            text = palette.color(QPalette.ColorRole.PlaceholderText)
            painter.setPen(QPen(text, 1.5))
            y, tip = _HEADER_HEIGHT / 2, -5.0
            painter.drawLine(QPointF(5 - _STAGE_GAP, y), QPointF(tip, y))
            painter.drawPolyline([QPointF(tip - 6, y - 5), QPointF(tip, y), QPointF(tip - 6, y + 5)])

        line = QRectF(_PADDING, 6, self.width - 2 * _PADDING, 18)
        font = QFont(painter.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.ColorRole.WindowText))
        painter.drawText(line, _LEFT, _elided(painter, self.stage.title(), line.width()))
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(palette.color(QPalette.ColorRole.PlaceholderText))
        painter.drawText(line.translated(0, 18), _LEFT, _elided(painter, self.stage.summary(), line.width()))


class _GraphicsView(QGraphicsView):
    """The scrollable area; tells its owner about a resize and about scrolling by the user."""

    def __init__(self, owner: "StageGraphView") -> None:
        super().__init__(owner)
        self._owner = owner
        self.setScene(QGraphicsScene(self))
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        # the page shows through (a style sheet would do it as well, but changes the palette of the view)
        self.viewport().setAutoFillBackground(False)
        for bar in (self.horizontalScrollBar(), self.verticalScrollBar()):
            # actionTriggered: the user moved the bar (not setValue)
            bar.actionTriggered.connect(self._scrolled)

    def _scrolled(self, action: int) -> None:
        if action != QAbstractSlider.SliderAction.SliderNoAction.value:
            self._owner.follow_check.setChecked(False)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        before = (self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        super().wheelEvent(event)
        if before != (self.horizontalScrollBar().value(), self.verticalScrollBar().value()):
            self._owner.follow_check.setChecked(False)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._owner.arrange()


class StageGraphView(QWidget):
    """The stage graph with the details of the selected job."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.model = StageGraphModel()
        self._items: List[_StageItem] = []
        self.empty_label = widgets.empty_state_label(NO_STAGES_TEXT)
        self.follow_check = QCheckBox("Follow the running stage")
        self.follow_check.setChecked(True)
        self.follow_check.toggled.connect(lambda _on: self._show_current())
        self.details = QLabel(SELECT_JOB_TEXT)
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.view = _GraphicsView(self)
        self.view.scene().selectionChanged.connect(self._update_details)

        graph = QWidget()
        graph_layout = QVBoxLayout(graph)
        graph_layout.setContentsMargins(0, 0, 0, 0)
        graph_layout.addWidget(self.view, 1)
        bottom = widgets.hbox()
        bottom.addWidget(self.details, 1)
        bottom.addWidget(self.follow_check)
        graph_layout.addLayout(bottom)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.empty_label)
        self.stack.addWidget(graph)
        layout = QVBoxLayout(self)
        layout.addWidget(self.stack)

    # ── content ──────────────────────────────────────────────────────────────

    def set_model(self, model: StageGraphModel) -> None:
        """Show another run, or the same one read again (the selected job stays selected then)."""
        selected = self.selected_job()
        self.model = model
        self._items = []  # clearing the scene deletes them and reports the end of the selection
        scene = self.view.scene()
        scene.clear()
        self._items = [_StageItem(model, stage, first=not number) for number, stage in enumerate(model.stages)]
        for item in self._items:
            scene.addItem(item)
        self._show_graph_or_caption()
        self.arrange()
        if selected is not None:
            self.select_job(*selected)

    def ingest(self, event: Dict[str, Any]) -> None:
        """Take one progress event of the running tuner."""
        known = len(self.model.stages)
        self.model.ingest(event)
        if len(self.model.stages) > known:
            item = _StageItem(self.model, self.model.stages[-1], first=not known)
            self._items.append(item)
            self.view.scene().addItem(item)
            self._show_graph_or_caption()
            self.arrange()
            return
        kind = event.get("event")
        if kind == "result":
            changed = self._items
        elif kind in ("job_state", "stage_finished"):
            changed = [item for item in self._items if item.stage.number == event.get("stage")]
        else:
            return
        for stage in changed:
            stage.update()
            index = event.get("job")
            for job in stage.jobs if index is None else stage.jobs[index : index + 1]:
                job.refresh()
        self._update_details()
        self._show_current()

    # ── layout ───────────────────────────────────────────────────────────────

    def arrange(self) -> None:
        """Place the stages from left to right; their tiles fill the height of the view."""
        free = self.view.viewport().height() - _HEADER_HEIGHT - _PADDING - 2 * _GAP
        rows = max(1, int((free + _GAP) // (_TILE_HEIGHT + _GAP)))
        x = 0.0
        height = 0.0
        for item in self._items:
            item.arrange(rows)
            item.setPos(x, 0)
            x += item.width + _STAGE_GAP
            height = max(height, item.height)
        self.view.setSceneRect(QRectF(-2, -2, max(0.0, x - _STAGE_GAP) + 4, height + 4))
        self._show_current()

    def _show_graph_or_caption(self) -> None:
        self.stack.setCurrentIndex(1 if self.model.stages else 0)

    def _show_current(self) -> None:
        """Scroll to the job that runs, or to the end of the graph."""
        if not self._items or not self.follow_check.isChecked():
            return
        stage = self._items[-1]
        target: QGraphicsItem = next((item for item in stage.jobs if item.job.active), stage)
        if target is stage and stage.jobs:
            waiting = next((item for item in stage.jobs if not item.job.finished), None)
            target = waiting or stage.jobs[-1]
        self.view.ensureVisible(target, int(_PADDING), int(_PADDING))

    # ── selection ────────────────────────────────────────────────────────────

    def selected_job(self) -> Optional[Tuple[int, int]]:
        """The number of the stage and the position in it of the selected job."""
        for item in self._items:
            for index, job in enumerate(item.jobs):
                if job.isSelected():
                    return item.stage.number, index
        return None

    def select_job(self, stage: int, index: int) -> None:
        self.view.scene().clearSelection()
        for item in self._items:
            if item.stage.number == stage and index < len(item.jobs):
                item.jobs[index].setSelected(True)

    def _update_details(self) -> None:
        selected = self.selected_job()
        if selected is None:
            self.details.setText(SELECT_JOB_TEXT)
            return
        stage = self.model.stage(selected[0])
        if stage is not None:
            self.details.setText(stage.name + ": " + stage.jobs[selected[1]].details())
