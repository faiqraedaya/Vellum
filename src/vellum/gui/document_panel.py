"""The Document panel: facts about the active document and the page on show.

Read-only. What a study needs to trace a measurement back to its source: the
file and whether it is saved, the page's real size and resolution, whether a
scale has been set, and the PDF's own metadata.
"""

from __future__ import annotations

import os
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QScrollArea, QSizePolicy, QWidget

from ..core import pages
from ..core.measure import format_sig
from . import layout as ly
from .theme import Tokens as T

# PDF dates: D:YYYYMMDDHHmmSS, every part after the year optional
# (ISO 32000-1, 7.9.4).
_PDF_DATE = re.compile(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?")

_METADATA = (("title", "Title"), ("author", "Author"), ("subject", "Subject"),
             ("keywords", "Keywords"), ("creator", "Created with"),
             ("producer", "PDF producer"), ("creationDate", "Created"),
             ("modDate", "Modified"), ("format", "PDF version"))


def _pdf_date(text: str) -> str:
    """A PDF date as YYYY-MM-DD HH:MM, or the text as stored if it is not
    one."""
    m = _PDF_DATE.match(text)
    if not m:
        return text
    y, mo, d, h, mi = m.groups()
    out = "-".join(p for p in (y, mo, d) if p)
    return f"{out} {h}:{mi or '00'}" if h else out


def _file_size(path: str) -> str:
    try:
        n = os.path.getsize(path)
    except OSError:
        return "—"
    if n < 1024 * 1024:
        return f"{n / 1024:,.0f} KB"
    return f"{n / (1024 * 1024):,.1f} MB"


class _Value(QLabel):
    """One line that elides in the middle when the panel is narrow, so a
    long path keeps both its drive and its last folder in view. The whole
    value is in the tooltip."""

    def __init__(self, text: str):
        super().__init__(text)
        self._full = text
        self.setToolTip(text)
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, self.width()))


class DocumentPanel(QWidget):
    """Call `refresh()` after a tab, page, object or save change."""

    MIN_WIDTH = 288

    def __init__(self, viewer, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(self.MIN_WIDTH)
        self._viewer = viewer

        outer = ly.vbox(self, spacing=T.SPACING_ROW)
        outer.addWidget(ly.heading("Document"))
        self._empty = ly.empty_state("Open a document to see its properties.")
        outer.addWidget(self._empty)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self._scroll, 1)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        # Built afresh each time, so only while it can be seen.
        if not self.isVisible():
            return
        v = self._viewer
        doc = v.current_document()
        self._empty.setVisible(doc is None)
        self._scroll.setVisible(doc is not None)
        if doc is None:
            return

        body = QWidget()
        outer = ly.vbox(body, spacing=T.SPACING_ROW)
        # One form for every section, so the values line up down the panel.
        lay = ly.form()
        outer.addLayout(lay)

        path = v.current_tab_file_path()
        status = ("Unsaved changes" if v.tab_is_modified(v.current_tab_index)
                  else "Saved" if path else "Not saved yet")
        self._section(lay, "File", [
            ("Name", v.current_tab_label()),
            ("Folder", os.path.dirname(path) if path else "Not saved yet"),
            ("Size", _file_size(path) if path else "—"),
            ("Status", status),
        ])

        objects, scaled = v.markup_summary()
        n = len(doc)
        self._section(lay, "Contents", [
            ("Pages", str(n)),
            ("Markups", f"{objects} on all pages"),
            ("Scale set", f"{scaled} of {n} page{'s' if n != 1 else ''}"),
        ])

        i = v.current_page
        page = doc[i]
        label = page.get_label() or str(i + 1)
        w_pt, h_pt = page.rect.width, page.rect.height
        size = (f"{w_pt / pages.PT_PER_INCH * pages.MM_PER_INCH:.0f} × "
                f"{h_pt / pages.PT_PER_INCH * pages.MM_PER_INCH:.0f} mm")
        paper = pages.paper_name(w_pt, h_pt)
        si = v.scale_info
        rows = [
            ("Page", f"{i + 1} of {n}"),
            ("Label", label),
            ("Size", f"{size}  ({paper})" if paper else size),
        ]
        if page.rotation:
            rows.append(("Rotation", f"{page.rotation}°"))
        rows += [
            ("Resolution", f"{v.current_tab_dpi()} px/in"),
            ("Scale", f"1 px = {si.scale_factor:.6g} {si.unit}" if si.unit != "px"
             else "Not set"),
        ]
        if v.rotation_deg:
            rows.append(("Grid rotation", f"{v.rotation_deg:.4f}° anticlockwise"))
        check = v.check_point_error()
        if check is not None:
            err, pct = check
            rows.append(("Check point", f"{format_sig(err)} {si.unit} off "
                                        f"({format_sig(pct, 2)} %)"))
        rows += [
            ("Markups", str(len(v.objects))),
        ]
        self._section(lay, "This page", rows)

        meta = doc.metadata or {}
        info = []
        for key, name in _METADATA:
            value = (meta.get(key) or "").strip()
            if value:
                info.append((name, _pdf_date(value) if key.endswith("Date") else value))
        if doc.is_encrypted or meta.get("encryption"):
            info.append(("Encryption", meta.get("encryption") or "Yes"))
        self._section(lay, "PDF information", info or [("", "None recorded")])

        outer.addStretch()
        bar = self._scroll.verticalScrollBar()
        scrolled = bar.value()
        old = self._scroll.takeWidget()
        if old is not None:
            old.deleteLater()
        self._scroll.setWidget(body)
        # Stay where the reader was once the new contents are laid out.
        QTimer.singleShot(0, lambda: bar.setValue(scrolled))

    @staticmethod
    def _section(form, title: str, rows: list) -> None:
        form.addRow(ly.heading(title))
        for name, value in rows:
            form.addRow(ly.field_label(name) if name else QLabel(""), _Value(value))
