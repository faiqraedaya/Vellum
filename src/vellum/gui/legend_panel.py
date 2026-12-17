"""The Legend panel: the settings of the active page's two legends.

Each legend has a title, a text size and a position (set by dragging it in
the window), and lists its entries in the order shown. An entry is ticked to
show it, renamed by editing it in place (an empty name restores the original)
and moved by dragging it in the list. Every change is one undoable step of the
page (ImageViewer.set_legend).
"""

from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDoubleSpinBox, QLineEdit, QListWidgetItem, QScrollArea,
    QWidget,
)

from ..core import legend
from . import layout as ly
from .theme import Tokens as T
from .viewer import _PEN_STYLES

_KEY_ROLE = Qt.ItemDataRole.UserRole
_NATURAL_ROLE = Qt.ItemDataRole.UserRole + 1


def _swatch_icon(entry: dict) -> QIcon:
    """The entry's swatch, as the legend draws it."""
    w, h = 26, 14
    pix = QPixmap(w, h)
    pix.fill(Qt.GlobalColor.transparent)
    if entry["swatch"] == "note":
        return QIcon(pix)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(entry["color"]), max(1.0, min(entry["width"], h / 2)))
    pen.setStyle(_PEN_STYLES.get(entry["style"], Qt.PenStyle.SolidLine))
    if entry["swatch"] == "line":
        p.setPen(pen)
        p.drawLine(QPointF(1, h / 2), QPointF(w - 1, h / 2))
    elif entry["swatch"] == "area":
        if entry["fill"]:
            fill = QColor(entry["fill"])
            fill.setAlphaF(max(0.0, min(1.0, entry["fill_opacity"])))
            p.setBrush(QBrush(fill))
        p.setPen(pen)
        p.drawRect(QRectF(2, 2, w - 4, h - 4))
    else:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(entry["color"])))
        p.drawEllipse(QPointF(w / 2, h / 2), 4, 4)
    p.end()
    return QIcon(pix)


