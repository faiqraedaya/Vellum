"""The Pages panel: a thumbnail of every page of the active document.

Click a thumbnail to go to its page. Drag thumbnails to reorder the pages;
right-click for the page commands, which the main window supplies.
"""

from __future__ import annotations

from typing import List, Optional

import fitz  # PyMuPDF
from PySide6.QtCore import QPoint, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QListView, QListWidget, QListWidgetItem,
    QSlider, QWidget,
)

from . import layout as ly
from .theme import Tokens as T

# Thumbnail size range, the longest side in logical px. Below the minimum a
# page is a grey block; above the maximum one thumbnail fills the panel.
_SIZE_MIN = 64
_SIZE_MAX = 256
_SIZE_STEP = 16
_SIZE_DEFAULT = 128
# Thumbnails are drawn a few at a time so a long document never freezes the
# window; this many per pass, then the event loop runs.
_RENDER_BATCH = 4
# Wait this long after the size slider stops before redrawing at the new size.
_RESIZE_DELAY_MS = 150
# Within this many px of the list's top or bottom, a drag scrolls it.
_AUTOSCROLL_EDGE = 24
_AUTOSCROLL_STEP = 16
# Caption lines under each thumbnail: page number, then label.
_CAPTION_LINES = 2

_PAGE_ROLE = Qt.ItemDataRole.UserRole


def _page_icon(pm: QPixmap) -> QIcon:
    """An icon that shows the page as it is when selected too: left to
    itself Qt tints a selected icon with the highlight, which would wash
    the page out. The item's background marks the selection instead."""
    icon = QIcon(pm)
    icon.addPixmap(pm, QIcon.Mode.Selected)
    return icon


