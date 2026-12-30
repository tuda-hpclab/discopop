# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
"""The window to explore the cost functions of the prediction: a tree of the functions and loops with their share of
the time of the program, and the influence of the iterations and of parallel loops on it.

Opened from the Autotuning stage. The evaluation is done by ``services/cost_tree.py``.
"""

import math
from typing import Any, Callable, Collection, Dict, List, Mapping, Optional, Set, cast

import numpy
from PySide6.QtCore import QLocale, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.plots import cost_chart
from discopop_library.ProjectManager.plots.cost_chart import format_time
from discopop_library.ProjectManager.qt_gui import chart_embedding, dialogs, widgets
from discopop_library.ProjectManager.qt_gui.job_adapter import start_work
from discopop_library.ProjectManager.services.cost_tree import CostRow, CostTree, Values
from discopop_library.ProjectManager.services.jobs import WorkContext, WorkEvent, WorkFinished

EXPLANATION = (
    "Estimated from the instructions of the profiled run. Change the iterations or the suggestion of a loop to see the "
    "influence on the program. The prediction itself rates the loops by their times in the Hotspots stage, so its "
    "savings differ."
)
SCALING_NOTE = (
    "Assumes loops which only compute, as those of the measurement do: loops limited by the memory scale worse. "
    "The selection is the one for {threads} threads."
)
EXTRAPOLATED = " This computer was measured with up to {measured} threads."
NO_SCALING = "This computer was only measured for {threads} threads, so it is not known how the program scales."
VALUES_ENTERED = (
    "The values of this computer for {threads} threads were entered by hand (Set Up System), so it is not known how "
    "the program scales."
)
MEASURE = "Measure This Computer"
MEASURING = "Measuring…"
MEASURE_TIP = "Takes about 10 seconds, once for all projects. Other programs should not run meanwhile."
SEQUENTIAL = "Sequential"
PARALLEL = "With suggestions"
OTHER_CODE = "other code"
SHOW_SMALL = "Show parts below 0.1 %"
NONE = "none"
_NAME, _ITERATIONS, _SUGGESTION, _SHARE, _SEQUENTIAL, _PARALLEL = range(6)
_HEADERS = ("Function / loop", "Iterations", "Suggestion", "Share", SEQUENTIAL, PARALLEL)
_ROW_ROLE = Qt.ItemDataRole.UserRole
# at the start, the tree is expanded to the parts taking at least this share of the time
_INITIAL_SHARE = 0.05
_INITIAL_DEPTH = 12
_SMALL_SHARE = 0.001
_MIN_NAME_PX = 260
_MAX_ITERATIONS = 2_000_000_000
_SLIDER_STEPS = 1000
_MAX_THREADS = 4096
_SLIDER_DELAY_MS = 30


def _get_share_color(share: float) -> QColor:
    """From green (0 %) over yellow to red (100 %). The root spreads the small shares, which most rows have; the
    transparency keeps the text readable with a light and a dark theme."""
    hue = 120 * (1 - math.sqrt(min(max(share, 0.0), 1.0)))
    return QColor.fromHsv(round(hue), 200, 220, 110)


