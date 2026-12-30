# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The parallelization suggestions as a table: ID, type, location, function, hotness and pragma.

Shared by the Pattern Detection tab (results view), the suggestion browser and the :class:`SuggestionSelector` (with a
check box column). The rows are :class:`~discopop_library.ProjectManager.services.suggestions.SuggestionInfo`; the
columns sort (IDs numerically, hotness YES before MAYBE before NO, locations by file and line) and a filter line plus a
type filter narrow the rows that are shown. Filters never change which rows are checked.

A table may also hold *blocked loops* (:class:`~discopop_library.ProjectManager.services.blocked_loops.BlockedLoop`, set
with ``blocked=``): loops without a patch, grayed out and shown only under the origin choice "Blocked". They are rows
of the table but never suggestions: ``info_at``, ``infos``, ``suggestions``, ``visible_ids``, ``current_suggestion``
and the check marks only know the suggestions, and a blocked row has no check box, so nothing that selects suggestions
for applying can reach one.
"""

from typing import Any, Collection, List, Mapping, Optional, Sequence, Set, Tuple

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QGuiApplication, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QLineEdit,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from discopop_library.ProjectManager.plots import hotspot_charts
from discopop_library.ProjectManager.plots.hotspot_data import HOTNESS_ORDER
from discopop_library.ProjectManager.qt_gui import widgets
from discopop_library.ProjectManager.services.blocked_loops import BlockedLoop, max_blockers_note
from discopop_library.ProjectManager.services.patches import suggestion_order
from discopop_library.ProjectManager.services.suggestions import (
    ORIGIN_ALL,
    ORIGIN_BLOCKED,
    SuggestionInfo,
    agent_approved_note,
    matches_origin,
    origin_choices,
    outside_files_note,
)

COLUMN_ID = "ID"
# the marker of a suggestion an LLM agent approved (blocker resolution) rather than DiscoPoP's analysis: its id and type
# in this color and in italics, next to the " (agent-approved, <mode>)" of its type and the note in its tool tip
AGENT_APPROVED_COLOR = widgets.STATUS_STOP
_MARKED_COLUMNS = (COLUMN_ID, "Type")
COLUMNS = (COLUMN_ID, "Type", "Location", "Function", "Hotness", "Pragma")
ALL_TYPES = "All types"
NO_SUGGESTIONS_TEXT = "No suggestions yet. Run pattern detection to find parallelization opportunities."
NO_MATCH_TEXT = "No suggestion matches the filter."
ONLY_BLOCKED_TEXT = (
    'No suggestions. Choose "Blocked" as the origin to see the loops that dependencies keep from being one.'
)
BLOCKED_TYPE_SUFFIX = " (blocked)"
_MISSING = "—"
_SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_APPROVAL_TYPE_WIDTH = 230

# a cell of a column of the caller: its text and its sort key
ExtraCell = Tuple[str, Tuple[Any, ...]]

_Index = Any  # QModelIndex or QPersistentModelIndex


def _blocked_row(loop: BlockedLoop) -> SuggestionInfo:
    """A blocked loop as a table row: only for the texts and sort keys of its cells, it never leaves the model."""
    count = len(loop.blockers)
    return SuggestionInfo(
        id=loop.id,
        pattern_type=(loop.pattern_type or "loop") + BLOCKED_TYPE_SUFFIX,
        file_name=loop.file_name,
        file_path=loop.file_path,
        start_line=loop.start_line,
        end_line=loop.end_line,
        pragma=f"no patch, {count} blocker{'' if count == 1 else 's'}",
        function=loop.function,
        hotness=loop.hotness,
    )


def blocked_color() -> QColor:
    """the gray of a blocked loop: the disabled text color of the palette, so every scheme keeps it readable"""
    return QGuiApplication.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)


class SuggestionModel(QAbstractTableModel):
    """One row per suggestion, then one per blocked loop; with ``checkable`` an extra first column of check boxes
    (never checkable for a blocked loop)."""

    checks_changed = Signal()

    def __init__(self, checkable: bool, parent: Optional[QWidget] = None, extra_columns: Sequence[str] = ()) -> None:
        super().__init__(parent)
        self.checkable = checkable
        self._columns = (*COLUMNS, *extra_columns)
        self.centered_columns: Collection[str] = ()  # of the extra columns
        self._extra: Mapping[str, Sequence[ExtraCell]] = {}
        self._infos: List[SuggestionInfo] = []
        self._blocked: List[BlockedLoop] = []
        self._blocked_rows: List[SuggestionInfo] = []
        self._checked: Set[str] = set()

    @property
    def offset(self) -> int:
        return 1 if self.checkable else 0

    # ── data ─────────────────────────────────────────────────────────────────

    def set_suggestions(
        self,
        infos: Sequence[SuggestionInfo],
        checked: Optional[Set[str]] = None,
        blocked: Sequence[BlockedLoop] = (),
        extra: Optional[Mapping[str, Sequence[ExtraCell]]] = None,
    ) -> None:
        """Replace the rows; ``checked``: the IDs with a check mark (default: all of them); ``blocked``: loops shown
        in rows of their own, which are not suggestions and have no check mark; ``extra``: ID -> the cells of the
        extra columns."""
        self.beginResetModel()
        self._extra = extra or {}
        self._infos = list(infos)
        self._blocked = list(blocked)
        self._blocked_rows = [_blocked_row(loop) for loop in self._blocked]
        self._checked = {info.id for info in infos} if checked is None else {i.id for i in infos if i.id in checked}
        self.endResetModel()

    def info_at(self, row: int) -> Optional[SuggestionInfo]:
        return self._infos[row] if 0 <= row < len(self._infos) else None

    def blocked_at(self, row: int) -> Optional[BlockedLoop]:
        index = row - len(self._infos)
        return self._blocked[index] if 0 <= index < len(self._blocked) else None

    def blocked(self) -> List[BlockedLoop]:
        return list(self._blocked)

    def row_info(self, row: int) -> Optional[SuggestionInfo]:
        """what the cells of ``row`` show: a suggestion, or the cell data of a blocked loop"""
        info = self.info_at(row)
        if info is not None:
            return info
        index = row - len(self._infos)
        return self._blocked_rows[index] if 0 <= index < len(self._blocked_rows) else None

    def infos(self) -> List[SuggestionInfo]:
        return list(self._infos)

    def checked_ids(self) -> Set[str]:
        return set(self._checked)

    def set_checked_ids(self, checked: Set[str]) -> None:
        """Check exactly ``checked`` (unknown IDs are ignored); emits ``checks_changed`` once if something changed."""
        wanted = {info.id for info in self._infos if info.id in checked}
        if wanted == self._checked:
            return
        self._checked = wanted
        if self._infos:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self._infos) - 1, 0), [Qt.ItemDataRole.CheckStateRole]
            )
        self.checks_changed.emit()

    # ── model interface ──────────────────────────────────────────────────────

    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: N802 (Qt's name)
        return 0 if parent.isValid() else len(self._infos) + len(self._blocked)

    def columnCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: N802 (Qt's name)
        return 0 if parent.isValid() else len(self._columns) + self.offset

    def headerData(  # noqa: N802 (Qt's name)
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            column = section - self.offset
            return self._columns[column] if 0 <= column < len(self._columns) else ""
        return None

    def flags(self, index: _Index) -> Qt.ItemFlag:
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if self.checkable and index.column() == 0 and self.info_at(index.row()) is not None:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        info = self.row_info(index.row())
        if info is None or not index.isValid():
            return None
        loop = self.blocked_at(index.row())
        column = index.column() - self.offset
        if column >= len(COLUMNS):
            return self._extra_data(info, column - len(COLUMNS), role)
        if loop is not None:
            return self._blocked_data(loop, info, column, role)
        if column < 0:
            if role == Qt.ItemDataRole.CheckStateRole:
                return Qt.CheckState.Checked if info.id in self._checked else Qt.CheckState.Unchecked
            if role == _SORT_ROLE:
                return (0 if info.id in self._checked else 1,)
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.cell_text(info, column)
        if role == Qt.ItemDataRole.ToolTipRole:
            tip = info.pragma if COLUMNS[column] == "Pragma" and info.pragma else self.cell_text(info, column)
            if info.outside_files:
                tip += "\n\n" + outside_files_note(info).capitalize() + " (applied only on explicit confirmation)"
            if info.agent_approved:
                note = agent_approved_note(info)
                tip += "\n\n" + note[:1].upper() + note[1:]
            return tip
        if role == Qt.ItemDataRole.TextAlignmentRole and column == 0:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole and COLUMNS[column] == "Hotness" and info.hotness:
            return QBrush(QColor(hotspot_charts.hotness_color(info.hotness)))
        if info.agent_approved and COLUMNS[column] in _MARKED_COLUMNS:
            if role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor(AGENT_APPROVED_COLOR))
            if role == Qt.ItemDataRole.FontRole:
                font = QFont()
                font.setItalic(True)
                return font
        if role == _SORT_ROLE:
            return self.sort_key(info, column)
        return None

    def _extra_data(self, info: SuggestionInfo, column: int, role: int) -> Any:
        cells = self._extra.get(info.id, ())
        if column >= len(cells):
            return None
        text, sort_key = cells[column]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return text
        if role == Qt.ItemDataRole.TextAlignmentRole and self._columns[len(COLUMNS) + column] in self.centered_columns:
            return int(Qt.AlignmentFlag.AlignCenter)
        return sort_key if role == _SORT_ROLE else None

    def _blocked_data(self, loop: BlockedLoop, row: SuggestionInfo, column: int, role: int) -> Any:
        if column < 0:  # no check box: a blocked loop has no patch to select
            return int(Qt.AlignmentFlag.AlignCenter) if role == Qt.ItemDataRole.TextAlignmentRole else None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.cell_text(row, column)
        if role == Qt.ItemDataRole.ToolTipRole:
            return self.cell_text(row, column) + "\n\n" + max_blockers_note(loop.max_blockers)
        if role == Qt.ItemDataRole.ForegroundRole:
            return QBrush(blocked_color())
        if role == Qt.ItemDataRole.TextAlignmentRole and column == 0:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == _SORT_ROLE:
            return self.sort_key(row, column)
        return None

    def setData(  # noqa: N802 (Qt's name)
        self, index: _Index, value: Any, role: int = Qt.ItemDataRole.EditRole
    ) -> bool:
        info = self.info_at(index.row())
        if info is None or not (self.checkable and index.column() == 0 and role == Qt.ItemDataRole.CheckStateRole):
            return False
        if Qt.CheckState(value) == Qt.CheckState.Checked:
            self._checked.add(info.id)
        else:
            self._checked.discard(info.id)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.checks_changed.emit()
        return True

    @staticmethod
    def cell_text(info: SuggestionInfo, column: int) -> str:
        name = COLUMNS[column]
        if name == COLUMN_ID:
            return info.id
        value = {
            "Type": info.pattern_type,
            "Location": info.location,
            "Function": info.function,
            "Hotness": info.hotness,
            "Pragma": " ".join(info.pragma.split()),
        }[name]
        return value or _MISSING

    @staticmethod
    def sort_key(info: SuggestionInfo, column: int) -> Tuple[Any, ...]:
        name = COLUMNS[column]
        if name == COLUMN_ID:
            return suggestion_order(info.id)
        if name == "Location":
            return (not info.location, info.file_name, info.start_line)
        if name == "Hotness":
            return (HOTNESS_ORDER.index(info.hotness) if info.hotness in HOTNESS_ORDER else len(HOTNESS_ORDER),)
        text = {"Type": info.pattern_type, "Function": info.function, "Pragma": info.pragma}[name]
        return (not text, text.lower())


class _FilterProxy(QSortFilterProxyModel):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.text = ""
        self.pattern_type = ""
        self.origin = ORIGIN_ALL
        self.setSortRole(_SORT_ROLE)

    def set_filters(self, text: str, pattern_type: str, origin: str = ORIGIN_ALL) -> None:
        begin = getattr(self, "beginFilterChange", None)  # Qt >= 6.9 deprecates invalidateFilter
        if begin is not None:
            begin()
        self.text = text.strip().lower()
        self.pattern_type = pattern_type
        self.origin = origin
        if begin is not None:
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.invalidateFilter()

    def filterAcceptsRow(self, row: int, parent: _Index) -> bool:  # noqa: N802 (Qt's name)
        model = self.sourceModel()
        if not isinstance(model, SuggestionModel):
            return False
        info = model.info_at(row)
        if info is None:
            loop = model.blocked_at(row)
            if loop is None or self.origin != ORIGIN_BLOCKED:  # blocked loops show only under their own choice
                return False
            if self.pattern_type and loop.pattern_type != self.pattern_type:
                return False
            info = model.row_info(row)
            if info is None:
                return False
        else:
            if self.pattern_type and info.pattern_type != self.pattern_type:
                return False
            if not matches_origin(info, self.origin):
                return False
        if not self.text:
            return True
        haystack = " ".join((info.id, info.pattern_type, info.location, info.function)).lower()
        return all(word in haystack for word in self.text.split())

    def lessThan(self, left: _Index, right: _Index) -> bool:  # noqa: N802 (Qt's name)
        left_key = left.data(_SORT_ROLE)
        right_key = right.data(_SORT_ROLE)
        if left_key is None or right_key is None:
            return False
        return bool(left_key < right_key)


class SuggestionTable(QWidget):
    """A filter line, a type filter and the sortable table of suggestions; an empty state text when there are none.

    ``current_changed`` carries the :class:`SuggestionInfo` of the current row (``None`` when there is none),
    ``checks_changed`` (only with ``checkable``) fires when a check mark changes. The check marks belong to the
    suggestions, not to the rows shown: a filter hides rows without unchecking them.
    """

    current_changed = Signal(object)
    # the current row is a blocked loop (a BlockedLoop) or none is (None); fires just before current_changed, so a
    # listener of current_changed finds both current_suggestion() and current_blocked() up to date
    blocked_changed = Signal(object)
    checks_changed = Signal()
    # the filters changed what is shown
    filters_changed = Signal()

    def __init__(
        self,
        *,
        checkable: bool = False,
        empty_text: str = NO_SUGGESTIONS_TEXT,
        extra_columns: Sequence[str] = (),
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.model = SuggestionModel(checkable, self, extra_columns)
        self.proxy = _FilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.empty_text = empty_text

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by ID, type, location or function")
        self.filter_edit.setClearButtonEnabled(True)
        self.type_combo = QComboBox()
        self.type_combo.addItem(ALL_TYPES)
        # DiscoPoP's suggestions or the agent's approvals (of one mode); shown only if there are approvals
        self.origin_combo = QComboBox()
        self.origin_combo.addItem(ORIGIN_ALL)
        self.origin_combo.setToolTip(
            "DiscoPoP's own suggestions, those an LLM agent approved (Blocker Resolution) by the mode their result "
            "differences fit in, or the blocked loops (no suggestions: they have no patch)"
        )
        self.origin_combo.hide()
        # sized by a short text, not by their longest item (e.g. "doall (agent-approved, rounding)"): the filter line
        # takes the room, also in the narrow selectors
        for combo in (self.type_combo, self.origin_combo):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(12)
        self.count_label = widgets.caption_label("")

        self.view = QTableView()
        self.view.setModel(self.proxy)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setSortingEnabled(True)
        self.view.setAlternatingRowColors(True)
        self.view.setShowGrid(False)
        self.view.setWordWrap(False)
        self.view.verticalHeader().hide()
        self.view.verticalHeader().setDefaultSectionSize(26)
        header = self.view.horizontalHeader()
        header.setStretchLastSection(True)
        header.setHighlightSections(False)
        offset = self.model.offset
        # at least as wide as the header needs, sort indicator included (it would cover the end of "Hotness")
        for column, width in enumerate((50, 80, 140, 120, 70)):
            header.resizeSection(column + offset, max(width, header.sectionSizeHint(column + offset)))
        if checkable:
            header.resizeSection(0, 34)
            self.view.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        else:
            self.view.sortByColumn(0, Qt.SortOrder.AscendingOrder)

        self.empty_label = widgets.empty_state_label(empty_text)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.empty_label)

        self.filter_bar = QWidget()
        bar = widgets.hbox(self.filter_edit, self.type_combo, self.origin_combo, margins=0)
        bar.setStretch(0, 1)
        self.filter_bar.setLayout(bar)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.filter_bar)
        layout.addWidget(self.stack, 1)
        # the number of suggestions at the left; a panel adds its buttons about all of them at the right
        self.footer_layout = widgets.hbox(self.count_label, None, margins=0)
        layout.addLayout(self.footer_layout)

        self.filter_edit.textChanged.connect(self._filters_changed)
        self.type_combo.currentTextChanged.connect(self._filters_changed)
        self.origin_combo.currentTextChanged.connect(self._filters_changed)
        self.view.selectionModel().currentRowChanged.connect(self._on_current_row_changed)
        self.model.checks_changed.connect(self.checks_changed)
        self.proxy.layoutChanged.connect(self._update_state)
        self.filter_bar.hide()
        self._update_state()

    # ── content ──────────────────────────────────────────────────────────────

    def set_suggestions(
        self,
        infos: Sequence[SuggestionInfo],
        checked: Optional[Set[str]] = None,
        blocked: Sequence[BlockedLoop] = (),
        extra: Optional[Mapping[str, Sequence[ExtraCell]]] = None,
    ) -> None:
        """Show ``infos``; the current row and the type filter are kept when they still exist.

        ``checked`` (checkable tables only): the IDs with a check mark, all of them by default. ``blocked``: loops
        to show under the origin choice "Blocked" (never checkable, never part of ``suggestions()``). ``extra``: the
        cells of the ``extra_columns`` per ID.
        """
        previous = self.current_suggestion()
        previous_blocked = self.current_blocked()
        previous_type = self.type_combo.currentText()
        types = sorted({info.pattern_type for info in infos if info.pattern_type} | {b.pattern_type for b in blocked})
        self.type_combo.blockSignals(True)
        self.type_combo.clear()
        self.type_combo.addItems([ALL_TYPES, *types])
        self.type_combo.setCurrentText(previous_type if previous_type in types else ALL_TYPES)
        self.type_combo.blockSignals(False)
        previous_origin = self.origin_combo.currentText()
        origins = origin_choices(infos, bool(blocked))
        self.origin_combo.blockSignals(True)
        self.origin_combo.clear()
        self.origin_combo.addItems(origins)
        self.origin_combo.setCurrentText(previous_origin if previous_origin in origins else ORIGIN_ALL)
        self.origin_combo.blockSignals(False)
        self.origin_combo.setVisible(len(origins) > 1)
        if len(origins) > 1:
            # room for the mode in the type of an approval, e.g. "doall (agent-approved, rounding)"
            type_column = self.model.offset + COLUMNS.index("Type")
            header = self.view.horizontalHeader()
            header.resizeSection(type_column, max(header.sectionSize(type_column), _APPROVAL_TYPE_WIDTH))
        self.proxy.set_filters(self.filter_edit.text(), self._type_filter(), self.origin_combo.currentText())
        self.model.set_suggestions(infos, checked, blocked, extra)
        self.filter_bar.setVisible(bool(infos or blocked))
        self._update_state()
        if previous is not None and self.select_id(previous.id):
            return
        if previous_blocked is not None and self.select_blocked_id(previous_blocked.id):
            return
        self.blocked_changed.emit(None)
        self.current_changed.emit(None)

    def suggestions(self) -> List[SuggestionInfo]:
        """All suggestions of the table, shown or not, in the order they were set."""
        return self.model.infos()

    def blocked(self) -> List[BlockedLoop]:
        """The blocked loops of the table, shown or not."""
        return self.model.blocked()

    def current_blocked(self) -> Optional[BlockedLoop]:
        index = self.view.currentIndex()
        if not index.isValid():
            return None
        return self.model.blocked_at(self.proxy.mapToSource(index).row())

    def select_blocked_id(self, loop_id: str) -> bool:
        """Make the row of the blocked loop ``loop_id`` current; False if it is unknown or filtered out."""
        for row in range(self.proxy.rowCount()):
            loop = self.model.blocked_at(self.proxy.mapToSource(self.proxy.index(row, 0)).row())
            if loop is not None and loop.id == loop_id:
                self.view.setCurrentIndex(self.proxy.index(row, self.model.offset))
                return True
        return False

    def visible_ids(self) -> List[str]:
        """The IDs of the suggestions the filters let through, in the order of the table (blocked loops are none)."""
        ids = []
        for row in range(self.proxy.rowCount()):
            info = self.model.info_at(self.proxy.mapToSource(self.proxy.index(row, 0)).row())
            if info is not None:
                ids.append(info.id)
        return ids

    def current_suggestion(self) -> Optional[SuggestionInfo]:
        index = self.view.currentIndex()
        if not index.isValid():
            return None
        return self.model.info_at(self.proxy.mapToSource(index).row())

    def select_id(self, suggestion_id: str) -> bool:
        """Make the row of ``suggestion_id`` current; False if it is unknown or filtered out."""
        for row in range(self.proxy.rowCount()):
            source_row = self.proxy.mapToSource(self.proxy.index(row, 0)).row()
            info = self.model.info_at(source_row)
            if info is not None and info.id == suggestion_id:
                self.view.setCurrentIndex(self.proxy.index(row, self.model.offset))
                return True
        return False

    def set_empty_text(self, text: str) -> None:
        self.empty_text = text
        self._update_state()

    # ── check marks ──────────────────────────────────────────────────────────

    def checked_ids(self) -> List[str]:
        """The checked IDs (shown or not), numerically sorted."""
        return sorted(self.model.checked_ids(), key=suggestion_order)

    def set_checked_ids(self, checked: Set[str]) -> None:
        self.model.set_checked_ids(set(checked))

    # ── internals ────────────────────────────────────────────────────────────

    def _type_filter(self) -> str:
        text = self.type_combo.currentText()
        return "" if text == ALL_TYPES else text

    def _blocked_shown(self) -> bool:
        return self.origin_combo.currentText() == ORIGIN_BLOCKED

    def _universe(self) -> int:
        """the number of rows the filters start from: the suggestions, or the blocked loops under their choice"""
        return len(self.model.blocked()) if self._blocked_shown() else len(self.model.infos())

    def is_filtered(self) -> bool:
        """whether a filter hides rows"""
        return self.proxy.rowCount() < self._universe()

    def _filters_changed(self, *_args: Any) -> None:
        self.proxy.set_filters(self.filter_edit.text(), self._type_filter(), self.origin_combo.currentText())
        self._update_state()
        self.filters_changed.emit()
        if self.current_suggestion() is None and self.current_blocked() is None:
            self.blocked_changed.emit(None)
            self.current_changed.emit(None)

    def _on_current_row_changed(self, current: _Index, _previous: _Index) -> None:
        self.blocked_changed.emit(self.current_blocked() if current.isValid() else None)
        self.current_changed.emit(self.current_suggestion() if current.isValid() else None)

    def _update_state(self) -> None:
        if self.model.rowCount() == 0:
            self.empty_label.setText(self.empty_text)
            self.stack.setCurrentWidget(self.empty_label)
            self.count_label.setText("")
            return
        total = self._universe()
        shown = self.proxy.rowCount()
        if shown == 0:
            only_blocked = total == 0 and not self._blocked_shown()
            self.empty_label.setText(ONLY_BLOCKED_TEXT if only_blocked else NO_MATCH_TEXT)
            self.stack.setCurrentWidget(self.empty_label)
        else:
            self.stack.setCurrentWidget(self.view)
        noun = "blocked loop" if self._blocked_shown() else "suggestion"
        plural = "" if total == 1 else "s"
        self.count_label.setText(f"{total} {noun}{plural}" if shown == total else f"{shown} of {total} shown")