class _ThumbList(QListWidget):
    """Thumbnails in a wrapping grid, reordered by dragging.

    Qt's own drag and drop in icon mode places items freely instead of
    reordering them, so the drag is handled here: it draws where the pages
    would land, and on release reports the move without changing the list.
    The panel rebuilds once the document has changed.
    """

    pages_dropped = Signal(list, int)   # rows dragged, gap they land in (0..count)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(False)
        self.setUniformItemSizes(True)
        self.setWordWrap(True)
        self.setAlternatingRowColors(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._press: Optional[QPoint] = None
        self._press_row = -1
        self._press_to_qt = False      # Qt saw the press, so it sees the release
        self._defer_select = False     # pressed on a selected page: keep the selection to drag
        self._dragging = False
        self._gap = -1

    def selected_rows(self) -> List[int]:
        return sorted(self.row(item) for item in self.selectedItems())

    # -- dragging ------------------------------------------------------

    def mousePressEvent(self, event):
        self._dragging, self._gap, self._press = False, -1, None
        self._defer_select = self._press_to_qt = False
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        if event.button() == Qt.MouseButton.LeftButton and item is not None:
            self._press, self._press_row = pos, self.row(item)
            if item.isSelected() and event.modifiers() == Qt.KeyboardModifier.NoModifier:
                self._defer_select = True
                return
        self._press_to_qt = True
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            super().mouseMoveEvent(event)
            return
        pos = event.position().toPoint()
        if not self._dragging and \
                (pos - self._press).manhattanLength() >= QApplication.startDragDistance():
            self._dragging = True
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._dragging:
            bar = self.verticalScrollBar()
            if pos.y() < _AUTOSCROLL_EDGE:
                bar.setValue(bar.value() - _AUTOSCROLL_STEP)
            elif pos.y() > self.viewport().height() - _AUTOSCROLL_EDGE:
                bar.setValue(bar.value() + _AUTOSCROLL_STEP)
            self._gap = self._gap_at(pos)
            self.viewport().update()

    def mouseReleaseEvent(self, event):
        if self._dragging:
            rows, gap = self.selected_rows(), self._gap
            self._end_drag()
            if gap >= 0 and rows:
                self.pages_dropped.emit(rows, gap)
        elif self._defer_select:
            # A click, not a drag, on a selected page: select only it.
            item = self.item(self._press_row)
            if item is not None:
                self.clearSelection()
                self.setCurrentItem(item)
                item.setSelected(True)
        if self._press_to_qt:
            super().mouseReleaseEvent(event)
        self._press = None
        self._defer_select = self._press_to_qt = False

    def _end_drag(self):
        self._dragging, self._gap = False, -1
        self.viewport().unsetCursor()
        self.viewport().update()

    def _single_column(self) -> bool:
        return self.viewport().width() < 2 * self.gridSize().width()

    def _gap_at(self, pos: QPoint) -> int:
        """The gap between pages (0 = before the first) nearest `pos`."""
        if self.count() == 0:
            return 0
        item = self.itemAt(pos)
        if item is None:
            def distance(row: int) -> int:
                return (self.visualItemRect(self.item(row)).center() - pos).manhattanLength()
            item = self.item(min(range(self.count()), key=distance))
        rect = self.visualItemRect(item)
        after = (pos.y() > rect.center().y() if self._single_column()
                 else pos.x() > rect.center().x())
        return self.row(item) + (1 if after else 0)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._dragging or self._gap < 0 or self.count() == 0:
            return
        # A bar in the gap the pages will land in, before the page now there
        # or after the last one.
        at_end = self._gap >= self.count()
        rect = self.visualItemRect(self.item(self.count() - 1 if at_end else self._gap))
        painter = QPainter(self.viewport())
        painter.setPen(QPen(QColor(T.MARK_SELECTED), 3))
        if self._single_column():
            y = rect.bottom() if at_end else rect.top()
            painter.drawLine(rect.left(), y, rect.right(), y)
        else:
            x = rect.right() if at_end else rect.left()
            painter.drawLine(x, rect.top(), x, rect.bottom())
        painter.end()


class PagesPanel(QWidget):
    """Thumbnails of the active document's pages. Call `sync()` after a tab
    or page change, and `rebuild()` after pages are moved, added, removed
    or relabelled."""

    MIN_WIDTH = 288

    page_activated = Signal(int)
    pages_dropped = Signal(list, int)        # rows dragged, gap they land in
    context_menu_requested = Signal(QPoint)  # global position

    def __init__(self, viewer, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(self.MIN_WIDTH)
        self._viewer = viewer
        self._doc = None
        self._rendered: dict = {}       # row -> size its thumbnail was drawn at

        outer = ly.vbox(self, spacing=T.SPACING_ROW)
        outer.addWidget(ly.heading("Pages"))

        size_row = ly.hbox()
        size_row.addWidget(ly.caption("Thumbnail size"))
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(_SIZE_MIN, _SIZE_MAX)
        self._slider.setSingleStep(_SIZE_STEP)
        self._slider.setPageStep(_SIZE_STEP * 2)
        self._slider.setValue(QSettings("Vellum", "Vellum").value(
            "thumbnailSize", _SIZE_DEFAULT, type=int))
        self._slider.setToolTip("Size of the page thumbnails")
        self._slider.valueChanged.connect(self._on_size_changed)
        size_row.addWidget(self._slider, 1)
        outer.addLayout(size_row)

        self._list = _ThumbList()
        self._list.currentRowChanged.connect(self._on_current_row)
        self._list.pages_dropped.connect(self.pages_dropped)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        self._list.verticalScrollBar().valueChanged.connect(lambda *_: self._schedule())
        outer.addWidget(self._list, 1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._render_some)
        self._apply_size()

    # -- contents ------------------------------------------------------

    def sync(self) -> None:
        """Show the active document, rebuilding only if it is a different
        one, and select its current page."""
        if self._viewer.current_document() is not self._doc:
            self.rebuild()
        else:
            self._select_current()

    def rebuild(self) -> None:
        self._timer.stop()
        self._rendered.clear()
        self._doc = self._viewer.current_document()
        self._list.blockSignals(True)
        self._list.clear()
        if self._doc is not None:
            blank = _page_icon(self._blank())
            for i, label in enumerate(self._viewer.page_labels()):
                number = str(i + 1)
                caption = number if label == number else f"{number}\n{label}"
                item = QListWidgetItem(blank, caption)
                item.setData(_PAGE_ROLE, i)
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                item.setToolTip(f"Page {number}" + ("" if label == number else f": {label}"))
                self._list.addItem(item)
        self._list.blockSignals(False)
        self._select_current()
        self._schedule()

    def selected_pages(self) -> List[int]:
        return self._list.selected_rows()

    def _select_current(self):
        """Mark the page on show, unless it is already among the pages
        selected (a selection made for a page command stays)."""
        if self._doc is None:
            return
        current = self._viewer.current_page
        item = self._list.item(current)
        if item is None:
            return
        self._list.blockSignals(True)
        if not item.isSelected() or self._list.currentRow() != current:
            self._list.clearSelection()
            self._list.setCurrentItem(item)
            item.setSelected(True)
        self._list.blockSignals(False)
        self._list.scrollToItem(item)

    def _on_current_row(self, row: int):
        if row >= 0:
            self.page_activated.emit(row)

    def _on_context_menu(self, pos: QPoint):
        item = self._list.itemAt(pos)
        if item is not None and not item.isSelected():
            self._list.clearSelection()
            self._list.setCurrentItem(item)
            item.setSelected(True)
        self.context_menu_requested.emit(self._list.viewport().mapToGlobal(pos))

    # -- size ----------------------------------------------------------

    def _size(self) -> int:
        return self._slider.value()

    def _apply_size(self):
        size = self._size()
        line = self._list.fontMetrics().lineSpacing()
        self._list.setIconSize(QSize(size, size))
        self._list.setGridSize(QSize(size + 2 * T.SPACING_ROW + 8,
                                     size + _CAPTION_LINES * line + 2 * T.SPACING_ROW + 8))

    def _on_size_changed(self, size: int):
        QSettings("Vellum", "Vellum").setValue("thumbnailSize", size)
        self._apply_size()
        self._schedule(_RESIZE_DELAY_MS)

    # -- drawing -------------------------------------------------------

    def _blank(self) -> QPixmap:
        """Stands in for a thumbnail until it is drawn."""
        size = self._size()
        pm = QPixmap(size * 3 // 4, size)
        pm.fill(QColor(T.ink_hex(T.SURFACE_WASH)))
        return pm

    def _schedule(self, delay_ms: int = 0):
        if self._doc is not None:
            self._timer.start(delay_ms)

    def _render_some(self):
        """Draw a few of the thumbnails in view that are missing or at the
        wrong size, then come back for the rest."""
        doc = self._doc
        if doc is None or doc is not self._viewer.current_document():
            return
        size = self._size()
        view = self._list.viewport().rect()
        drawn = 0
        for row in range(min(self._list.count(), len(doc))):
            if self._rendered.get(row) == size:
                continue
            item = self._list.item(row)
            if not self._list.visualItemRect(item).intersects(view):
                continue
            item.setIcon(_page_icon(self._thumbnail(doc[row], size)))
            self._rendered[row] = size
            drawn += 1
            if drawn >= _RENDER_BATCH:
                self._timer.start(0)
                return

    def _thumbnail(self, page: fitz.Page, size: int) -> QPixmap:
        """`page` drawn with its longest side `size` logical px."""
        ratio = self.devicePixelRatioF()
        longest = max(page.rect.width, page.rect.height) or 1.0
        zoom = size * ratio / longest
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                     QImage.Format.Format_RGB888).copy()
        # Outlined, so a blank white page still shows where its edges are.
        painter = QPainter(img)
        painter.setPen(QColor(T.ink_hex(T.SURFACE_BORDER_STRONG)))
        painter.drawRect(0, 0, img.width() - 1, img.height() - 1)
        painter.end()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(ratio)
        return pm

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule()

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule()
