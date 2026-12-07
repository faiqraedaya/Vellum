"""The Search panel: find text in the open PDF and step through the hits."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QLineEdit, QListWidgetItem, QWidget,
)

from ..core.search import compile_query, find_text
from . import layout as ly
from .theme import Tokens as T

# More rows than anyone reads, and a list this long still fills quickly.
MAX_RESULTS = 2000
# Characters of the line shown either side of a match in the results.
_CONTEXT_CHARS = 40


def _snippet(context: str, start: int, end: int) -> str:
    a, b = max(0, start - _CONTEXT_CHARS), min(len(context), end + _CONTEXT_CHARS)
    return ("…" if a else "") + context[a:b] + ("…" if b < len(context) else "")


class SearchPanel(QWidget):
    """Search the page text of the active document. Only text that is part
    of the page is searched: a scanned drawing has none, and markups are
    found with the objects table's filter instead."""

    MIN_WIDTH = 288

    def __init__(self, viewer, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(self.MIN_WIDTH)
        self._viewer = viewer

        outer = ly.vbox(self, spacing=T.SPACING_ROW)
        outer.addWidget(ly.heading("Search"))

        row = ly.hbox()
        self.query = QLineEdit()
        self.query.setPlaceholderText("Text to find")
        self.query.setClearButtonEnabled(True)
        self.query.setMinimumHeight(T.CONTROL_HEIGHT)
        self.query.returnPressed.connect(self.search)
        row.addWidget(self.query, 1)
        row.addWidget(ly.button("Search", variant="primary", on_click=self.search))
        outer.addLayout(row)

        self.match_case = QCheckBox("Match case")
        self.whole_words = QCheckBox("Whole words only")
        self.regex = QCheckBox("Regular expression")
        self.regex.setToolTip("Python regular expression syntax, e.g. P-\\d+ for P-101, P-102 …")
        self.current_page = QCheckBox("Current page only")
        for check in (self.match_case, self.whole_words, self.regex, self.current_page):
            outer.addWidget(check)

        self._status = ly.status_label()
        outer.addWidget(self._status)

        self.results = ly.list_widget(
            empty_text="No results",
            selection=QAbstractItemView.SelectionMode.SingleSelection)
        self.results.currentItemChanged.connect(self._on_current)
        # Clicking the current hit again brings it back after panning away.
        self.results.itemClicked.connect(self._on_current)
        outer.addWidget(self.results, 1)

    def focus_query(self) -> None:
        self.query.setFocus()
        self.query.selectAll()

    def clear(self) -> None:
        """Forget the results: they belong to the document they came from."""
        self.results.clear()
        ly.set_status(self._status, "")
        self._viewer.clear_search_hit()

    def search(self) -> None:
        self.clear()
        doc = self._viewer.current_document()
        if doc is None:
            ly.set_status(self._status, "Open a document to search it.", "error")
            return
        try:
            pattern = compile_query(self.query.text(), match_case=self.match_case.isChecked(),
                                    whole_words=self.whole_words.isChecked(),
                                    regex=self.regex.isChecked())
        except ValueError as e:
            ly.set_status(self._status, str(e), "error")
            return
        pages = [self._viewer.current_page] if self.current_page.isChecked() else None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            hits = find_text(doc, pattern, self._viewer.current_tab_dpi(), pages)
        finally:
            QApplication.restoreOverrideCursor()

        if not hits:
            searched = pages if pages is not None else range(len(doc))
            has_text = any(doc[p].get_text("text").strip() for p in searched)
            ly.set_status(self._status, "No matches." if has_text else
                          "This document has no searchable text.")
            return
        for hit in hits[:MAX_RESULTS]:
            item = QListWidgetItem(f"Page {hit.page + 1}:  "
                                   f"{_snippet(hit.context, hit.start, hit.end)}")
            item.setToolTip(hit.context)
            item.setData(Qt.ItemDataRole.UserRole, (hit.page, hit.rect))
            self.results.addItem(item)
        n_pages = len({h.page for h in hits})
        text = (f"{len(hits)} match{'es' if len(hits) != 1 else ''} on "
                f"{n_pages} page{'s' if n_pages != 1 else ''}.")
        if len(hits) > MAX_RESULTS:
            text += f" Showing the first {MAX_RESULTS}."
        ly.set_status(self._status, text)

    def _on_current(self, item, _previous=None):
        if item is None:
            return
        page, rect = item.data(Qt.ItemDataRole.UserRole)
        self._viewer.show_search_hit(page, tuple(rect))
