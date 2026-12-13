# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from typing import Any, Callable, Dict, List

from matplotlib.axes import Axes
from PySide6.QtCore import QPropertyAnimation, Qt
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from discopop_gui.Objects.Frames.Base import Base
from discopop_gui.Objects.Frames.CanvasViewer import CanvasViewer
from discopop_gui.Objects.Frames.CanvasViewerWithTrees import CanvasViewerWithTrees
from discopop_gui.utils.TaskGraphForGUI import TaskGraphForGUI


class TaskGraphViewer(Base):
    _MAIN_GRAPH_FRAME_ID = 0
    _CONTEXT_GRAPH_FRAME_ID = 1
    _CONTEXT_DEBUG_GRAPH_FRAME_ID = 2
    _CONTEXT_DEBUG_TREE_FRAME_ID = 3

    def __init__(self, parent: QWidget, *args: Any, **kwargs: Any) -> None:
        super().__init__(parent, *args, **kwargs)

        self._frames: Dict[int, Base] = {}
        self._buttons: List[QPushButton] = []
        self._current_frame_id: int | None = None
        self._bottom_expanded = False
        self._expanded_bottom_height = 72

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)

        self._top_area = QWidget(self)
        top_area_layout = QGridLayout(self._top_area)
        top_area_layout.setContentsMargins(0, 0, 0, 0)

        self._top_container = QStackedWidget(self._top_area)
        top_area_layout.addWidget(self._top_container, 0, 0)

        self._bottom_toggle_button = QToolButton(self._top_area)
        self._bottom_toggle_button.setArrowType(Qt.ArrowType.DownArrow)
        self._bottom_toggle_button.setFixedSize(36, 24)
        self._bottom_toggle_button.setToolTip("Show task graph frames")
        self._bottom_toggle_button.clicked.connect(self._toggle_bottom_container)
        top_area_layout.addWidget(
            self._bottom_toggle_button,
            0,
            0,
            alignment=Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
        )

        root_layout.addWidget(self._top_area, 1)

        self._bottom_container = QWidget(self)
        bottom_layout = QHBoxLayout(self._bottom_container)
        bottom_layout.setContentsMargins(4, 0, 4, 0)

        self._button_scroll_area = QScrollArea(self._bottom_container)
        self._button_scroll_area.setWidgetResizable(True)
        self._button_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._button_scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._button_strip = QWidget()
        self._button_strip_layout = QHBoxLayout(self._button_strip)
        self._button_strip_layout.setContentsMargins(0, 0, 0, 0)
        self._button_strip_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._button_scroll_area.setWidget(self._button_strip)
        bottom_layout.addWidget(self._button_scroll_area, 1)

        root_layout.addWidget(self._bottom_container)
        self._bottom_container.setMaximumHeight(0)
        self._bottom_container.setVisible(False)

        self._bottom_animation = QPropertyAnimation(self._bottom_container, b"maximumHeight", self)
        self._bottom_animation.setDuration(180)
        self._bottom_animation.finished.connect(self._finish_bottom_animation)

        self._task_graph: TaskGraphForGUI | None = None

    def _clear_frames(self) -> None:
        for frame in self._frames.values():
            self._top_container.removeWidget(frame)
            frame.deleteLater()

        self._frames.clear()
        self._current_frame_id = None

    def _toggle_bottom_container(self) -> None:
        self._set_bottom_expanded(not self._bottom_expanded, animate=True)

    def _set_bottom_expanded(self, expanded: bool, animate: bool) -> None:
        self._bottom_expanded = expanded
        self._bottom_toggle_button.setArrowType(Qt.ArrowType.UpArrow if expanded else Qt.ArrowType.DownArrow)
        self._bottom_toggle_button.setToolTip("Hide task graph frames" if expanded else "Show task graph frames")

        if expanded:
            self._bottom_container.setVisible(True)

        self._bottom_animation.stop()
        if animate:
            self._bottom_animation.setStartValue(self._bottom_container.maximumHeight())
            self._bottom_animation.setEndValue(self._expanded_bottom_height if expanded else 0)
            self._bottom_animation.start()
        else:
            self._bottom_container.setMaximumHeight(self._expanded_bottom_height if expanded else 0)
            self._bottom_container.setVisible(expanded)

    def _finish_bottom_animation(self) -> None:
        if not self._bottom_expanded:
            self._bottom_container.setVisible(False)

    def _create_plot_frame(self, plotter: Callable[[Axes], None]) -> CanvasViewer:
        frame = CanvasViewer(self._top_container)
        plotter(frame.get_axes())
        return frame

    def _create_context_debug_tree_frame(self, serialized_data: Dict[str, Any] | None = None) -> CanvasViewerWithTrees:
        if serialized_data is None:
            if self._task_graph is None:
                raise ValueError("Task graph is not set. Cannot create context debug tree frame.")
            
            frame = CanvasViewerWithTrees(self._top_container)
            self._task_graph.new_plot_context_debug_graph(frame)
        else:
            frame = CanvasViewerWithTrees(self._top_container)
            frame.deserialize(serialized_data)

        return frame

    def _show_or_create_frame(self, frame_id: int, frame_builder: Callable[[], Base]) -> None:
        frame = self._frames.get(frame_id)

        if frame is None:
            frame = frame_builder()
            self._frames[frame_id] = frame
            self._top_container.addWidget(frame)

        self._top_container.setCurrentWidget(frame)
        self._current_frame_id = frame_id

    def _add_button(self, label: str, callback: Callable[[], None]) -> None:
        button = QPushButton(label, self._button_strip)
        button.clicked.connect(lambda _=False: callback())
        self._button_strip_layout.addWidget(button)
        self._buttons.append(button)

    def add_task_graph(self, task_graph: TaskGraphForGUI, deserializing : bool = False) -> None:
        self._task_graph = task_graph

        self._add_button(
            "Main graph",
            lambda: self._show_or_create_frame(
                self._MAIN_GRAPH_FRAME_ID,
                lambda: self._create_plot_frame(task_graph.plot)
            )
        )

        self._add_button(
            "Context graph",
            lambda: self._show_or_create_frame(
                self._CONTEXT_GRAPH_FRAME_ID,
                lambda: self._create_plot_frame(task_graph.plot_context_graph)
            )
        )

        self._add_button(
            "Context debug graph",
            lambda: self._show_or_create_frame(
                self._CONTEXT_DEBUG_GRAPH_FRAME_ID,
                lambda: self._create_plot_frame(task_graph.plot_context_debug_graph)
            )
        )

        if deserializing:
            return
        
        self._add_button(
            "New context debug graph",
            lambda: self._show_or_create_frame(
                self._CONTEXT_DEBUG_TREE_FRAME_ID,
                lambda: self._create_context_debug_tree_frame()
            )
        )

    def delete_frame(self, frame_id: int) -> None:
        try:
            frame = self._frames.pop(frame_id)
        except KeyError:
            raise KeyError(f"No frame exists with ID {frame_id}.") from None

        self._top_container.removeWidget(frame)
        frame.deleteLater()

        if self._current_frame_id == frame_id:
            remaining_frame_ids = sorted(self._frames)

            if remaining_frame_ids:
                next_frame_id = next(
                    (remaining_id for remaining_id in remaining_frame_ids if remaining_id > frame_id),
                    remaining_frame_ids[0]
                )

                self._top_container.setCurrentWidget(self._frames[next_frame_id])
                self._current_frame_id = next_frame_id

    def serialize(self) -> Dict[str, Any]:
        serialized_data: Dict[str, Any] = {}

        if self._task_graph is not None:
            serialized_data["task_graph"] = self._task_graph.serialize()
        else:
            return {}

        new_context_debug_graph = self._frames.get(self._CONTEXT_DEBUG_TREE_FRAME_ID)

        if new_context_debug_graph is not None:
            serialized_data["new_context_debug_graph"] = new_context_debug_graph.serialize()

        return serialized_data

    def deserialize(self, data: Dict[str, Any]) -> None:
        task_graph = TaskGraphForGUI()
        task_graph.deserialize(False, data["task_graph"])
        self.add_task_graph(task_graph, deserializing=True)

        self._add_button(
            "New context debug graph",
            lambda: self._show_or_create_frame(
                self._CONTEXT_DEBUG_TREE_FRAME_ID,
                lambda: self._create_context_debug_tree_frame(data["new_context_debug_graph"]),
            ),
        )