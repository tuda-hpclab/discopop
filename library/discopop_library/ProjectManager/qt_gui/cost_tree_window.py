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

from typing import Any, Dict, List, Optional, Set, cast

from PySide6.QtCore import QLocale, QSignalBlocker, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.plots import cost_chart
from discopop_library.ProjectManager.plots.cost_chart import format_time
from discopop_library.ProjectManager.qt_gui import chart_embedding, widgets
from discopop_library.ProjectManager.services.cost_tree import CostRow, CostTree, Values

EXPLANATION = (
    "Estimated from the instructions of the profiled run. Change the iterations or the suggestion of a loop to see the "
    "influence on the program. The prediction itself rates the loops by their times in the Hotspots stage, so its "
    "savings differ."
)
NO_LOOP = "Select a loop to change its iterations or suggestion."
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


class CostTreeWindow(QDialog):
    """Non-modal, deleted when closed. Nothing is saved."""

    def __init__(self, tree: CostTree, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cost Functions")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowFlag(Qt.WindowType.Window)
        self.resize(1300, 760)
        self.setMinimumSize(900, 680)
        self.cost_tree = tree
        self.iterations: Dict[int, int] = {}  # the changed ones
        self.options: Set[int] = set(tree.selection)
        self.loop: Optional[int] = None  # the selected one
        self._versions: List[Values] = []

        explanation = widgets.caption_label(EXPLANATION)
        explanation.setWordWrap(True)
        self.summary = widgets.heading_label("")
        self.reset_button = widgets.create_button("Reset", self.reset, tooltip="Back to the profiled run")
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

        splitter = QSplitter()
        splitter.addWidget(self._build_tree_side())
        splitter.addWidget(self._build_loop_side())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setChildrenCollapsible(False)
        splitter.splitterMoved.connect(lambda _position, _index: self._fit_name_column())
        self.banner = widgets.WarningBanner()
        for button in [*splitter.findChildren(QPushButton), self.reset_button]:
            button.setAutoDefault(False)  # Enter searches
        layout = QVBoxLayout(self)
        layout.addLayout(widgets.hbox(self.summary, None, self.reset_button))
        layout.addWidget(explanation)
        layout.addWidget(self.banner)
        layout.addWidget(splitter, 1)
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

    def _build_loop_side(self) -> QWidget:
        self.loop_label = widgets.heading_label("")
        self.formula_label = QLabel()
        self.formula_label.setWordWrap(True)
        self.formula_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.iterations_spin = QSpinBox()
        self.iterations_spin.setRange(1, _MAX_ITERATIONS)
        self.iterations_spin.setGroupSeparatorShown(True)
        self.iterations_spin.setLocale(QLocale(QLocale.Language.English))  # as in the rest of the window
        self.iterations_spin.setKeyboardTracking(False)
        self.iterations_spin.valueChanged.connect(self._change_iterations)
        self.profiled_label = widgets.caption_label("")
        self.linked_check = QCheckBox()
        self.linked_check.setToolTip("Loops with equal counts often depend on the same size of the input.")
        self.linked_check.toggled.connect(lambda _on: self._draw_chart())
        self.option_combo = QComboBox()
        self.option_combo.setMinimumWidth(220)
        self.option_combo.currentIndexChanged.connect(self._change_option)
        self.loop_card = widgets.FormSection()
        self.loop_card.add_widget(self.loop_label)
        self.loop_card.add_row("Iterations:", widgets.hbox(self.iterations_spin, self.profiled_label, None))
        self.loop_card.add_widget(self.linked_check)
        self.loop_card.add_row("Suggestion:", self.option_combo)
        self.loop_card.add_widget(self.formula_label)
        self.empty_label = widgets.empty_state_label(NO_LOOP)
        self.canvas_widget, self.figure, self.canvas, _toolbar = chart_embedding.create_canvas(toolbar=False)
        self.canvas_widget.setMinimumHeight(200)
        side = QWidget()
        layout = widgets.vbox(self.loop_card, self.canvas_widget, self.empty_label)
        layout.setStretch(1, 1)
        layout.setStretch(2, 1)
        side.setLayout(layout)
        return side

    def reset(self) -> None:
        """Back to the iterations of the profiled run and the predicted selection."""
        self.iterations = {}
        self.options = set(self.cost_tree.selection)
        self._evaluate()
        self.tree.clear()
        root = self._create_item(self.cost_tree.get_root(self._versions))
        self.tree.addTopLevelItem(root)
        self._expand_expensive(root, _INITIAL_SHARE * max(self._row(root).costs), _INITIAL_DEPTH)
        self.tree.setCurrentItem(root)
        self._show_summary()

    def _expand_expensive(self, item: QTreeWidgetItem, minimum: float, depth: int) -> None:
        if depth == 0 or max(self._row(item).costs) < minimum:
            return
        item.setExpanded(True)
        for child in self._node_items(item):
            self._expand_expensive(child, minimum, depth - 1)

    def _evaluate(self) -> None:
        self._versions = [
            self.cost_tree.evaluate((), self.iterations),
            self.cost_tree.evaluate(self.options, self.iterations),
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
            child.setHidden(max(child_costs) < minimum and not self._holds_current(child))
            if child.isHidden():
                hidden += 1
                costs = [cost + child_cost for cost, child_cost in zip(costs, child_costs)]
            elif recursive:
                self._hide_small_parts(child)
        other.setText(_NAME, OTHER_CODE + (f" and {hidden} small part{'' if hidden == 1 else 's'}" if hidden else ""))
        self._show_costs(other, costs)
        # less is due to rounding
        other.setHidden(max(costs) <= 1e-9 * max(self._row(item).costs))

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
        current = self.tree.currentItem()
        if current is not None:
            self.tree.scrollToItem(current)

    def _show_summary(self) -> None:
        sequential, parallel = (self.cost_tree.get_total(version) for version in self._versions)
        speedup = f" ({sequential / parallel:.2f}x)" if parallel else ""
        self.summary.setText(
            f"Estimated time: sequential {format_time(sequential)} → with {len(self.options)} "
            f"suggestion{'' if len(self.options) == 1 else 's'} {format_time(parallel)}{speedup}"
        )
        self.reset_button.setEnabled(bool(self.iterations) or self.options != self.cost_tree.selection)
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
        self.loop = None
        if isinstance(row, CostRow) and self.cost_tree.nodes[row.node].is_loop:
            self.loop = row.node
        with QSignalBlocker(self.linked_check):
            self.linked_check.setChecked(False)
        self._show_loop()

    def _get_linked(self) -> List[int]:
        """The other loops with the same number of iterations in the profiled run."""
        if self.loop is None:
            return []
        profiled = self.cost_tree.nodes[self.loop].iterations
        return [
            n.id for n in self.cost_tree.nodes.values() if n.is_loop and n.iterations == profiled and n.id != self.loop
        ]

    def _show_loop(self) -> None:
        self.loop_card.setVisible(self.loop is not None)
        self.canvas_widget.setVisible(self.loop is not None)
        self.empty_label.setVisible(self.loop is None)
        if self.loop is None:
            return
        node = self.cost_tree.nodes[self.loop]
        self.loop_label.setText(node.name)
        with QSignalBlocker(self.iterations_spin):
            self.iterations_spin.setValue(self.iterations.get(node.id, node.iterations))
        self.profiled_label.setText(f"per execution of the loop, profiled: {node.iterations:,}")
        count = len(self._get_linked())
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
        self._draw_chart()

    def _describe_costs(self, loop: int) -> str:
        """The cost function of one execution of the loop with the current values."""
        lines = []
        for title, values in zip((SEQUENTIAL, PARALLEL), self._versions):
            count, body, inner = values[f"n{loop}"], values[f"p{loop}"], values[f"s{loop}"]
            factor, overhead = values[f"m{loop}"], values[f"o{loop}"]
            text = f"{count:,} iterations · {format_time(body)}"
            if factor != 1:
                text += f" / {1 / factor:.3g} (speedup)"
            if overhead:
                text += f" + {format_time(overhead)} (start-up)"
            if inner:
                # as in Loop.get_cost_model: once more than there are iterations
                text += f" + {format_time((count + 1) * inner)} (sequential part)"
            result = count * body * factor + overhead + (count + 1) * inner
            lines.append(f"<b>{title}:</b> {text} = {format_time(result)}")
        return "One execution of the loop<br>" + "<br>".join(lines)

    def _active_option(self, loop: int) -> Optional[int]:
        return next((o.id for o in self.cost_tree.nodes[loop].options if o.id in self.options), None)

    def _describe_option(self, option_id: int) -> str:
        option = self.cost_tree.get_option(option_id)
        return f"{option.suggestion} {option.label}"

    def _change_iterations(self, value: int) -> None:
        if self.loop is None:
            return
        for loop in [self.loop] + (self._get_linked() if self.linked_check.isChecked() else []):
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

    def _draw_chart(self) -> None:
        if self.loop is None:
            return
        node = self.cost_tree.nodes[self.loop]
        current = self.iterations.get(node.id, node.iterations)
        x_values = cost_chart.get_samples(current, node.iterations)
        varied = {
            **self.iterations,
            **{loop: x_values for loop in (self._get_linked() if self.linked_check.isChecked() else [])},
            node.id: x_values,
        }
        costs = [self.cost_tree.get_total(self.cost_tree.evaluate(options, varied)) for options in ((), self.options)]
        cost_chart.render_costs(
            self.figure,
            node.name,
            x_values,
            list(zip((SEQUENTIAL, PARALLEL), costs)),
            current,
            [self.cost_tree.get_total(version) for version in self._versions],
            node.iterations,
        )
        chart_embedding.redraw(self.canvas)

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