class _LegendSection(QWidget):
    """The settings of one legend (core.legend key `key`)."""

    def __init__(self, viewer, key: str, heading: str, empty_text: str, parent=None):
        super().__init__(parent)
        self._viewer = viewer
        self._key = key
        self._sig = None
        self._building = False

        v = ly.vbox(self, spacing=T.SPACING_ROW)
        v.addWidget(ly.heading(heading))

        self.show_check = QCheckBox("Show")
        self.show_check.setToolTip("Draw this legend on the page and in the exported PDF")
        self.show_check.toggled.connect(lambda *_: self._apply())
        v.addWidget(self.show_check)

        form = ly.form()
        self.title_edit = QLineEdit()
        self.title_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        self.title_edit.editingFinished.connect(self._apply)
        form.addRow(ly.field_label("Title"), self.title_edit)
        self.font_spin = QDoubleSpinBox()
        # 0 is Default; below the smallest size the spin box has nothing else.
        self.font_spin.setRange(0.0, legend.MAX_FONT_PX)
        self.font_spin.setDecimals(1)
        self.font_spin.setSuffix(" px")
        self.font_spin.setSpecialValueText("Default")
        self.font_spin.setKeyboardTracking(False)
        self.font_spin.setToolTip("Height of the text in pixels, on screen and on the page; "
                                  "the rest of the legend scales with it. Default uses the "
                                  "labels' size. Dragging a corner of the legend sets it too.")
        self.font_spin.valueChanged.connect(lambda *_: self._apply())
        form.addRow(ly.field_label("Text size"), ly.value_field(self.font_spin))
        v.addLayout(form)

        v.addWidget(ly.caption("Tick to show, double-click to rename, drag to reorder. "
                               "Drag the legend in the window to move it, "
                               "and a corner of it to resize it."))
        self.entries = ly.list_widget(
            empty_text=empty_text,
            selection=QAbstractItemView.SelectionMode.SingleSelection)
        self.entries.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.entries.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.entries.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                     | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.entries.itemChanged.connect(self._on_entries_changed)
        self.entries.model().rowsMoved.connect(self._on_entries_changed)
        v.addWidget(self.entries, 1)

        row = ly.hbox()
        self.reset_pos_btn = ly.button(
            "Reset position", variant="quiet", on_click=self._reset_position,
            tooltip="Put the legend back in the top right corner")
        row.addWidget(self.reset_pos_btn)
        row.addWidget(ly.button(
            "Reset entries", variant="quiet", on_click=self._reset_entries,
            tooltip="Show every entry, in its first order, under its own name"))
        row.addStretch()
        v.addLayout(row)
        if key == legend.RISK:
            row = ly.hbox()
            row.addWidget(ly.button(
                "Line style…", variant="quiet", on_click=viewer.edit_risk_style,
                tooltip="Line width and level colours of the risk contours, for the whole document"))
            row.addStretch()
            v.addLayout(row)

    # -- from the page -----------------------------------------------------

    def sync(self) -> None:
        settings = self._viewer.legends[self._key]
        all_entries = self._viewer.legend_entries()[self._key]
        for w in (self.show_check, self.title_edit, self.font_spin):
            w.blockSignals(True)
        self.show_check.setChecked(settings.visible)
        if self.title_edit.text() != settings.title:
            self.title_edit.setText(settings.title)
        self.font_spin.setValue(settings.font_px)
        for w in (self.show_check, self.title_edit, self.font_spin):
            w.blockSignals(False)
        self.reset_pos_btn.setEnabled(settings.pos is not None)

        # Every entry, hidden ones too, in the legend's order.
        ordered = legend.arrange(all_entries, legend.LegendSettings(
            settings.title, order=settings.order, labels=settings.labels))
        natural = {e["key"]: e["label"] for e in all_entries}
        sig = [(e["key"], e["label"], e["key"] in settings.hidden, e["swatch"], e["color"],
                e["width"], e["style"], e["fill"], e["fill_opacity"]) for e in ordered]
        if sig == self._sig:
            return
        self._sig = sig
        self._building = True
        self.entries.clear()
        for e in ordered:
            item = QListWidgetItem(_swatch_icon(e), e["label"])
            item.setData(_KEY_ROLE, e["key"])
            item.setData(_NATURAL_ROLE, natural[e["key"]])
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                          | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEditable
                          | Qt.ItemFlag.ItemIsDragEnabled)
            item.setCheckState(Qt.CheckState.Unchecked if e["key"] in settings.hidden
                               else Qt.CheckState.Checked)
            item.setToolTip(natural[e["key"]])
            self.entries.addItem(item)
        self._building = False

    # -- to the page -------------------------------------------------------

    def _on_entries_changed(self, *_) -> None:
        if not self._building:
            # Deferred: the list must finish the edit or drop before it is
            # rebuilt.
            QTimer.singleShot(0, self._apply)

    def _apply(self) -> None:
        if self._viewer.current_tab_index < 0:
            return
        old = self._viewer.legends[self._key]
        new = deepcopy(old)
        new.visible = self.show_check.isChecked()
        new.title = self.title_edit.text().strip() or old.title
        new.font_px = self.font_spin.value()
        keys, hidden, labels = [], [], {}
        for row in range(self.entries.count()):
            item = self.entries.item(row)
            key = item.data(_KEY_ROLE)
            keys.append(key)
            if item.checkState() != Qt.CheckState.Checked:
                hidden.append(key)
            text = item.text().strip()
            if text and text != item.data(_NATURAL_ROLE):
                labels[key] = text
        # Entries not on the page now (an object hidden or renamed) keep
        # what was set for them, in case they come back.
        new.order = keys + [k for k in old.order if k not in keys]
        new.hidden = hidden + [k for k in old.hidden if k not in keys]
        new.labels = {**{k: v for k, v in old.labels.items() if k not in keys}, **labels}
        self._sig = None
        self._viewer.set_legend(self._key, new)
        # No change (an edit back to the same text) emits nothing: show the
        # page's settings again, e.g. an emptied title or label.
        self.sync()

    def _reset_position(self) -> None:
        new = deepcopy(self._viewer.legends[self._key])
        new.pos = None
        self._viewer.set_legend(self._key, new)

    def _reset_entries(self) -> None:
        new = deepcopy(self._viewer.legends[self._key])
        new.order, new.hidden, new.labels = [], [], {}
        self._sig = None
        self._viewer.set_legend(self._key, new)


class LegendPanel(QWidget):
    """The active page's standard legend and risk contour legend."""

    MIN_WIDTH = 288

    def __init__(self, viewer, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(self.MIN_WIDTH)
        self._viewer = viewer

        outer = ly.vbox(self, spacing=T.SPACING_ROW)
        self._empty = ly.empty_state("No document open")
        outer.addWidget(self._empty)

        body = QWidget()
        v = ly.vbox(body, spacing=T.SPACING_GROUP)
        self._sections = {
            legend.STANDARD: _LegendSection(
                viewer, legend.STANDARD, "Legend",
                "Contour references, and objects marked Show in legend, appear here"),
            legend.RISK: _LegendSection(
                viewer, legend.RISK, "Risk contour legend",
                "Risk contour levels appear here"),
        }
        for section in self._sections.values():
            v.addWidget(section, 1)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setWidget(body)
        outer.addWidget(self._scroll, 1)
        self.sync()

    def sync(self) -> None:
        """Show the active page's legend settings."""
        has_doc = self._viewer.current_tab_index >= 0
        self._empty.setVisible(not has_doc)
        self._scroll.setVisible(has_doc)
        if has_doc:
            for section in self._sections.values():
                section.sync()

    def focus(self, key: str) -> None:
        """Bring legend `key`'s settings into view."""
        self._scroll.ensureWidgetVisible(self._sections[key])
