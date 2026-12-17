"""The sidebars' rail of panel buttons, and the objects table."""

from __future__ import annotations

from typing import Callable, List

from PySide6.QtCore import QEvent, QPoint, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QFrame, QHeaderView, QLineEdit,
    QListWidgetItem, QStackedWidget, QStyle, QStyleOptionViewItem, QTableView,
    QToolButton, QWidget,
)

from ..core.models import DiagramObject
from . import icons
from . import layout as ly
from .theme import Tokens as T

COLUMNS = ("#", "Type", "Name", "Value", "Comment")
_ORDER, _TYPE, _NAME, _VALUE, _COMMENT = range(len(COLUMNS))
# Each cell keeps a key to sort by: (0, number) or (1, text), so numbers sort
# as numbers and come before text in the same column.
_SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_BLANK = "(blank)"
# A column never opens wider than this on its own; it can be dragged wider.
_MAX_COLUMN_W = 220


def type_label(obj: DiagramObject) -> str:
    """The kind of object, as the Type column names it."""
    return obj.default_name().replace("_", " ")


class _ObjectsFilter(QSortFilterProxyModel):
    """Shows the rows that pass every column's value filter and contain the
    search text in some column; sorts by each cell's sort key."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.text = ""
        self.allowed: dict = {}          # column -> set of cell texts shown

    def filterAcceptsRow(self, row, parent) -> bool:
        m = self.sourceModel()
        cells = [m.index(row, c, parent).data() or "" for c in range(m.columnCount())]
        for column, allowed in self.allowed.items():
            if (cells[column] or _BLANK) not in allowed:
                return False
        if self.text:
            needle = self.text.casefold()
            return any(needle in cell.casefold() for cell in cells)
        return True

    def lessThan(self, left, right) -> bool:
        return tuple(left.data(_SORT_ROLE)) < tuple(right.data(_SORT_ROLE))


class _ColumnFilter(QFrame):
    """A popup under a column heading: sort that column, or tick which of
    its values to show. Changes apply as they are made."""

    def __init__(self, panel: "ObjectsPanel", column: int):
        super().__init__(panel, Qt.WindowType.Popup)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._panel, self._column = panel, column
        lay = ly.vbox(self, margin=T.SPACING_ROW)

        sort_row = ly.hbox()
        sort_row.addWidget(ly.button("Sort ascending", variant="quiet",
                                     on_click=lambda: self._sort(Qt.SortOrder.AscendingOrder)))
        sort_row.addWidget(ly.button("Sort descending", variant="quiet",
                                     on_click=lambda: self._sort(Qt.SortOrder.DescendingOrder)))
        lay.addLayout(sort_row)

        lay.addWidget(ly.caption(f"Show rows whose {COLUMNS[column]} is:"))
        self._list = ly.list_widget(empty_text="No objects.",
                                    selection=QAbstractItemView.SelectionMode.NoSelection)
        self._list.setAlternatingRowColors(False)
        allowed = panel.proxy.allowed.get(column)
        for value in panel.column_values(column):
            item = QListWidgetItem(value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if allowed is None or value in allowed
                               else Qt.CheckState.Unchecked)
            self._list.addItem(item)
        self._list.itemChanged.connect(self._apply)
        lay.addWidget(self._list, 1)

        row = ly.hbox()
        row.addWidget(ly.button("Select all", on_click=lambda: self._check_all(True)))
        row.addWidget(ly.button("Select none", on_click=lambda: self._check_all(False)))
        row.addStretch()
        lay.addLayout(row)
        self.resize(280, 360)

    def _sort(self, order):
        self._panel.sort_by(self._column, order)
        self.close()

    def _check_all(self, on: bool):
        self._list.blockSignals(True)
        for i in range(self._list.count()):
            self._list.item(i).setCheckState(Qt.CheckState.Checked if on
                                             else Qt.CheckState.Unchecked)
        self._list.blockSignals(False)
        self._apply()

    def _apply(self, *_):
        items = [self._list.item(i) for i in range(self._list.count())]
        shown = {it.text() for it in items if it.checkState() == Qt.CheckState.Checked}
        self._panel.set_column_filter(self._column,
                                      None if len(shown) == len(items) else shown)


class ObjectsPanel(QWidget):
    """Every object on the current page as a table, with selection,
    sorting, filtering and reordering.

    Click a heading to sort by it; double-click or right-click it to sort or
    filter by its values. The # column is the drawing order, so sorting by it
    shows the order Move up and Move down change.
    """

    # Derived from the widest row this panel has to hold without clipping:
    # the two delete buttons side by side.
    MIN_WIDTH = 288

    selection_changed = Signal()
    activated = Signal(int)                  # object index double-clicked
    context_menu_requested = Signal(QPoint)  # global position
    visibility_toggled = Signal(int)         # object index whose eye was clicked

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(self.MIN_WIDTH)
        self._count = 0

        outer = ly.vbox(self, margin=0, spacing=T.SPACING_ROW)
        outer.addWidget(ly.heading("Objects"))

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter objects")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        self.filter_edit.textChanged.connect(self._on_filter_text)
        outer.addWidget(self.filter_edit)

        count_row = ly.hbox()
        self.count_label = ly.caption("")
        self.clear_filters_btn = ly.button("Clear filters", variant="quiet",
                                           on_click=self.clear_filters)
        count_row.addWidget(self.count_label, 1)
        count_row.addWidget(self.clear_filters_btn)
        outer.addLayout(count_row)

        self.model = QStandardItemModel(0, len(COLUMNS), self)
        self.model.setHorizontalHeaderLabels(list(COLUMNS))
        self.proxy = _ObjectsFilter(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(_SORT_ROLE)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(T.CONTROL_HEIGHT)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(
            lambda pos: self.context_menu_requested.emit(
                self.table.viewport().mapToGlobal(pos)))
        self.table.doubleClicked.connect(
            lambda index: self.activated.emit(self.proxy.mapToSource(index).row()))
        self.table.selectionModel().selectionChanged.connect(
            lambda *_: self.selection_changed.emit())
        # A click on a row's eye shows or hides the object; see eventFilter.
        self.table.viewport().installEventFilter(self)

        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setToolTip("Click to sort · Right-click to filter")
        # A single click sorts once it is clear it is not the first half of a
        # double-click, which opens the column's filter instead.
        self._sort_timer = QTimer(self)
        self._sort_timer.setSingleShot(True)
        self._sort_timer.setInterval(QApplication.doubleClickInterval())
        self._sort_timer.timeout.connect(self._toggle_sort)
        self._pending_sort = -1
        header.sectionClicked.connect(self._on_header_clicked)
        header.sectionDoubleClicked.connect(self._on_header_double_clicked)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(
            lambda pos: self._open_filter(header.logicalIndexAt(pos)))
        self.sort_by(_ORDER, Qt.SortOrder.AscendingOrder)
        outer.addWidget(self.table, 1)

        # Reordering acts on the table directly above it, so it sits tight to
        # it; the destructive pair and the export action are further away.
        move_row = ly.hbox()
        self.move_up_btn = ly.button("Move up")
        self.move_down_btn = ly.button("Move down")
        move_row.addWidget(self.move_up_btn)
        move_row.addWidget(self.move_down_btn)
        outer.addLayout(move_row)

        del_row = ly.hbox()
        self.del_obj_btn = ly.button("Delete selected", variant="danger")
        self.clear_all_btn = ly.button("Delete all", variant="danger")
        del_row.addWidget(self.del_obj_btn)
        del_row.addWidget(self.clear_all_btn)
        outer.addLayout(del_row)

        outer.addSpacing(T.SPACING_ROW)
        self.export_btn = ly.button("Export…", variant="primary")
        outer.addLayout(ly.action_row(self.export_btn))
        self._update_count()

    # -- contents --------------------------------------------------------

    def set_objects(self, objects: List[DiagramObject],
                    value_text: Callable[[DiagramObject], str]) -> None:
        """Show `objects`, in drawing order, with `value_text(obj)` in the
        Value column. Sorting and filters stay as they were."""
        self.table.selectionModel().blockSignals(True)
        self.model.removeRows(0, self.model.rowCount())
        hidden_icon = icons.action_icon("hidden")
        shown_icon = icons.action_icon("show")
        locked_icon = icons.action_icon("locked")
        grey = QBrush(QColor(T.ink_hex(T.INK_DISABLED)))
        for i, obj in enumerate(objects):
            value = value_text(obj)
            measured = obj.kind not in ("point",) and not obj.is_contour and obj.measurements()
            cells = [
                (str(i + 1), (0, i)),
                (type_label(obj), (1, type_label(obj).casefold())),
                (obj.name, (1, obj.name.casefold())),
                (value, (0, obj.value) if measured else (1, value.casefold())),
                (obj.comment, (1, obj.comment.casefold())),
            ]
            row = []
            for text, key in cells:
                item = QStandardItem(text)
                item.setData(key, _SORT_ROLE)
                item.setToolTip(text)
                if obj.hidden:
                    item.setForeground(grey)
                row.append(item)
            kind_icon = icons.kind_icon(obj.kind)
            if obj.hidden:
                # Greyed, and marked: the grey alone would leave it to colour.
                kind_icon = QIcon(kind_icon.pixmap(T.ICON_SIZE, QIcon.Mode.Disabled))
                row[_ORDER].setIcon(hidden_icon)
                for item in row:
                    item.setToolTip(f"{item.text()}\nHidden")
                row[_ORDER].setToolTip(f"{row[_ORDER].text()}\nHidden. Click the eye to show it.")
            else:
                row[_ORDER].setIcon(shown_icon)
                row[_ORDER].setToolTip(f"{row[_ORDER].text()}\nClick the eye to hide it.")
            row[_TYPE].setIcon(kind_icon)
            if obj.locked:
                row[_NAME].setIcon(locked_icon)
            for item in (row[_ORDER], row[_VALUE]):
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.model.appendRow(row)
        self._count = len(objects)
        self.table.resizeColumnsToContents()
        for c in range(len(COLUMNS) - 1):
            if self.table.columnWidth(c) > _MAX_COLUMN_W:
                self.table.setColumnWidth(c, _MAX_COLUMN_W)
        self.table.selectionModel().blockSignals(False)
        self._update_count()

    def column_values(self, column: int) -> List[str]:
        """The distinct values in `column`, blanks named, sorted as the
        column sorts."""
        keyed = {}
        for r in range(self.model.rowCount()):
            item = self.model.item(r, column)
            keyed.setdefault(item.text() or _BLANK, tuple(item.data(_SORT_ROLE)))
        return sorted(keyed, key=keyed.get)

    # -- visibility ------------------------------------------------------

    def _eye_at(self, pos: QPoint) -> int:
        """The object index whose eye (the # column's icon) is at viewport
        position `pos`, or -1."""
        index = self.table.indexAt(pos)
        if not index.isValid() or index.column() != _ORDER:
            return -1
        opt = QStyleOptionViewItem()
        self.table.initViewItemOption(opt)
        opt.rect = self.table.visualRect(index)
        self.table.itemDelegateForIndex(index).initStyleOption(opt, index)
        icon_rect = self.table.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemDecoration, opt, self.table)
        if not icon_rect.contains(pos):
            return -1
        return self.proxy.mapToSource(index).row()

    def eventFilter(self, watched, event) -> bool:
        # The eye is a toggle, not part of the row: a click on it neither
        # selects the row nor, as the second click of a pair, opens it.
        if (watched is self.table.viewport()
                and event.type() in (QEvent.Type.MouseButtonPress,
                                     QEvent.Type.MouseButtonDblClick)
                and event.button() == Qt.MouseButton.LeftButton):
            idx = self._eye_at(event.position().toPoint())
            if idx >= 0:
                self.visibility_toggled.emit(idx)
                return True
        return super().eventFilter(watched, event)

    # -- selection -------------------------------------------------------

    def selected_indices(self) -> List[int]:
        """Object indexes of the selected rows."""
        rows = self.table.selectionModel().selectedRows()
        return sorted(self.proxy.mapToSource(r).row() for r in rows)

    def index_at(self, global_pos: QPoint) -> int:
        """The object index of the row at `global_pos`, or -1."""
        index = self.table.indexAt(self.table.viewport().mapFromGlobal(global_pos))
        return self.proxy.mapToSource(index).row() if index.isValid() else -1

    def select_indices(self, indices) -> None:
        """Select the rows of objects `indices`, without signalling."""
        sm = self.table.selectionModel()
        sm.blockSignals(True)
        sm.clearSelection()
        last = None
        for i in indices:
            index = self.proxy.mapFromSource(self.model.index(i, 0))
            if index.isValid():
                sm.select(index, sm.SelectionFlag.Select | sm.SelectionFlag.Rows)
                last = index
        sm.blockSignals(False)
        if last is not None:
            self.table.scrollTo(last)
        self.table.viewport().update()

    # -- sorting and filtering -------------------------------------------

    def sort_by(self, column: int, order) -> None:
        self.table.horizontalHeader().setSortIndicator(column, order)
        self.proxy.sort(column, order)

    def _on_header_clicked(self, column: int):
        self._pending_sort = column
        self._sort_timer.start()

    def _on_header_double_clicked(self, column: int):
        self._sort_timer.stop()
        self._open_filter(column)

    def _toggle_sort(self):
        header = self.table.horizontalHeader()
        column = self._pending_sort
        if header.sortIndicatorSection() == column \
                and header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder:
            self.sort_by(column, Qt.SortOrder.DescendingOrder)
        else:
            self.sort_by(column, Qt.SortOrder.AscendingOrder)

    def _open_filter(self, column: int):
        self._sort_timer.stop()
        if column < 0:
            return
        header = self.table.horizontalHeader()
        popup = _ColumnFilter(self, column)
        x = header.sectionViewportPosition(column)
        popup.move(header.mapToGlobal(QPoint(x, header.height())))
        popup.show()

    def set_column_filter(self, column: int, shown) -> None:
        """Show only rows whose `column` text is in `shown` (None: all)."""
        if shown is None:
            self.proxy.allowed.pop(column, None)
        else:
            self.proxy.allowed[column] = set(shown)
        self.model.setHeaderData(
            column, Qt.Orientation.Horizontal,
            icons.action_icon("filter") if shown is not None else None,
            Qt.ItemDataRole.DecorationRole)
        self.proxy.invalidateFilter()
        self._update_count()

    def _on_filter_text(self, text: str):
        self.proxy.text = text.strip()
        self.proxy.invalidateFilter()
        self._update_count()

    def clear_filters(self) -> None:
        for column in list(self.proxy.allowed):
            self.set_column_filter(column, None)
        self.filter_edit.clear()

    def _update_count(self):
        """Say how many objects there are, and how many the filters show:
        a filtered table must never pass for the whole page."""
        shown, total = self.proxy.rowCount(), self._count
        filtered = bool(self.proxy.allowed or self.proxy.text)
        noun = "object" if total == 1 else "objects"
        self.count_label.setText(f"{shown} of {total} {noun} shown" if filtered
                                 else f"{total} {noun}" if total else "No objects")
        self.clear_filters_btn.setVisible(filtered)

    # -- actions ---------------------------------------------------------

    def set_action_state(self, has_objects: bool, has_selection: bool) -> None:
        """Disable the actions that have nothing to act on. Disabled rather
        than hidden, so the column does not jump as the selection changes."""
        for button in (self.move_up_btn, self.move_down_btn, self.del_obj_btn):
            button.setEnabled(has_selection)
        for button in (self.clear_all_btn, self.export_btn):
            button.setEnabled(has_objects)


class Sidebar(QWidget):
    """Panels beside the canvas, one at a time, picked from a rail of
    buttons on the window's edge."""

    _RAIL_W = T.ICON_SIZE + 2 * T.SPACING_ROW + 8

    def __init__(self, pages: list, parent=None, rail_side: str = "right"):
        """`pages`: (key, title, icon name, widget), in rail order.
        `rail_side`: the window edge the sidebar sits on, "left" or "right"."""
        super().__init__(parent)
        lay = ly.hbox(self, spacing=0)

        holder = QWidget()
        holder_layout = ly.vbox(holder, margin=T.MARGIN_WINDOW)
        self._stack = QStackedWidget()
        holder_layout.addWidget(self._stack)

        rail = QWidget()
        rail.setObjectName("panelRail")
        rail.setProperty("side", rail_side)
        # A plain QWidget draws no stylesheet background without this.
        rail.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        rail_layout = ly.vbox(rail, margin=4, spacing=4)
        self._buttons = QButtonGroup(self)
        self._buttons.setExclusive(True)
        self._keys: dict = {}
        for key, title, glyph, widget in pages:
            btn = QToolButton()
            btn.setIcon(icons.action_icon(glyph))
            btn.setCheckable(True)
            btn.setToolTip(title)
            btn.setAccessibleName(title)
            self._buttons.addButton(btn)
            rail_layout.addWidget(btn)
            index = self._stack.addWidget(widget)
            self._keys[key] = (index, btn)
            btn.clicked.connect(lambda checked=False, i=index: self._stack.setCurrentIndex(i))
        rail_layout.addStretch()
        if rail_side == "left":
            lay.addWidget(rail)
            lay.addWidget(holder, 1)
        else:
            lay.addWidget(holder, 1)
            lay.addWidget(rail)

        self.setMinimumWidth(max(w.minimumWidth() for *_, w in pages)
                             + 2 * T.MARGIN_WINDOW + self._RAIL_W)
        self.show_page(pages[0][0])

    def show_page(self, key: str) -> None:
        index, btn = self._keys[key]
        btn.setChecked(True)
        self._stack.setCurrentIndex(index)

    def current_page(self) -> QWidget:
        return self._stack.currentWidget()