class CostTreeWindow(QDialog):
    """Non-modal, deleted when closed. Nothing is saved."""

    def __init__(
        self,
        tree: CostTree,
        measure: Optional[Callable[[], Dict[str, Any]]] = None,
        is_busy: Callable[[], bool] = lambda: False,
        on_measured: Callable[[], object] = lambda: None,
        parent: Optional[QWidget] = None,
    ) -> None:
        """``measure`` measures how parallel loops scale on this computer, stores and returns the models of the loops;
        it runs in another thread. None: the values were entered by hand and shall be kept. ``is_busy``: whether
        something runs whose measurements this would disturb."""
        super().__init__(parent)
        self.setWindowTitle("Cost Functions")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowFlag(Qt.WindowType.Window)
        self.resize(1300, 860)
        self.setMinimumSize(900, 680)
        self.cost_tree = tree
        self.iterations: Dict[int, int] = {}  # the changed ones
        self.options: Set[int] = set(tree.selection)
        self.threads = tree.threads  # for which the costs in the tree are evaluated
        # the loop which is shown below; a selected function does not replace it
        self.loop = tree.get_most_important_loop(tree.selection)
        self._measure = measure
        self._is_busy = is_busy
        self._on_measured = on_measured
        self._versions: List[Values] = []

        explanation = widgets.caption_label(EXPLANATION)
        explanation.setWordWrap(True)
        self.summary = widgets.heading_label("")
        self.reset_options_button = widgets.create_button(
            "Reset Suggestions",
            self.reset_options,
            tooltip="Back to the predicted selection; the changed iterations are kept",
        )
        self.reset_button = widgets.create_button(
            "Reset", self.reset, tooltip="Back to the profiled iterations, the predicted selection and its threads"
        )
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Find a function or loop, e.g. lulesh.cc:1495")
        self.find_edit.setClearButtonEnabled(True)
        self.find_edit.returnPressed.connect(self.find_next)
        self.find_edit.textChanged.connect(self._forget_matches)
        self.find_label = widgets.caption_label("")
        self._matches: List[List[int]] = []
        self._match = -1

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(_HEADERS))
        self.tree.setHeaderLabels(list(_HEADERS))
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(12)  # calls are nested deeply
        header = self.tree.header()
        header.setStretchLastSection(False)
        for column in range(1, len(_HEADERS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
            if column != _SUGGESTION:
                self.tree.headerItem().setTextAlignment(
                    column, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
        header.geometriesChanged.connect(self._fit_name_column)
        self.tree.itemExpanded.connect(self._add_children)
        self.tree.currentItemChanged.connect(lambda item, _previous: self._select(item))

        self.canvas_widget, self.figure, self.canvas, _toolbar = chart_embedding.create_canvas(toolbar=False)
        self.canvas_widget.setMinimumSize(320, 200)
        splitter = QSplitter()
        splitter.addWidget(self._build_tree_side())
        splitter.addWidget(self._build_plot_side())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([780, 520])
        splitter.splitterMoved.connect(lambda _position, _index: self._fit_name_column())
        self._build_loop_card()
        self.banner = widgets.WarningBanner()
        for button in [
            *splitter.findChildren(QPushButton),
            self.measure_button,
            self.reset_options_button,
            self.reset_button,
        ]:
            button.setAutoDefault(False)  # Enter searches
        layout = QVBoxLayout(self)
        layout.addLayout(widgets.hbox(self.summary, None, self.reset_options_button, self.reset_button))
        layout.addWidget(explanation)
        layout.addWidget(self.banner)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.loop_card)
        self.reset()

    def _build_tree_side(self) -> QWidget:
        side = QWidget()
        find_row = widgets.hbox(self.find_edit, widgets.create_button("Find Next", self.find_next), self.find_label)
        find_row.setStretch(0, 1)
        self.small_check = QCheckBox(SHOW_SMALL)
        self.small_check.toggled.connect(lambda _on: self._hide_small_parts(self._root()))
        layout = widgets.vbox(find_row, self.tree, self.small_check)
        layout.setStretch(1, 1)
        side.setLayout(layout)
        return side

    def _build_plot_side(self) -> QWidget:
        self.plot_side = QWidget()
        self.scaling_label = widgets.caption_label("")
        self.scaling_label.setWordWrap(True)
        self.measure_button = widgets.create_button(MEASURE, self._start_measurement, tooltip=MEASURE_TIP)
        self.threads_slider = QSlider(Qt.Orientation.Horizontal)
        self.threads_slider.setRange(0, _SLIDER_STEPS)
        self.threads_slider.setPageStep(_SLIDER_STEPS // 20)
        self.threads_slider.valueChanged.connect(self._move_threads_slider)
        self._threads_timer = QTimer(self)
        self._threads_timer.setSingleShot(True)
        self._threads_timer.setInterval(_SLIDER_DELAY_MS)
        self._threads_timer.timeout.connect(lambda: self._change_threads(self.threads_spin.value()))
        self.threads_spin: QSpinBox = QSpinBox()
        self.threads_spin.setRange(1, _MAX_THREADS)
        self.threads_spin.setKeyboardTracking(False)
        self.threads_spin.setMinimumWidth(80)
        self.threads_spin.valueChanged.connect(self._change_threads)
        self.predicted_label = widgets.caption_label(f"predicted: {self.cost_tree.threads}")
        threads_row = widgets.hbox(
            QLabel("Threads:"), self.threads_slider, self.threads_spin, self.predicted_label, spacing=10
        )
        threads_row.setStretch(1, 1)
        self.threads_row = QWidget()
        self.threads_row.setToolTip("Of the times in the tree and the marked point of the plot")
        self.threads_row.setLayout(threads_row)
        layout = widgets.vbox(
            self.canvas_widget, self.threads_row, self.scaling_label, widgets.hbox(self.measure_button, None)
        )
        layout.setStretch(0, 1)
        self.plot_side.setLayout(layout)
        return self.plot_side

    def _build_loop_card(self) -> None:
        """The selected loop: what can be changed on the left, its cost function on the right."""
        self.loop_label = widgets.heading_label("")
        self.iterations_slider = QSlider(Qt.Orientation.Horizontal)
        self.iterations_slider.setRange(0, _SLIDER_STEPS)
        self.iterations_slider.setPageStep(_SLIDER_STEPS // 20)
        self.iterations_slider.valueChanged.connect(self._move_slider)
        # a drag moves the slider faster than a large tree can follow
        self._slider_timer = QTimer(self)
        self._slider_timer.setSingleShot(True)
        self._slider_timer.setInterval(_SLIDER_DELAY_MS)
        self._slider_timer.timeout.connect(lambda: self._change_iterations(self.iterations_spin.value()))
        self.iterations_spin: QSpinBox = QSpinBox()
        self.iterations_spin.setRange(1, _MAX_ITERATIONS)
        self.iterations_spin.setGroupSeparatorShown(True)
        self.iterations_spin.setLocale(QLocale(QLocale.Language.English))  # as in the rest of the window
        self.iterations_spin.setKeyboardTracking(False)
        self.iterations_spin.setMinimumWidth(130)
        self.iterations_spin.valueChanged.connect(self._change_iterations)
        self.profiled_label = widgets.caption_label("")
        self.linked_check = QCheckBox()
        self.linked_check.setToolTip("Loops with equal counts often depend on the same size of the input.")
        self.option_combo = QComboBox()
        self.option_combo.setMinimumWidth(220)
        self.option_combo.currentIndexChanged.connect(self._change_option)
        self.formula_label = QLabel()
        self.formula_label.setWordWrap(True)
        self.formula_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.formula_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        controls = QGridLayout()
        controls.setColumnStretch(1, 1)
        controls.setHorizontalSpacing(12)
        iterations = widgets.hbox(self.iterations_slider, self.iterations_spin, self.profiled_label, spacing=10)
        iterations.setStretch(0, 1)
        controls.addWidget(QLabel("Iterations:"), 0, 0)
        controls.addLayout(iterations, 0, 1)
        controls.addWidget(self.linked_check, 1, 1)
        controls.addWidget(QLabel("Suggestion:"), 2, 0)
        controls.addLayout(widgets.hbox(self.option_combo, None), 2, 1)
        columns = widgets.hbox(controls, self.formula_label, spacing=24)
        columns.setStretch(0, 3)
        columns.setStretch(1, 2)
        self.loop_card: widgets.FormSection = widgets.FormSection()
        self.loop_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.loop_card.add_widget(self.loop_label)
        self.loop_card.add_widget(columns)

    def reset(self) -> None:
        """Back to the iterations of the profiled run, the predicted selection and its threads."""
        self._threads_timer.stop()
        self.threads = self.cost_tree.threads
        self.iterations = {}
        self.options = set(self.cost_tree.selection)
        self._evaluate()
        self.tree.clear()
        root = self._create_item(self.cost_tree.get_root(self._versions))
        self.tree.addTopLevelItem(root)
        self._expand_expensive(root, _INITIAL_SHARE * max(self._row(root).costs), _INITIAL_DEPTH)
        self._show_summary()
        self._show_loop()
        self._draw_chart()

    def reset_options(self) -> None:
        self.options = set(self.cost_tree.selection)
        self._refresh()

    def _expand_expensive(self, item: QTreeWidgetItem, minimum: float, depth: int) -> None:
        if depth == 0 or max(self._row(item).costs) < minimum:
            return
        item.setExpanded(True)
        for child in self._node_items(item):
            self._expand_expensive(child, minimum, depth - 1)

    def _evaluate(self) -> None:
        self._versions = [
            self.cost_tree.evaluate((), self.iterations, self.threads),
            self.cost_tree.evaluate(self.options, self.iterations, self.threads),
        ]

    # --- the tree -----------------------------------------------------------------------------------------------------

    @staticmethod
    def _row(item: QTreeWidgetItem) -> CostRow:
        row = item.data(_NAME, _ROW_ROLE)
        assert isinstance(row, CostRow)
        return row

    def _root(self) -> QTreeWidgetItem:
        return cast(QTreeWidgetItem, self.tree.topLevelItem(0))

    @staticmethod
    def _node_items(item: QTreeWidgetItem) -> List[QTreeWidgetItem]:
        """Without the row of the other code."""
        children = [cast(QTreeWidgetItem, item.child(index)) for index in range(item.childCount())]
        return [child for child in children if isinstance(child.data(_NAME, _ROW_ROLE), CostRow)]

    def _create_item(self, row: CostRow) -> QTreeWidgetItem:
        item = QTreeWidgetItem()
        node = self.cost_tree.nodes[row.node]
        item.setText(_NAME, node.name)
        item.setToolTip(_NAME, node.name)
        for column in (_ITERATIONS, _SHARE, _SEQUENTIAL, _PARALLEL):
            item.setTextAlignment(column, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if self.cost_tree.has_children(row.node):
            # the children are added when they are shown: a function appears below each of its callers
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        self._show_row(item, row)
        return item

    def _show_row(self, item: QTreeWidgetItem, row: CostRow) -> None:
        item.setData(_NAME, _ROW_ROLE, row)
        node = self.cost_tree.nodes[row.node]
        if node.is_loop:
            item.setText(_ITERATIONS, f"{self.iterations.get(node.id, node.iterations):,}")
            font = QFont(item.font(_ITERATIONS))
            font.setBold(node.id in self.iterations)
            item.setFont(_ITERATIONS, font)
            option = self._active_option(node.id)
            if option is not None:
                item.setText(_SUGGESTION, self._describe_option(option))
            else:
                item.setText(_SUGGESTION, f"({len(node.options)} available)" if node.options else "")
        self._show_costs(item, row.costs)

    def _show_costs(self, item: QTreeWidgetItem, costs: Any) -> None:
        total = self.cost_tree.get_total(self._versions[0])
        item.setText(_SHARE, f"{costs[0] / total:.1%}" if total else "")
        item.setBackground(_SHARE, _get_share_color(costs[0] / total) if total else QBrush())
        item.setText(_SEQUENTIAL, format_time(costs[0]))
        item.setText(_PARALLEL, format_time(costs[1]))

    def _add_children(self, item: QTreeWidgetItem) -> None:
        if item.childCount():
            return
        row = self._row(item)
        rows = self.cost_tree.get_children(row, self._versions)
        item.addChildren([self._create_item(child) for child in rows])
        if not rows:
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator)
            return
        other = QTreeWidgetItem([OTHER_CODE])
        for column in (_SHARE, _SEQUENTIAL, _PARALLEL):
            other.setTextAlignment(column, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        other.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.addChild(other)
        self._show_other_code(item, rows)

    def _show_other_code(self, item: QTreeWidgetItem, rows: List[CostRow]) -> None:
        """What the children leave of the costs of ``item``."""
        costs = self._row(item).costs
        rest = [max(0.0, cost - sum(row.costs[i] for row in rows)) for i, cost in enumerate(costs)]
        other = cast(QTreeWidgetItem, item.child(item.childCount() - 1))
        other.setData(_NAME, _ROW_ROLE, tuple(rest))
        self._hide_small_parts(item, recursive=False)

    def _hide_small_parts(self, item: QTreeWidgetItem, recursive: bool = True) -> None:
        """They are counted as other code then."""
        if not item.childCount():
            return
        minimum = (
            0.0 if self.small_check.isChecked() else _SMALL_SHARE * max(map(self.cost_tree.get_total, self._versions))
        )
        other = cast(QTreeWidgetItem, item.child(item.childCount() - 1))
        costs = list(other.data(_NAME, _ROW_ROLE))
        hidden = 0
        for child in self._node_items(item):
            child_costs = self._row(child).costs
            child.setHidden(bool(max(child_costs) < minimum) and not self._holds_current(child))
            if child.isHidden():
                hidden += 1
                costs = [cost + child_cost for cost, child_cost in zip(costs, child_costs)]
            elif recursive:
                self._hide_small_parts(child)
        other.setText(_NAME, OTHER_CODE + (f" and {hidden} small part{'' if hidden == 1 else 's'}" if hidden else ""))
        self._show_costs(other, costs)
        # less is due to rounding
        other.setHidden(bool(max(costs) <= 1e-9 * max(self._row(item).costs)))

    def _holds_current(self, item: QTreeWidgetItem) -> bool:
        current = self.tree.currentItem()
        while current is not None and current is not item:
            current = current.parent()
        return current is not None

    def _fit_name_column(self) -> None:
        """The names get the rest of the width, but stay readable in a narrow window."""
        others = sum(self.tree.columnWidth(column) for column in range(1, len(_HEADERS)))
        width = max(_MIN_NAME_PX, self.tree.viewport().width() - others)
        if self.tree.columnWidth(_NAME) != width:
            self.tree.setColumnWidth(_NAME, width)

    def _update_item(self, item: QTreeWidgetItem, row: CostRow) -> None:
        """Show the current costs; the order of the rows does not change while the user edits them."""
        self._show_row(item, row)
        if not item.childCount():
            return
        rows = self.cost_tree.get_children(row, self._versions)
        remaining = {child.node: child for child in rows}
        nothing = CostRow(0, (0.0, 0.0), ((0.0, 0.0), (0.0, 0.0)))
        for child in self._node_items(item):
            node = self._row(child).node
            self._update_item(child, remaining.pop(node, CostRow(node, nothing.costs, nothing.weights)))
        for new in remaining.values():
            item.insertChild(item.childCount() - 1, self._create_item(new))
        self._show_other_code(item, rows)

    def _refresh(self) -> None:
        self._evaluate()
        self._update_item(self._root(), self.cost_tree.get_root(self._versions))
        self._show_summary()
        self._show_loop()
        self._draw_chart()

    def _show_summary(self) -> None:
        sequential, parallel = (self.cost_tree.get_total(version) for version in self._versions)
        speedup = f" ({sequential / parallel:.2f}x)" if parallel else ""
        self.summary.setText(
            f"Estimated time: sequential {format_time(sequential)} → with {len(self.options)} "
            f"suggestion{'' if len(self.options) == 1 else 's'} {format_time(parallel)}{speedup} "
            f"on {self.threads} thread{'' if self.threads == 1 else 's'}"
        )
        has_other_options = self.options != self.cost_tree.selection
        self.reset_options_button.setEnabled(has_other_options)
        self.reset_button.setEnabled(
            bool(self.iterations) or has_other_options or self.threads != self.cost_tree.threads
        )
        nested = self.cost_tree.get_nested(self.options)
        self.banner.setVisible(bool(nested))
        if nested:
            outer, inner = (self.cost_tree.nodes[node].name for node in nested[0])
            more = f" and {len(nested) - 1} more" if len(nested) > 1 else ""
            self.banner.set_message(
                "The estimate is too low",
                f"{inner} is executed inside of the parallel loop {outer}{more}. OpenMP does not use more threads for "
                "nested parallel loops by default, but the cost functions multiply their speedups.",
            )

    # --- the selected loop --------------------------------------------------------------------------------------------

    def _select(self, item: Optional[QTreeWidgetItem]) -> None:
        row = item.data(_NAME, _ROW_ROLE) if item is not None else None
        if not isinstance(row, CostRow) or not self.cost_tree.nodes[row.node].is_loop or row.node == self.loop:
            return
        if self._slider_timer.isActive():
            # the last position of the slider belongs to the loop shown until now
            self._slider_timer.stop()
            self._change_iterations(self.iterations_spin.value())
        self.loop = row.node
        with QSignalBlocker(self.linked_check):
            self.linked_check.setChecked(False)
        self._show_loop()

    def _get_linked(self, loop: int) -> List[int]:
        """The other loops with the same number of iterations in the profiled run."""
        nodes = self.cost_tree.nodes
        return [n.id for n in nodes.values() if n.is_loop and n.iterations == nodes[loop].iterations and n.id != loop]

    def _get_iterations(self, loop: int) -> int:
        return self.iterations.get(loop, self.cost_tree.nodes[loop].iterations)

    def _show_loop(self) -> None:
        self.loop_card.setVisible(self.loop is not None)
        if self.loop is None:
            return
        node = self.cost_tree.nodes[self.loop]
        self.loop_label.setText("Loop " + node.name)
        with QSignalBlocker(self.iterations_spin):
            self.iterations_spin.setValue(self._get_iterations(node.id))
        if not self.iterations_slider.isSliderDown():  # several positions can stand for the same number
            with QSignalBlocker(self.iterations_slider):
                self.iterations_slider.setValue(self._to_position(self._get_iterations(node.id)))
        self.profiled_label.setText(f"profiled: {node.iterations:,}")
        self.profiled_label.setToolTip("Per execution of the loop")
        count = len(self._get_linked(node.id))
        self.linked_check.setVisible(count > 0)
        self.linked_check.setText(
            f"Also change the {f'{count} other loops' if count > 1 else 'other loop'} with {node.iterations:,} "
            "profiled iterations"
        )
        with QSignalBlocker(self.option_combo):
            self.option_combo.clear()
            self.option_combo.addItem(NONE, None)
            for option in node.options:
                self.option_combo.addItem(self._describe_option(option.id), option.id)
            self.option_combo.setCurrentIndex(max(0, self.option_combo.findData(self._active_option(node.id))))
        self.option_combo.setEnabled(bool(node.options))
        self.formula_label.setText(self._describe_costs(node.id))

    def _describe_costs(self, loop: int) -> str:
        """The cost function of one execution of the loop with the current values."""
        lines = []
        for title, values in zip((SEQUENTIAL, PARALLEL), self._versions):
            count, body, inner = values[f"n{loop}"], values[f"p{loop}"], values[f"s{loop}"]
            factor, overhead = values[f"m{loop}"], values[f"o{loop}"]
            text = f"{count:,} iterations · {format_time(body)}"
            active = self._active_option(loop)
            has_model = active is not None and self.cost_tree.get_option(active).type in self.cost_tree.models
            if factor != 1:
                source = "threads" if has_model else "speedup"
                if active is not None and round(1 / factor) == count < self._get_speedup(active):
                    source = "one iteration per thread"
                text += f" / {1 / factor:.3g} ({source})"
            if overhead:
                text += f" + {format_time(overhead)} ({'overhead' if has_model else 'start-up'})"
            if inner:
                text += f" + {format_time(count * inner)} (sequential part)"
            result = count * body * factor + overhead + count * inner
            lines.append(f"<b>{title}:</b> {text} = {format_time(result)}")
        return "One execution of the loop<br>" + "<br>".join(lines)

    def _active_option(self, loop: int) -> Optional[int]:
        return next((o.id for o in self.cost_tree.nodes[loop].options if o.id in self.options), None)

    def _get_speedup(self, option_id: int) -> float:
        """Of a loop with enough iterations for all threads."""
        option = self.cost_tree.get_option(option_id)
        return self.threads if option.type in self.cost_tree.models else option.speedup

    def _describe_option(self, option_id: int) -> str:
        option = self.cost_tree.get_option(option_id)
        return f"{option.suggestion} {option.label}"

    def _slider_maximum(self) -> int:
        """The profiled count is in the upper half of the slider, for small loops as well."""
        assert self.loop is not None
        return min(_MAX_ITERATIONS, max(1000, 100 * self.cost_tree.nodes[self.loop].iterations))

    def _to_position(self, iterations: int) -> int:
        """Logarithmic: the counts of the loops differ by orders of magnitude."""
        return round(_SLIDER_STEPS * math.log(max(1, iterations)) / math.log(self._slider_maximum()))

    def _move_slider(self, position: int) -> None:
        if self.loop is None:
            return
        profiled = self.cost_tree.nodes[self.loop].iterations
        iterations = round(self._slider_maximum() ** (position / _SLIDER_STEPS))
        if abs(position - self._to_position(profiled)) <= _SLIDER_STEPS // 100:
            iterations = profiled  # easy to return to
        with QSignalBlocker(self.iterations_spin):
            self.iterations_spin.setValue(iterations)
        if not self._slider_timer.isActive():
            self._slider_timer.start()

    def _change_iterations(self, value: int) -> None:
        if self.loop is None:
            return
        for loop in [self.loop] + (self._get_linked(self.loop) if self.linked_check.isChecked() else []):
            if value == self.cost_tree.nodes[loop].iterations:
                self.iterations.pop(loop, None)
            else:
                self.iterations[loop] = value
        self._refresh()

    def _change_option(self, _index: int) -> None:
        if self.loop is None:
            return
        self.options -= {option.id for option in self.cost_tree.nodes[self.loop].options}
        option = self.option_combo.currentData()
        if option is not None:
            self.options.add(int(option))
        self._refresh()

    # --- the plot -----------------------------------------------------------------------------------------------------

    def _draw_chart(self) -> None:
        tree = self.cost_tree
        self.plot_side.setVisible(bool(tree.loop_by_option))
        if not tree.loop_by_option:
            return
        maximum = tree.max_threads
        self._show_threads(maximum)
        # the plot grows with the threads beyond the measured ones
        counts = (
            [tree.threads]
            if maximum is None
            else cost_chart.get_thread_counts(max(maximum, self.threads), self.threads)
        )
        threads = numpy.array(counts)

        def get_curves(options: Collection[int], iterations: Mapping[int, int]) -> List[Any]:
            return [tree.get_total(tree.evaluate(active, iterations, threads)) for active in ((), options)]

        is_changed = bool(self.iterations) or self.options != tree.selection
        cost_chart.render_scaling(
            self.figure,
            counts,
            list(zip((SEQUENTIAL, PARALLEL), get_curves(self.options, self.iterations))),
            get_curves(tree.selection, {}) if is_changed else [],
            self.threads,
            maximum or tree.threads,
        )
        chart_embedding.redraw(self.canvas)
        text = SCALING_NOTE if maximum else VALUES_ENTERED if self._measure is None else NO_SCALING
        if maximum is not None and self.threads > maximum:
            text += EXTRAPOLATED
        self.scaling_label.setText(text.format(threads=tree.threads, measured=maximum))
        self.measure_button.setVisible(maximum is None and self._measure is not None)

    def _show_threads(self, measured: Optional[int]) -> None:
        """Without formulas, only the threads of the prediction are known."""
        self.threads_row.setVisible(measured is not None)
        with QSignalBlocker(self.threads_spin):
            self.threads_spin.setValue(self.threads)
        if not self.threads_slider.isSliderDown():  # several positions can stand for the same number
            with QSignalBlocker(self.threads_slider):
                self.threads_slider.setValue(
                    round(_SLIDER_STEPS * math.log(self.threads) / math.log(self._threads_slider_maximum()))
                )

    def _threads_slider_maximum(self) -> int:
        return min(_MAX_THREADS, max(128, 4 * (self.cost_tree.max_threads or 1)))

    def _move_threads_slider(self, position: int) -> None:
        with QSignalBlocker(self.threads_spin):
            self.threads_spin.setValue(round(self._threads_slider_maximum() ** (position / _SLIDER_STEPS)))
        if not self._threads_timer.isActive():
            self._threads_timer.start()

    def _change_threads(self, threads: int) -> None:
        if threads != self.threads:
            self.threads = threads
            self._refresh()

    def _start_measurement(self) -> None:
        measure = self._measure
        if measure is None:
            return
        if self._is_busy():
            dialogs.show_error(self, MEASURE, "Wait until the running prediction, measurement or search has ended.")
            return
        self.measure_button.setEnabled(False)
        self.measure_button.setText(MEASURING)

        def show(event: WorkEvent) -> None:
            if not isinstance(event, WorkFinished):
                return
            self.measure_button.setEnabled(True)
            self.measure_button.setText(MEASURE)
            if event.error is not None:
                dialogs.show_error(self, MEASURE, "This computer could not be measured: " + event.error)
                return
            self.cost_tree.set_models(event.result)
            self._refresh()
            self._on_measured()
            if self.cost_tree.max_threads is None:
                dialogs.show_error(
                    self, MEASURE, f"The prediction uses {self.cost_tree.threads} threads, more than there are CPUs."
                )

        def work(_context: WorkContext) -> Dict[str, Any]:
            return measure()

        start_work(self, work, show)

    # --- the search ---------------------------------------------------------------------------------------------------

    def _forget_matches(self) -> None:
        self._matches, self._match = [], -1
        self.find_label.setText("")

    def find_next(self) -> None:
        text = self.find_edit.text().strip()
        if not text:
            return
        if not self._matches:
            self._matches = self.cost_tree.find(text)
        if not self._matches:
            self.find_label.setText("not found")
            return
        self._match = (self._match + 1) % len(self._matches)
        self.find_label.setText(f"{self._match + 1} of {len(self._matches)}")
        self._show_path(self._matches[self._match])

    def _show_path(self, path: List[int]) -> None:
        item = self._root()
        for node in path[1:]:
            item.setExpanded(True)
            child = next((c for c in self._node_items(item) if self._row(c).node == node), None)
            if child is None:
                break  # costs nothing, so its caller is the best there is to show
            item = child
        self.tree.setCurrentItem(item)
        self._hide_small_parts(self._root())  # shows the item, even if it is one
        self.tree.scrollToItem(item)
