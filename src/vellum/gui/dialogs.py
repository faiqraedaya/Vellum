import csv
import io
import json
import math
from decimal import Decimal
from typing import List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFontComboBox, QFormLayout, QHeaderView, QLineEdit,
    QPlainTextEdit, QPushButton, QSpinBox, QTableWidgetItem, QWidget,
)

from ..core import data_export, legend, risk
from ..core.measure import format_sig
from ..core.models import (
    MEASURABLE_KINDS, POINT_CONTOUR_KINDS, POLYLINE_CONTOUR_KINDS, DiagramObject,
)
from ..core.snap import MM_PER_INCH
from . import layout as ly
from .theme import Tokens as T, restyle

MAX_CONTOUR_LEVELS = 20
DEFAULT_CONTOUR_WIDTH = 2.0

# Width of the swatch a ColorButton draws, and of the column that holds one.
_SWATCH = T.ICON_SIZE
# Each column is wide enough for the control it holds, arrows included: a
# clipped distance or stroke width changes what the level means.
_COLOR_COLUMN_W = 124
# Wide enough for the largest distance the spin box accepts, not
# just for a typical one: a clipped distance is a wrong distance.
_DISTANCE_COLUMN_W = 224
_WIDTH_COLUMN_W = 124
_REFERENCE_COLUMN_W = 136
# Enough for every levels column at its own width, plus the window
# margins, so the table never has to scroll sideways to show a distance.
_LEVELS_TABLE_W = (_REFERENCE_COLUMN_W + _DISTANCE_COLUMN_W
                   + _WIDTH_COLUMN_W + _COLOR_COLUMN_W + 2 * T.MARGIN_WINDOW + 24)


def _color_row(button: QWidget):
    """Put a colour button (or other compact control) at its natural width,
    at the leading edge."""
    row = ly.hbox()
    row.addWidget(button)
    row.addStretch()
    return row


def _button_box(accept_text: str, parent: QDialog) -> QDialogButtonBox:
    """The dialog footer, with the accept button named after what it does.

    QDialogButtonBox is used everywhere so button order follows the platform,
    and the accept button is the one primary action in the footer.
    """
    box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                           | QDialogButtonBox.StandardButton.Cancel)
    ok = box.button(QDialogButtonBox.StandardButton.Ok)
    ok.setText(accept_text)
    ok.setProperty("variant", "primary")
    ok.setMinimumHeight(T.CONTROL_HEIGHT)
    restyle(ok)
    cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
    cancel.setMinimumHeight(T.CONTROL_HEIGHT)
    box.accepted.connect(parent.accept)
    box.rejected.connect(parent.reject)
    return box


class ColorButton(QPushButton):
    """A push button showing the current colour, which opens a colour picker.

    The colour of a mark is an encoded value, so it keeps its colour - and the
    button always names the colour in text beside the swatch, so the value is
    never carried by the swatch alone.
    """

    color_changed = Signal(str)

    def __init__(self, color="", parent=None):
        super().__init__(parent)
        self._color = QColor(color or T.MARK_POINT)
        self.setMinimumWidth(_COLOR_COLUMN_W - 8)
        self.setMinimumHeight(T.CONTROL_HEIGHT)
        self.clicked.connect(self._pick)
        self._refresh()

    def _refresh(self):
        # The swatch is an icon, NOT a background stylesheet: a background
        # stylesheet would be inherited by the QColorDialog opened as this
        # button's child and tint the whole picker.
        pm = QPixmap(_SWATCH, _SWATCH)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(T.ink_hex(T.SURFACE_BORDER_STRONG)), 1))
        p.setBrush(QBrush(self._color))
        p.drawRoundedRect(0, 0, _SWATCH - 1, _SWATCH - 1, 3, 3)
        p.end()
        self.setIcon(QIcon(pm))
        self.setText(self._color.name())
        self.setToolTip(f"Colour {self._color.name()} — click to change it")

    def _pick(self):
        c = QColorDialog.getColor(self._color, self.window(), "Select colour")
        if c.isValid() and c != self._color:
            self._color = c
            self._refresh()
            self.color_changed.emit(c.name())

    def color_name(self) -> str:
        return self._color.name()

    def set_color(self, color):
        self._color = QColor(color)
        self._refresh()


# Display label -> stored value for the line-style dropdown.
LINE_STYLES = [("Solid", "solid"), ("Dashed", "dashed"),
               ("Dotted", "dotted"), ("Dash-dot", "dashdot")]


class LineStyleControls(QWidget):
    """Compact width spin box + line-style dropdown, shared by the object
    dialogs so any line-based object can set its stroke."""

    changed = Signal()

    def __init__(self, width=0.0, style="solid", parent=None):
        super().__init__(parent)
        lay = ly.hbox(self)

        self._width = QDoubleSpinBox()
        self._width.setRange(0.5, 30.0)
        self._width.setSingleStep(0.5)
        self._width.setDecimals(1)
        self._width.setValue(width if width and width > 0 else 2.0)
        self._width.setMinimumHeight(T.CONTROL_HEIGHT)
        self._width.setMinimumWidth(88)
        self._width.setSuffix(" px")
        # A typed value counts once it is finished, not at every keystroke:
        # the properties panel applies each change as an undoable step.
        self._width.setKeyboardTracking(False)

        self._style = QComboBox()
        for label, val in LINE_STYLES:
            self._style.addItem(label, val)
        self.set_style(style)
        ly.choice_field(self._style, min_width=T.FIELD_MIN_W)

        # Each label sits beside its own control, with the gap to the next
        # pair visibly wider than the gap within a pair.
        lay.addWidget(ly.field_label("Width"))
        lay.addWidget(self._width)
        lay.addSpacing(T.SPACING_GROUP)
        lay.addWidget(ly.field_label("Style"))
        lay.addWidget(self._style, 1)
        self._width.valueChanged.connect(lambda *_: self.changed.emit())
        self._style.currentIndexChanged.connect(lambda *_: self.changed.emit())

    def set_style(self, style: str):
        idx = self._style.findData(style)
        self._style.setCurrentIndex(idx if idx >= 0 else 0)

    def width(self) -> float:
        return self._width.value()

    def style(self) -> str:
        return self._style.currentData()


# Display label -> PDF line-ending name, for arrowheads.
LINE_ENDS = [("None", "None"), ("Open arrow", "OpenArrow"),
             ("Closed arrow", "ClosedArrow")]


def _percent_spin(fraction: float) -> QSpinBox:
    spin = QSpinBox()
    spin.setRange(5, 100)
    spin.setSingleStep(5)
    spin.setSuffix(" %")
    spin.setValue(round(max(0.05, min(1.0, fraction)) * 100))
    spin.setMinimumHeight(T.CONTROL_HEIGHT)
    spin.setKeyboardTracking(False)
    return spin


def _ends_combo(value: str) -> QComboBox:
    combo = QComboBox()
    for label, val in LINE_ENDS:
        combo.addItem(label, val)
    idx = combo.findData(value)
    combo.setCurrentIndex(idx if idx >= 0 else 0)
    ly.choice_field(combo)
    return combo


class MarkupOptions:
    """The settings a markup has beyond its colour and line: whether its name
    and measurement are shown, whether it is listed in the page's legend, its
    opacity, fill, arrowheads and arc angles.
    Adds the rows that apply to `kind` to `form`; `values()` returns the same
    keys as the DiagramObject fields they set."""

    def __init__(self, kind: str, form, obj: Optional[DiagramObject] = None,
                 color: str = "", with_angles: bool = False):
        o = obj if obj is not None else DiagramObject(kind=kind)
        self._kind = kind
        self._show_label = self._measured = self._opacity = self._in_legend = None
        self._fill_check = self._fill_btn = self._fill_opacity = None
        self._start = self._end = None
        self._a1 = self._a2 = None

        if kind in MEASURABLE_KINDS or o.is_contour:
            row = ly.hbox()
            self._show_label = QCheckBox("Show label")
            self._show_label.setChecked(o.show_label)
            self._show_label.setToolTip("Draw the name on the drawing")
            row.addWidget(self._show_label)
            if kind in MEASURABLE_KINDS:
                self._measured = QCheckBox("Show measurement")
                self._measured.setChecked(o.measured)
                self._measured.setToolTip("Off: a plain markup with no measurement")
                row.addSpacing(T.SPACING_GROUP)
                row.addWidget(self._measured)
            row.addStretch()
            form.addRow(ly.field_label("Label"), row)

        if kind in legend.SWATCH:
            self._in_legend = QCheckBox("Show in legend")
            self._in_legend.setChecked(o.in_legend)
            self._in_legend.setToolTip(
                "List the name in the page's legend, next to a swatch in this colour. "
                "Objects with the same name share one entry.")
            form.addRow(ly.field_label("Legend"), self._in_legend)

        if kind != "point" and not o.is_contour:
            self._opacity = _percent_spin(o.opacity)
            self._opacity.setToolTip("How opaque the picture and its border are" if kind == "image"
                                     else "How opaque the line is")
            form.addRow(ly.field_label("Opacity"), _color_row(self._opacity))

        if kind in ("polygon", "ellipse", "rectangle"):
            row = ly.hbox()
            self._fill_check = QCheckBox("Fill")
            self._fill_btn = ColorButton(o.fill_color or color or T.MARK_MARKUP)
            self._fill_opacity = _percent_spin(o.fill_opacity if o.fill_color else 0.25)
            self._fill_opacity.setToolTip("How opaque the fill is")
            has_fill = bool(o.fill_color)
            self._fill_check.setChecked(has_fill)
            # The colour and its opacity only apply to a filled shape, so
            # they are disabled rather than left live and silently ignored.
            for w in (self._fill_btn, self._fill_opacity):
                w.setEnabled(has_fill)
                self._fill_check.toggled.connect(w.setEnabled)
            row.addWidget(self._fill_check)
            row.addWidget(self._fill_btn)
            row.addWidget(self._fill_opacity)
            row.addStretch()
            form.addRow(ly.field_label("Fill"), row)

        if kind == "arrow":
            ends = (list(o.line_ends) or ["None", "ClosedArrow"]) + ["None", "None"]
            row = ly.hbox()
            self._start = _ends_combo(ends[0])
            self._end = _ends_combo(ends[1])
            row.addWidget(ly.field_label("Start"))
            row.addWidget(self._start, 1)
            row.addSpacing(T.SPACING_GROUP)
            row.addWidget(ly.field_label("End"))
            row.addWidget(self._end, 1)
            form.addRow(ly.field_label("Arrowheads"), row)

        if kind == "arc" and with_angles:
            row = ly.hbox()
            self._a1, self._a2 = QDoubleSpinBox(), QDoubleSpinBox()
            for spin, value in ((self._a1, o.start_angle), (self._a2, o.end_angle)):
                spin.setRange(0.0, 360.0)
                spin.setDecimals(1)
                spin.setWrapping(True)
                spin.setSuffix(" °")
                spin.setValue(value % 360.0)
                spin.setMinimumHeight(T.CONTROL_HEIGHT)
                spin.setKeyboardTracking(False)
            row.addWidget(ly.field_label("From"))
            row.addWidget(self._a1, 1)
            row.addSpacing(T.SPACING_GROUP)
            row.addWidget(ly.field_label("To"))
            row.addWidget(self._a2, 1)
            form.addRow(ly.field_label("Arc"), row)
            form.addRow(QWidget(), ly.caption(
                "Degrees anticlockwise from 3 o'clock"))

    def connect(self, slot) -> None:
        """Call `slot` (no arguments) whenever one of these settings changes."""
        for check in (self._show_label, self._measured, self._in_legend, self._fill_check):
            if check is not None:
                check.toggled.connect(lambda *_: slot())
        for spin in (self._opacity, self._fill_opacity, self._a1, self._a2):
            if spin is not None:
                spin.valueChanged.connect(lambda *_: slot())
        for combo in (self._start, self._end):
            if combo is not None:
                combo.currentIndexChanged.connect(lambda *_: slot())
        if self._fill_btn is not None:
            self._fill_btn.color_changed.connect(lambda *_: slot())

    def values(self) -> dict:
        out = {}
        if self._show_label is not None:
            out["show_label"] = self._show_label.isChecked()
        if self._measured is not None:
            out["measured"] = self._measured.isChecked()
        if self._in_legend is not None:
            out["in_legend"] = self._in_legend.isChecked()
        if self._opacity is not None:
            out["opacity"] = self._opacity.value() / 100.0
        if self._fill_check is not None:
            filled = self._fill_check.isChecked()
            out["fill_color"] = self._fill_btn.color_name() if filled else ""
            out["fill_opacity"] = self._fill_opacity.value() / 100.0 if filled else 1.0
        if self._start is not None:
            out["line_ends"] = [self._start.currentData(), self._end.currentData()]
        if self._a1 is not None:
            out["start_angle"] = self._a1.value()
            out["end_angle"] = self._a2.value()
        return out


class ContourLevelsTable(QWidget):
    """Editor for a contour object's levels: a table of (reference value,
    distance, width, colour) rows, capped at MAX_CONTOUR_LEVELS."""

    _HEADERS = ("Reference value", "Distance", "Width", "Colour")

    levels_changed = Signal()

    def __init__(self, unit="px", levels=None, parent=None):
        super().__init__(parent)
        self._unit = unit
        v = ly.vbox(self)

        self._table = ly.results_table(
            [self._HEADERS[0], f"Distance ({unit})", self._HEADERS[2],
             self._HEADERS[3]],
            empty_text="No levels",
            editable=True,
        )
        header = self._table.horizontalHeader()
        # The reference name absorbs the slack, but never below a width that
        # still reads; the distance, the width and the colour hold their own
        # size, because a clipped distance changes what the level means.
        # ResizeToContents is not used here: it does not measure the spin boxes
        # and colour buttons in the cells, so the columns are given explicit
        # widths instead.
        header.setStretchLastSection(False)
        # The floor applies to every section, so it is the narrowest column's
        # width - the reference column's own floor comes from the dialog's
        # minimum width, which leaves it _REFERENCE_COLUMN_W of slack.
        header.setMinimumSectionSize(_WIDTH_COLUMN_W)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, _DISTANCE_COLUMN_W), (2, _WIDTH_COLUMN_W),
                              (3, _COLOR_COLUMN_W)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self._table.setColumnWidth(column, width)
        self._table.verticalHeader().setDefaultSectionSize(T.CONTROL_HEIGHT + 8)
        self._table.itemChanged.connect(lambda *_: self.levels_changed.emit())
        ly.align_headers(self._table, numeric_columns=(1, 2))
        v.addWidget(self._table, 1)

        row = ly.hbox()
        self._add_btn = ly.button("Add level", on_click=lambda: self.add_row())
        self._rem_btn = ly.button("Remove last", on_click=self.remove_last)
        row.addWidget(self._add_btn)
        row.addWidget(self._rem_btn)
        row.addStretch()
        v.addLayout(row)

        self._limit_note = ly.caption("")
        self._limit_note.setVisible(False)
        v.addWidget(self._limit_note)

        if levels:
            for lv in levels[:MAX_CONTOUR_LEVELS]:
                self.add_row(lv.get("reference", ""), lv.get("distance", 0.0),
                             lv.get("color"), lv.get("width"))
        else:
            self.add_row()
        self._sync_controls()

    def _sync_controls(self):
        """Disable what does not apply, and say why rather than leaving a trap."""
        n = self._table.rowCount()
        at_limit = n >= MAX_CONTOUR_LEVELS
        self._add_btn.setEnabled(not at_limit)
        self._rem_btn.setEnabled(n > 1)
        # Silent until it matters: the note exists to explain a disabled
        # button, not to count rows the user can see.
        self._limit_note.setText(
            f"Maximum of {MAX_CONTOUR_LEVELS} levels" if at_limit else "")
        self._limit_note.setVisible(at_limit)

    def add_row(self, reference="", distance=0.0, color=None, width=None):
        n = self._table.rowCount()
        if n >= MAX_CONTOUR_LEVELS:
            return
        if color is None:
            color = T.contour(n)
        self._table.insertRow(n)
        self._table.setItem(n, 0, ly.table_item(str(reference)))

        spin = QDoubleSpinBox()
        spin.setRange(0.0, 1e12)
        spin.setDecimals(4)
        spin.setValue(float(distance))
        spin.setSuffix(f" {self._unit}")
        spin.setToolTip(f"How far this level reaches, in {self._unit}")
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(lambda *_: self.levels_changed.emit())
        spin.setMinimumHeight(T.CONTROL_HEIGHT)
        self._table.setCellWidget(n, 1, spin)

        wspin = QDoubleSpinBox()
        wspin.setRange(0.5, 30.0)
        wspin.setSingleStep(0.5)
        wspin.setDecimals(1)
        wspin.setSuffix(" px")
        wspin.setValue(float(width) if width and float(width) > 0
                       else DEFAULT_CONTOUR_WIDTH)
        wspin.setToolTip("Stroke width of this level, in pixels")
        wspin.setMinimumHeight(T.CONTROL_HEIGHT)
        wspin.setKeyboardTracking(False)
        wspin.valueChanged.connect(lambda *_: self.levels_changed.emit())
        self._table.setCellWidget(n, 2, wspin)

        color_btn = ColorButton(color)
        color_btn.color_changed.connect(lambda *_: self.levels_changed.emit())
        self._table.setCellWidget(n, 3, color_btn)
        self._sync_controls()
        self.levels_changed.emit()

    def remove_last(self):
        if self._table.rowCount() > 1:
            self._table.removeRow(self._table.rowCount() - 1)
            self._sync_controls()
            self.levels_changed.emit()

    def levels(self) -> list:
        out = []
        for r in range(self._table.rowCount()):
            ref_item = self._table.item(r, 0)
            ref = ref_item.text().strip() if ref_item else ""
            spin = self._table.cellWidget(r, 1)
            dist = spin.value() if spin else 0.0
            wspin = self._table.cellWidget(r, 2)
            width = wspin.value() if wspin else DEFAULT_CONTOUR_WIDTH
            cbtn = self._table.cellWidget(r, 3)
            color = cbtn.color_name() if cbtn else T.contour(r)
            out.append({"reference": ref, "distance": dist,
                        "width": width, "color": color})
        return out


def levels_order_warning(levels) -> Optional[str]:
    """Return a warning message if contour distances aren't non-decreasing down
    the rows (each level should reach at least as far as the one above it), or
    None if the ordering is fine. Rows with no distance are ignored."""
    flagged = []
    prev = None
    for lv in levels:
        dist = float(lv.get("distance", 0) or 0)
        if dist <= 0:
            continue
        ref = lv.get("reference", "") or "(unnamed)"
        if prev is not None and dist < prev[1]:
            flagged.append(f"'{ref}' ({dist:g}) is closer than "
                           f"'{prev[0]}' ({prev[1]:g})")
        prev = (ref, dist)
    if not flagged:
        return None
    return ("Contour distances usually increase as the reference level becomes "
            "less severe: " + "; ".join(flagged)
            + ". The contour will still be created.")


class ContourLevelsDialog(QDialog):
    """Name + levels editor shown after a contour's geometry is placed."""

    def __init__(self, kind_label="Contour", unit="px", name="", levels=None,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{kind_label} levels")
        self.setMinimumWidth(_LEVELS_TABLE_W)

        layout = ly.window_layout(self)

        form = ly.form()
        self.name_edit = QLineEdit(name)
        self.name_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        form.addRow(ly.field_label("Name"), self.name_edit)
        layout.addLayout(form)

        section = ly.vbox()
        section.addWidget(ly.heading("Levels"))
        self._levels = ContourLevelsTable(unit, levels)
        section.addWidget(self._levels, 1)
        layout.addLayout(section, 1)

        # Ordering is checked inline and live: the levels stay on screen while
        # the user reads what is odd about them, and nothing blocks the way
        # out - an out-of-order contour is unusual, not invalid.
        self._status = ly.status_label()
        layout.addWidget(self._status)
        self._levels.levels_changed.connect(self._check_order)
        self._check_order()

        layout.addWidget(_button_box("Create contour", self))

    def _check_order(self):
        ly.set_status(self._status,
                      levels_order_warning(self._levels.levels()) or "",
                      "warning")

    def values(self) -> Tuple[str, list]:
        return self.name_edit.text().strip(), self._levels.levels()


def _scientific(value: float) -> str:
    """`value` in E notation with exactly the digits Python's repr keeps, e.g.
    1E-04 or 3.7E-05, so opening and closing an editor never rounds it."""
    if not math.isfinite(value):
        return repr(value)
    text = format(Decimal(repr(value)).normalize(), "E")
    mantissa, exponent = text.split("E")
    return f"{mantissa}E{int(exponent):+03d}"


class RiskLevelsTable(QWidget):
    """Editor for a risk contour's criteria: a table of (distance, risk per
    year) rows, capped at MAX_CONTOUR_LEVELS. A risk is typed as a number,
    e.g. 1E-04; one that is not a number reads back as NaN, which
    risk.levels_error reports."""

    levels_changed = Signal()

    def __init__(self, unit="px", levels=None, parent=None):
        super().__init__(parent)
        self._unit = unit
        v = ly.vbox(self)

        self._table = ly.results_table(
            self._headers(False),
            empty_text="No criteria",
            editable=True,
        )
        header = self._table.horizontalHeader()
        # As in ContourLevelsTable: the distance holds the width its spin box
        # needs, and the risk takes the rest.
        header.setStretchLastSection(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(0, _DISTANCE_COLUMN_W)
        self._table.verticalHeader().setDefaultSectionSize(T.CONTROL_HEIGHT + 8)
        self._table.itemChanged.connect(lambda *_: self.levels_changed.emit())
        ly.align_headers(self._table, numeric_columns=(0, 1))
        v.addWidget(self._table, 1)

        row = ly.hbox()
        self._add_btn = ly.button("Add criterion", on_click=lambda: self.add_row())
        self._rem_btn = ly.button("Remove last", on_click=self.remove_last)
        row.addWidget(self._add_btn)
        row.addWidget(self._rem_btn)
        row.addStretch()
        v.addLayout(row)

        self._limit_note = ly.caption("")
        self._limit_note.setVisible(False)
        v.addWidget(self._limit_note)

        if levels:
            for lv in levels[:MAX_CONTOUR_LEVELS]:
                self.add_row(lv.get("distance", 0.0), lv.get("risk"))
        else:
            self.add_row()
        self._sync_controls()

    def _headers(self, spread: bool) -> list:
        if spread:
            return [f"Reach ({self._unit})", "Frequency for the whole line (/yr)"]
        return [f"Distance ({self._unit})", "Risk (/yr)"]

    def set_spread(self, spread: bool) -> None:
        """Title the columns for spread rows (reach, frequency for the whole
        line) or for criteria (distance, risk)."""
        self._table.setHorizontalHeaderLabels(self._headers(spread))
        ly.align_headers(self._table, numeric_columns=(0, 1))

    def _sync_controls(self):
        n = self._table.rowCount()
        at_limit = n >= MAX_CONTOUR_LEVELS
        self._add_btn.setEnabled(not at_limit)
        self._rem_btn.setEnabled(n > 1)
        self._limit_note.setText(
            f"Maximum of {MAX_CONTOUR_LEVELS} criteria" if at_limit else "")
        self._limit_note.setVisible(at_limit)

    def add_row(self, distance=0.0, risk_per_yr=None):
        n = self._table.rowCount()
        if n >= MAX_CONTOUR_LEVELS:
            return
        self._table.insertRow(n)
        spin = QDoubleSpinBox()
        spin.setRange(0.0, 1e12)
        spin.setDecimals(4)
        spin.setValue(float(distance))
        spin.setSuffix(f" {self._unit}")
        spin.setToolTip(f"Distance from the source (spread: reach of the release), "
                        f"in {self._unit}")
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(lambda *_: self.levels_changed.emit())
        spin.setMinimumHeight(T.CONTROL_HEIGHT)
        self._table.setCellWidget(n, 0, spin)
        text = "" if risk_per_yr is None else _scientific(float(risk_per_yr))
        self._table.setItem(n, 1, ly.table_item(text, numeric=True))
        self._sync_controls()
        self.levels_changed.emit()

    def remove_last(self):
        if self._table.rowCount() > 1:
            self._table.removeRow(self._table.rowCount() - 1)
            self._sync_controls()
            self.levels_changed.emit()

    def levels(self) -> list:
        out = []
        for r in range(self._table.rowCount()):
            spin = self._table.cellWidget(r, 0)
            item = self._table.item(r, 1)
            try:
                risk_per_yr = float(item.text().strip()) if item else math.nan
            except ValueError:
                risk_per_yr = math.nan
            out.append({"distance": spin.value() if spin else 0.0, "risk": risk_per_yr})
        return out


def risk_levels_status(levels, spread: bool = False) -> Tuple[str, str]:
    """(message, status kind) for a risk contour's rows: what makes them
    unusable, else a note on unusual ones, else nothing."""
    error = risk.levels_error(levels, spread)
    if error:
        return error, "error"
    return risk.levels_warning(levels, spread) or "", "warning"


class SpreadOption(QWidget):
    """The "Spread risk along the line" box of a polyline risk contour, and
    the line's length, shown while it is ticked so it can be checked against
    the route's own length."""

    toggled = Signal(bool)

    def __init__(self, checked: bool, length: float, unit: str, parent=None):
        super().__init__(parent)
        self._unit = unit
        v = ly.vbox(self, margin=0)
        self.check = QCheckBox("Spread risk along the line")
        self.check.setChecked(checked)
        self.check.setToolTip(
            "Each row is a release case, equally likely anywhere on the line: its "
            "frequency for the whole line is shared out along it")
        self.check.toggled.connect(self._on_toggled)
        v.addWidget(self.check)
        self._length = ly.caption("")
        v.addWidget(self._length)
        self.set_length(length)
        self._length.setVisible(checked)

    def set_length(self, length: float) -> None:
        self._length.setText(f"Line length: {format_sig(length)} {self._unit}")

    def is_checked(self) -> bool:
        return self.check.isChecked()

    def _on_toggled(self, on: bool) -> None:
        self._length.setVisible(on)
        self.toggled.emit(on)


class RiskLevelsDialog(QDialog):
    """Name + risk criteria editor shown after a risk contour's geometry is
    placed. The accept button stays off until the criteria are usable."""

    def __init__(self, kind_label="Risk contour", unit="px", name="",
                 line_length: Optional[float] = None, parent=None):
        """`line_length` (world units) offers the spread option, for a
        polyline; None for a point."""
        super().__init__(parent)
        self.setWindowTitle(f"{kind_label} criteria")
        self.setMinimumWidth(_DISTANCE_COLUMN_W + _REFERENCE_COLUMN_W * 2
                             + 2 * T.MARGIN_WINDOW + 24)

        layout = ly.window_layout(self)
        form = ly.form()
        self.name_edit = QLineEdit(name)
        self.name_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        form.addRow(ly.field_label("Name"), self.name_edit)
        layout.addLayout(form)

        section = ly.vbox()
        section.addWidget(ly.heading("Criteria"))
        self._spread = None
        if line_length is not None:
            self._spread = SpreadOption(False, line_length, unit)
            section.addWidget(self._spread)
        self._levels = RiskLevelsTable(unit)
        section.addWidget(self._levels, 1)
        layout.addLayout(section, 1)

        self._status = ly.status_label()
        layout.addWidget(self._status)
        self._buttons = _button_box("Create risk contour", self)
        layout.addWidget(self._buttons)
        self._levels.levels_changed.connect(self._check)
        if self._spread is not None:
            self._spread.toggled.connect(self._levels.set_spread)
            self._spread.toggled.connect(self._check)
        self._check()

    def spread(self) -> bool:
        return self._spread is not None and self._spread.is_checked()

    def _check(self):
        message, kind = risk_levels_status(self._levels.levels(), self.spread())
        ly.set_status(self._status, message, kind)
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(kind != "error")

    def values(self) -> Tuple[str, list]:
        return self.name_edit.text().strip(), self._levels.levels()


class RiskStyleDialog(QDialog):
    """Set how a document's summed risk contour lines are drawn: their
    stroke width, and the colour of each decade (core.risk.decade_color)."""

    def __init__(self, width: float, colors, default_colors, parent=None):
        """`colors` are the decade colours now, `default_colors` those that
        Reset colours restores; both run from RAMP_TOP_EXPONENT down."""
        super().__init__(parent)
        self.setWindowTitle("Risk contour style")
        self.setMinimumWidth(T.MIN_DIALOG_W)
        self._defaults = tuple(default_colors)

        self.spin = QDoubleSpinBox()
        # Down to a hairline for a dense report figure; up to the levels
        # table's own maximum.
        self.spin.setRange(0.25, 30.0)
        self.spin.setSingleStep(0.25)
        self.spin.setDecimals(2)
        self.spin.setSuffix(" px")
        self.spin.setValue(width)
        self.spin.setToolTip("Stroke width of every risk contour line in this document, "
                             "in pixels of the page image")

        layout = ly.window_layout(self)
        form = ly.form()
        form.addRow(ly.field_label("Line width"), ly.value_field(self.spin))
        layout.addLayout(form)

        section = ly.vbox()
        section.addWidget(ly.heading("Colours"))
        colours = ly.form()
        self._buttons = []
        last = len(colors) - 1
        for i, color in enumerate(colors):
            label = risk.decade_label(risk.RAMP_TOP_EXPONENT - i)
            # The ends of the ramp also colour every decade beyond them.
            if i == 0:
                label += " and above"
            elif i == last:
                label += " and below"
            btn = ColorButton(color)
            self._buttons.append(btn)
            colours.addRow(ly.field_label(label), _color_row(btn))
        section.addLayout(colours)
        section.addLayout(ly.action_row(ly.button(
            "Reset colours", on_click=self._reset,
            tooltip="Back to the colours Vellum starts with")))
        layout.addLayout(section)
        layout.addWidget(_button_box("Apply style", self))

    def _reset(self):
        for btn, color in zip(self._buttons, self._defaults):
            btn.set_color(color)

    def width(self) -> float:
        return self.spin.value()

    def colors(self) -> tuple:
        return tuple(btn.color_name() for btn in self._buttons)


class GridSpacingDialog(QDialog):
    """Set the grid spacing: on the page as printed, in mm or inches, or in
    the drawing's own unit at its scale (unit WORLD)."""

    WORLD = "world"

    def __init__(self, spacing: float, unit: str, world_unit: str, world_per_mm: float,
                 parent=None):
        """`spacing` is in `unit`; `world_per_mm` converts the page's
        millimetres to drawing units, so a change of unit keeps the spacing."""
        super().__init__(parent)
        self.setWindowTitle("Grid spacing")
        self.setMinimumWidth(T.MIN_DIALOG_W)
        # A zero scale (two equal coordinates typed) has nothing to convert
        # with; the grid then falls back to the spacing on paper.
        self._mm_per = {"mm": 1.0, "in": MM_PER_INCH,
                        self.WORLD: 1.0 / world_per_mm if world_per_mm > 0 else 1.0}
        unit = unit if unit in self._mm_per else "mm"

        self.spacing_spin = QDoubleSpinBox()
        # Wide enough for a 1 km grid typed in mm, or a fraction of a
        # millimetre on paper.
        self.spacing_spin.setRange(0.001, 1e9)
        self.spacing_spin.setDecimals(3)
        self.spacing_spin.setValue(spacing)

        self.unit_combo = QComboBox()
        self.unit_combo.addItem("mm on the page", "mm")
        self.unit_combo.addItem("in on the page", "in")
        self.unit_combo.addItem(f"{world_unit} on the drawing, to its scale", self.WORLD)
        self.unit_combo.setCurrentIndex(self.unit_combo.findData(unit))
        self._unit = unit
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)

        layout = ly.window_layout(self)
        form = ly.form()
        form.addRow(ly.field_label("Spacing"), ly.value_field(self.spacing_spin))
        form.addRow(ly.field_label("Unit"), ly.choice_field(self.unit_combo))
        layout.addLayout(form)
        layout.addWidget(_button_box("Set spacing", self))

    def _on_unit_changed(self, _index: int) -> None:
        # Keep the same spacing, shown in the new unit.
        unit = self.unit_combo.currentData()
        mm = self.spacing_spin.value() * self._mm_per[self._unit]
        self._unit = unit
        self.spacing_spin.setValue(mm / self._mm_per[unit])

    def values(self) -> Tuple[float, str]:
        """(spacing, its unit: "mm", "in" or WORLD)."""
        return self.spacing_spin.value(), self._unit


class ScaleDistanceDialog(QDialog):
    """Set the scale from a distance the user already knows."""

    _PRESETS = ["mm", "cm", "m", "km", "in", "ft"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Set scale from a known distance")
        self.setMinimumWidth(440)

        layout = ly.window_layout(self)

        form = ly.form()
        self.distance_spin = QDoubleSpinBox()
        self.distance_spin.setRange(1e-9, 1e12)
        self.distance_spin.setDecimals(6)
        self.distance_spin.setValue(1.0)
        form.addRow(ly.field_label("Known distance"),
                    ly.value_field(self.distance_spin))

        self.unit_edit = QLineEdit("m")
        self.unit_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        form.addRow(ly.field_label("Unit"), self.unit_edit)

        presets = ly.hbox()
        for unit in self._PRESETS:
            btn = ly.button(unit, on_click=lambda checked=False, u=unit:
                            self.unit_edit.setText(u))
            # Sized to its label rather than fixed: a unit that clips changes
            # what every measurement in the drawing means.
            btn.setMinimumWidth(48)
            presets.addWidget(btn)
        presets.addStretch()
        form.addRow(ly.field_label("Presets"), presets)
        layout.addLayout(form)

        layout.addWidget(_button_box("Set scale", self))

    def values(self) -> Tuple[float, str]:
        return self.distance_spin.value(), self.unit_edit.text().strip() or "px"


class ScaleCoordsDialog(QDialog):
    """Calibrate from the coordinates of two clicked points: the first
    becomes the origin, and the pair sets the scale and rotation."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Calibrate from known coordinates")
        self.setMinimumWidth(440)

        layout = ly.window_layout(self)
        form = ly.form()
        self._spins = {}
        # The labels name the clicked point each field belongs to; the keys
        # stay X1/Y1/X2/Y2 because that is the order values() returns.
        for name, label in (("X1", "Point 1 X"), ("Y1", "Point 1 Y"),
                            ("X2", "Point 2 X"), ("Y2", "Point 2 Y")):
            spin = QDoubleSpinBox()
            spin.setRange(-1e12, 1e12)
            spin.setDecimals(6)
            form.addRow(ly.field_label(label), ly.value_field(spin))
            self._spins[name] = spin

        self.unit_edit = QLineEdit("m")
        self.unit_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        form.addRow(ly.field_label("Unit"), self.unit_edit)
        layout.addLayout(form)

        self._check = QCheckBox("Then click a third known point to check the calibration")
        layout.addWidget(self._check)

        layout.addWidget(_button_box("Calibrate", self))

    def values(self) -> Tuple[Tuple[float, float, float, float], str]:
        coords = tuple(self._spins[k].value() for k in ("X1", "Y1", "X2", "Y2"))
        return coords, self.unit_edit.text().strip() or "px"

    def wants_check(self) -> bool:
        return self._check.isChecked()


_KIND_DISPLAY = {
    "point":    "point",
    "distance": "line",
    "angle":    "angle",
    "polygon":  "polygon",
    "polyline": "polyline",
    "arrow":    "arrow",
    "rectangle": "rectangle",
    "arc":      "arc",
    "image":    "image",
}

# Default mark colour per kind, so a new object is legible before the user
# picks anything. The mapping itself lives in theme.py.
_KIND_DEFAULT_COLOR = {
    "point":    T.MARK_POINT,
    "distance": T.MARK_DISTANCE,
    "angle":    T.MARK_ANGLE,
    "polygon":  T.MARK_POLYGON,
    "polyline": T.MARK_POLYLINE,
    "ellipse":  T.MARK_ELLIPSE,
    "textbox":  T.MARK_TEXTBOX,
    "arrow":    T.MARK_MARKUP,
    "rectangle": T.MARK_MARKUP,
    "arc":      T.MARK_MARKUP,
    "callout":  T.MARK_MARKUP,
    "image":    T.MARK_MARKUP,
}


class NameDialog(QDialog):
    """Label a newly placed object and choose how it is drawn."""

    def __init__(self, kind: str = "point", default: str = "",
                 color: str = "", parent=None):
        super().__init__(parent)
        display = _KIND_DISPLAY.get(kind, kind.replace("_", " "))
        self.setWindowTitle(f"Label this {display}")
        self.setMinimumWidth(480)

        layout = ly.window_layout(self)
        form = ly.form()

        self.edit = QLineEdit(default)
        self.edit.setMinimumHeight(T.CONTROL_HEIGHT)
        self.edit.selectAll()
        form.addRow(ly.field_label("Label"), self.edit)

        self._color_btn = ColorButton(
            color or _KIND_DEFAULT_COLOR.get(kind, T.MARK_POINT))
        form.addRow(ly.field_label("Colour"), _color_row(self._color_btn))

        # Line width/style for every line-based object (not plain points).
        self._line = None
        if kind != "point":
            self._line = LineStyleControls()
            form.addRow(ly.field_label("Line"), self._line)
        self._options = MarkupOptions(kind, form, color=self._color_btn.color_name())

        layout.addLayout(form)
        layout.addWidget(_button_box(f"Add {display}", self))

    def options(self) -> dict:
        """Measurement, opacity, fill and arrowhead settings that apply."""
        return self._options.values()

    def label(self) -> str:
        return self.edit.text()

    def color(self) -> str:
        return self._color_btn.color_name()

    def line_width(self) -> float:
        return self._line.width() if self._line else 0.0

    def line_style(self) -> str:
        return self._line.style() if self._line else "solid"


class SetOriginDialog(QDialog):
    """Ask the user what world coordinates a clicked point corresponds to:
    the origin, or a calibration check point."""

    def __init__(self, parent=None, title: str = "Set origin coordinates",
                 action: str = "Set origin"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(T.MIN_DIALOG_W)

        layout = ly.window_layout(self)

        form = ly.form()
        self._wx = QDoubleSpinBox()
        self._wx.setRange(-1e12, 1e12); self._wx.setDecimals(6); self._wx.setValue(0.0)
        self._wy = QDoubleSpinBox()
        self._wy.setRange(-1e12, 1e12); self._wy.setDecimals(6); self._wy.setValue(0.0)
        form.addRow(ly.field_label("World X"), ly.value_field(self._wx))
        form.addRow(ly.field_label("World Y"), ly.value_field(self._wy))
        layout.addLayout(form)

        layout.addWidget(_button_box(action, self))

    def values(self) -> tuple:
        return self._wx.value(), self._wy.value()


def parse_xy_csv(text: str) -> List[Tuple[float, float]]:
    """Read X,Y vertex pairs from CSV text, one vertex per row.

    Columns may be split by commas or by tabs (a spreadsheet puts tabs on the
    clipboard). Blank rows are ignored, and a first row that is not numeric is
    taken as a header and skipped. Any other row that is not exactly two
    finite numbers raises ValueError naming the row, so a bad paste never
    becomes a silently wrong vertex.
    """
    rows = [line for line in text.splitlines() if line.strip()]
    delimiter = "\t" if any("\t" in line for line in rows) else ","
    points: List[Tuple[float, float]] = []
    for n, row in enumerate(csv.reader(rows, delimiter=delimiter), start=1):
        cells = [cell.strip() for cell in row]
        while cells and not cells[-1]:   # trailing delimiters, e.g. "1,2,"
            cells.pop()
        try:
            values = [float(cell) for cell in cells]
        except ValueError:
            if n == 1:
                continue
            raise ValueError(f"Row {n} is not a pair of numbers: {rows[n - 1]}")
        if len(values) != 2:
            raise ValueError(
                f"Row {n} has {len(values)} values; expected X and Y: {rows[n - 1]}")
        if not all(math.isfinite(v) for v in values):
            raise ValueError(f"Row {n} is not a finite X,Y pair: {rows[n - 1]}")
        points.append((values[0], values[1]))
    return points


class ObjectPropertiesForm(QWidget):
    """The editable properties of a placed object other than a text box or
    callout: name, colour, line, markup options (only the label for a
    contour), its vertices in world coordinates, and a contour's levels.

    Emits `changed` after each finished edit (a typed value once Enter is
    pressed or focus leaves, a pick at once); `values()` then holds it.
    """

    changed = Signal()

    _CORNERS = ["Corner 1", "Corner 2"]
    _VERTEX_LABELS = {
        "distance": ["P1", "P2"],
        "angle":    ["P1 (arm)", "P2 (vertex)", "P3 (arm)"],
        "polyline": [],   # dynamically numbered
        "arrow":    ["Tail", "Tip"],
        "ellipse":  _CORNERS,
        "rectangle": _CORNERS,
        "arc":      _CORNERS,
        "image":    _CORNERS,
    }

    def __init__(self, obj: DiagramObject, world_pts: list, unit: str = "px",
                 parent=None):
        super().__init__(parent)
        kind = obj.kind
        self._kind = kind
        self._is_contour = obj.is_contour
        self._unit = unit
        # Vertices go back only once edited here, so changing a colour never
        # rounds the geometry to the precision the table shows.
        self._geometry_edited = False

        layout = ly.vbox(self, spacing=T.SPACING_GROUP)

        form = ly.form()
        # In a narrow side panel a label goes above its field rather than
        # pushing the field off the edge.
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.name_edit = QLineEdit(obj.name)
        self.name_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        self.name_edit.editingFinished.connect(self.changed.emit)
        form.addRow(ly.field_label("Name"), self.name_edit)
        self._color_btn = None
        self._line = None
        self._border = None
        self._options = None
        if not self._is_contour:
            if kind == "image":
                self._border = QCheckBox("Draw a border round the picture")
                self._border.setChecked(obj.border)
                self._border.toggled.connect(lambda *_: self.changed.emit())
                form.addRow(ly.field_label("Border"), self._border)
            self._color_btn = ColorButton(
                obj.color or _KIND_DEFAULT_COLOR.get(kind, T.MARK_POINT))
            self._color_btn.color_changed.connect(lambda *_: self.changed.emit())
            form.addRow(ly.field_label("Colour"), _color_row(self._color_btn))
            if kind != "point":
                self._line = LineStyleControls(obj.line_width, obj.line_style)
                self._line.changed.connect(self.changed.emit)
                form.addRow(ly.field_label("Line"), self._line)
            if self._border is not None:
                # The colour and line only apply to a border, so they are
                # disabled rather than left live and silently ignored.
                for w in (self._color_btn, self._line):
                    w.setEnabled(obj.border)
                    self._border.toggled.connect(w.setEnabled)
            self._options = MarkupOptions(kind, form, obj, color=self._color_btn.color_name(),
                                          with_angles=True)
        else:
            # A contour's colour and line are set per level, leaving only
            # its label here.
            self._options = MarkupOptions(kind, form, obj)
        if self._options is not None:
            self._options.connect(self.changed.emit)
        layout.addLayout(form)

        self._levels = None
        self._table = None
        if kind in ("point", *POINT_CONTOUR_KINDS):
            wx, wy = world_pts[0] if world_pts else (0.0, 0.0)
            self._wx = QDoubleSpinBox()
            self._wx.setRange(-1e12, 1e12); self._wx.setDecimals(6); self._wx.setValue(wx)
            self._wy = QDoubleSpinBox()
            self._wy.setRange(-1e12, 1e12); self._wy.setDecimals(6); self._wy.setValue(wy)
            for spin in (self._wx, self._wy):
                spin.setKeyboardTracking(False)
                spin.valueChanged.connect(self._on_geometry_edited)
            pf = ly.form()
            pf.addRow(ly.field_label(f"World X ({unit})"), ly.value_field(self._wx))
            pf.addRow(ly.field_label(f"World Y ({unit})"), ly.value_field(self._wy))
            layout.addLayout(pf)
        else:
            section = ly.vbox()
            section.addWidget(ly.heading("Vertices"))
            self._table = ly.results_table(
                [f"World X ({unit})", f"World Y ({unit})"],
                empty_text="This object has no vertices.",
                stretch_last=False, editable=True,
            )
            self._table.verticalHeader().setVisible(True)
            # X and Y share the width, so neither is off the panel's edge.
            self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            ly.align_headers(self._table, numeric_columns=(0, 1))
            v_labels = self._VERTEX_LABELS.get(
                kind, [f"P{i+1}" for i in range(len(world_pts))])
            self._fill_vertices(world_pts, v_labels)
            self._table.itemChanged.connect(self._on_geometry_edited)
            section.addWidget(self._table, 1)

            if kind in ("polygon", "polyline", *POLYLINE_CONTOUR_KINDS):
                btn_row = ly.hbox()
                self._add_btn = ly.button(
                    "Add vertex", on_click=self._add_row,
                    tooltip="Add a vertex on top of the last one, then type where it goes.")
                self._rem_btn = ly.button("Remove last", on_click=self._remove_row)
                btn_row.addWidget(self._add_btn)
                btn_row.addWidget(self._rem_btn)
                btn_row.addStretch()
                section.addLayout(btn_row)
                csv_row = ly.hbox()
                csv_row.addWidget(ly.button(
                    "Copy CSV", on_click=self._copy_csv,
                    tooltip="Copy the vertices to the clipboard as X,Y rows."))
                csv_row.addWidget(ly.button(
                    "Paste CSV", on_click=self._paste_csv,
                    tooltip="Replace the vertices with X,Y rows from the "
                            "clipboard. A header row is skipped."))
                csv_row.addStretch()
                section.addLayout(csv_row)
                self._sync_vertex_controls()
            layout.addLayout(section, 1)

        self._is_risk = obj.is_risk_contour
        self._spread = None
        if self._is_contour:
            section = ly.vbox()
            section.addWidget(ly.heading("Criteria" if self._is_risk else "Levels"))
            if kind == "polyline_risk_contour":
                self._spread = SpreadOption(obj.spread, risk.line_length(world_pts), unit)
                section.addWidget(self._spread)
            self._levels = (RiskLevelsTable(unit, obj.levels) if self._is_risk
                            else ContourLevelsTable(unit, obj.levels))
            self._levels.levels_changed.connect(self._on_levels_changed)
            if self._spread is not None:
                self._levels.set_spread(obj.spread)
                self._spread.toggled.connect(self._levels.set_spread)
                self._spread.toggled.connect(self._on_levels_changed)
            section.addWidget(self._levels, 1)
            layout.addLayout(section, 1)

        self._status = ly.status_label()
        layout.addWidget(self._status)
        if self._is_contour:
            self._check_order()

    def _fill_vertices(self, world_pts: list, labels: list) -> None:
        """Put `world_pts` in the vertex table without it counting as an edit."""
        self._table.blockSignals(True)
        self._table.setRowCount(len(world_pts))
        for row, (wx, wy) in enumerate(world_pts):
            lbl = labels[row] if row < len(labels) else f"P{row+1}"
            self._table.setVerticalHeaderItem(row, QTableWidgetItem(lbl))
            self._table.setItem(row, 0, ly.table_item(f"{wx:.6f}", numeric=True))
            self._table.setItem(row, 1, ly.table_item(f"{wy:.6f}", numeric=True))
        self._table.blockSignals(False)
        # The table does not repaint for edits made with its signals blocked.
        self._table.viewport().update()

    def _on_geometry_edited(self, *_):
        self._geometry_edited = True
        if self._spread is not None:
            try:
                self._spread.set_length(risk.line_length(
                    [(float(x), float(y)) for x, y in self._rows()]))
            except ValueError:
                pass        # a cell being typed; values() reports it
        self.changed.emit()

    def _on_levels_changed(self):
        self._check_order()
        self.changed.emit()

    def _check_order(self):
        if self._is_risk:
            ly.set_status(self._status, *risk_levels_status(
                self._levels.levels(), self._spread is not None and self._spread.is_checked()))
            return
        ly.set_status(self._status,
                      levels_order_warning(self._levels.levels()) or "",
                      "warning")

    def _min_vertices(self) -> int:
        return 2 if self._kind in ("polyline", *POLYLINE_CONTOUR_KINDS) else 3

    def _sync_vertex_controls(self):
        """Say why removing is unavailable rather than letting it fail quietly."""
        minimum = self._min_vertices()
        can_remove = self._table.rowCount() > minimum
        self._rem_btn.setEnabled(can_remove)
        self._rem_btn.setToolTip(
            "Remove the last vertex" if can_remove else
            f"A {self._kind} needs at least {minimum} vertices.")

    def _rows(self) -> list:
        return [[self._table.item(r, c).text() for c in (0, 1)]
                for r in range(self._table.rowCount())]

    def _add_row(self):
        n = self._table.rowCount()
        last = self._rows()[-1]
        self._table.blockSignals(True)
        self._table.setRowCount(n + 1)
        self._table.setVerticalHeaderItem(n, QTableWidgetItem(f"P{n+1}"))
        for col in (0, 1):
            self._table.setItem(n, col, ly.table_item(last[col], numeric=True))
        self._table.blockSignals(False)
        self._sync_vertex_controls()
        self._on_geometry_edited()

    def _remove_row(self):
        if self._table.rowCount() > self._min_vertices():
            self._table.setRowCount(self._table.rowCount() - 1)
            self._sync_vertex_controls()
            self._on_geometry_edited()

    def _copy_csv(self):
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow([f"X ({self._unit})", f"Y ({self._unit})"])
        writer.writerows(self._rows())
        QApplication.clipboard().setText(buf.getvalue())
        ly.set_status(self._status,
                      f"{self._table.rowCount()} vertices copied as CSV.", "success")

    def _paste_csv(self):
        try:
            pts = parse_xy_csv(QApplication.clipboard().text())
        except ValueError as e:
            ly.set_status(self._status, f"Nothing pasted. {e}", "error")
            return
        minimum = self._min_vertices()
        if len(pts) < minimum:
            ly.set_status(
                self._status,
                f"Nothing pasted. A {self._kind} needs at least {minimum} vertices.",
                "error")
            return
        self._fill_vertices(pts, [])
        self._sync_vertex_controls()
        ly.set_status(self._status, f"{len(pts)} vertices pasted.", "success")
        self._on_geometry_edited()

    def show_error(self, message: str) -> None:
        ly.set_status(self._status, message, "error")

    def values(self) -> dict:
        """The DiagramObject fields as now set here, plus "world_points" if
        the vertices were edited. Raises ValueError, naming the cell, if a
        vertex coordinate is not a number."""
        out = {"name": self.name_edit.text()}
        if self._is_contour:
            out["levels"] = self._levels.levels()
            if self._spread is not None:
                out["spread"] = self._spread.is_checked()
            if self._is_risk:
                error = risk.levels_error(out["levels"], out.get("spread", False))
                if error:
                    raise ValueError(error)
        if self._color_btn is not None:
            out["color"] = self._color_btn.color_name()
        if self._line is not None:
            out["line_width"] = self._line.width()
            out["line_style"] = self._line.style()
        if self._border is not None:
            out["border"] = self._border.isChecked()
        if self._options is not None:
            out.update(self._options.values())
        if self._geometry_edited:
            if self._table is None:
                out["world_points"] = [(self._wx.value(), self._wy.value())]
            else:
                pts = []
                for row, (x, y) in enumerate(self._rows(), start=1):
                    try:
                        pts.append((float(x), float(y)))
                    except ValueError:
                        raise ValueError(f"Vertex {row} is not an X, Y pair of numbers: "
                                         f"{x}, {y}") from None
                    if not all(math.isfinite(v) for v in pts[-1]):
                        raise ValueError(f"Vertex {row} is not a finite X, Y pair.")
                out["world_points"] = pts
        return out


class _TextEdit(QPlainTextEdit):
    """A plain-text box that says when the user has finished with it."""

    editing_finished = Signal()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.editing_finished.emit()


def textbox_fields(v: dict) -> dict:
    """DiagramObject fields from a TextBoxForm's values."""
    return dict(
        name=v["name"], color=v["line_color"], line_width=v["line_width"],
        line_style=v["line_style"], text=v["text"], font_family=v["font_family"],
        font_size=v["font_size"], font_color=v["font_color"], fill_color=v["fill_color"],
        fill_opacity=v["fill_opacity"], border=v["border"], bold=v["bold"],
        italic=v["italic"], underline=v["underline"], h_align=v["h_align"],
        v_align=v["v_align"], line_ends=v["line_ends"],
    )


class TextBoxForm(QWidget):
    """A text box or callout's settings: content, font, colours, border line
    style and fill. Emits `changed` after each finished edit."""

    changed = Signal()

    _H_ALIGNS = [("Left", "left"), ("Center", "center"), ("Right", "right")]
    _V_ALIGNS = [("Top", "top"), ("Middle", "middle"), ("Bottom", "bottom")]

    def __init__(self, name="", text="", font_family="", font_size=0,
                 font_color="", line_color="", fill_color="",
                 line_width=0.0, line_style="solid", bold=False, italic=False,
                 underline=False, h_align="left", v_align="top", border=True,
                 fill_opacity=1.0, callout_end: Optional[str] = None, parent=None):
        super().__init__(parent)
        layout = ly.vbox(self, spacing=T.SPACING_GROUP)
        changed = lambda *_: self.changed.emit()

        top = ly.form()
        self.name_edit = QLineEdit(name)
        self.name_edit.setMinimumHeight(T.CONTROL_HEIGHT)
        self.name_edit.editingFinished.connect(changed)
        top.addRow(ly.field_label("Name"), self.name_edit)
        layout.addLayout(top)

        text_section = ly.vbox()
        text_section.addWidget(ly.field_label("Text"))
        self.text_edit = _TextEdit(text)
        self.text_edit.setMinimumHeight(96)
        self.text_edit.editing_finished.connect(changed)
        text_section.addWidget(self.text_edit)
        layout.addLayout(text_section)

        form = ly.form()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.font_combo = QFontComboBox()
        if font_family:
            self.font_combo.setCurrentFont(QFont(font_family))
        ly.choice_field(self.font_combo)
        self.font_combo.currentFontChanged.connect(changed)
        form.addRow(ly.field_label("Font"), self.font_combo)

        self.size_spin = QSpinBox()
        self.size_spin.setRange(4, 200)
        self.size_spin.setValue(font_size if font_size and font_size > 0 else 12)
        self.size_spin.setSuffix(" px")
        self.size_spin.setKeyboardTracking(False)
        self.size_spin.valueChanged.connect(changed)
        form.addRow(ly.field_label("Font size"), ly.value_field(self.size_spin))

        style_row = ly.hbox()
        self.bold_check = QCheckBox("Bold")
        self.bold_check.setChecked(bool(bold))
        self.italic_check = QCheckBox("Italic")
        self.italic_check.setChecked(bool(italic))
        self.underline_check = QCheckBox("Underline")
        self.underline_check.setChecked(bool(underline))
        for check in (self.bold_check, self.italic_check, self.underline_check):
            check.toggled.connect(changed)
            style_row.addWidget(check)
        style_row.addStretch()
        form.addRow(ly.field_label("Style"), style_row)

        align_row = ly.hbox()
        self.halign_combo = QComboBox()
        for lbl, val in self._H_ALIGNS:
            self.halign_combo.addItem(lbl, val)
        hi = self.halign_combo.findData(h_align)
        self.halign_combo.setCurrentIndex(hi if hi >= 0 else 0)
        ly.choice_field(self.halign_combo)
        self.valign_combo = QComboBox()
        for lbl, val in self._V_ALIGNS:
            self.valign_combo.addItem(lbl, val)
        vi = self.valign_combo.findData(v_align)
        self.valign_combo.setCurrentIndex(vi if vi >= 0 else 0)
        ly.choice_field(self.valign_combo)
        for combo in (self.halign_combo, self.valign_combo):
            combo.currentIndexChanged.connect(changed)
        align_row.addWidget(ly.field_label("Horizontal"))
        align_row.addWidget(self.halign_combo, 1)
        align_row.addSpacing(T.SPACING_GROUP)
        align_row.addWidget(ly.field_label("Vertical"))
        align_row.addWidget(self.valign_combo, 1)
        form.addRow(ly.field_label("Align"), align_row)

        self.font_color_btn = ColorButton(font_color or T.MARK_TEXTBOX)
        self.font_color_btn.color_changed.connect(changed)
        form.addRow(ly.field_label("Font colour"), _color_row(self.font_color_btn))

        self.line_color_btn = ColorButton(line_color or T.MARK_TEXTBOX)
        self.line_color_btn.color_changed.connect(changed)
        form.addRow(ly.field_label("Line colour"), _color_row(self.line_color_btn))

        self.border_check = QCheckBox("Draw a border round the box")
        self.border_check.setChecked(bool(border))
        self.border_check.toggled.connect(changed)
        form.addRow(ly.field_label("Border"), self.border_check)

        self._line = LineStyleControls(line_width, line_style)
        self._line.changed.connect(changed)
        form.addRow(ly.field_label("Border line"), self._line)

        self._end = None
        if callout_end is not None:
            self._end = _ends_combo(callout_end)
            self._end.currentIndexChanged.connect(changed)
            form.addRow(ly.field_label("Arrowhead"), self._end)

        fill_row = ly.hbox()
        self.fill_check = QCheckBox("Fill the box")
        self.fill_color_btn = ColorButton(fill_color or T.MARK_TEXTBOX_FILL)
        has_fill = bool(fill_color)
        self.fill_check.setChecked(has_fill)
        # The colour only applies when the box is filled, so it is disabled
        # rather than left live and silently ignored.
        self.fill_color_btn.setEnabled(has_fill)
        self.fill_check.toggled.connect(self.fill_color_btn.setEnabled)
        self.fill_opacity_spin = _percent_spin(fill_opacity)
        self.fill_opacity_spin.setToolTip("How opaque the fill is")
        self.fill_opacity_spin.setEnabled(has_fill)
        self.fill_check.toggled.connect(self.fill_opacity_spin.setEnabled)
        self.fill_check.toggled.connect(changed)
        self.fill_color_btn.color_changed.connect(changed)
        self.fill_opacity_spin.valueChanged.connect(changed)
        fill_row.addWidget(self.fill_check)
        fill_row.addWidget(self.fill_color_btn)
        fill_row.addWidget(self.fill_opacity_spin)
        fill_row.addStretch()
        form.addRow(ly.field_label("Fill"), fill_row)
        layout.addLayout(form)

    def values(self) -> dict:
        return {
            "name": self.name_edit.text().strip(),
            "text": self.text_edit.toPlainText(),
            "font_family": self.font_combo.currentFont().family(),
            "font_size": self.size_spin.value(),
            "font_color": self.font_color_btn.color_name(),
            "line_color": self.line_color_btn.color_name(),
            "fill_color": (self.fill_color_btn.color_name()
                           if self.fill_check.isChecked() else ""),
            "line_width": self._line.width(),
            "line_style": self._line.style(),
            "bold": self.bold_check.isChecked(),
            "italic": self.italic_check.isChecked(),
            "underline": self.underline_check.isChecked(),
            "h_align": self.halign_combo.currentData(),
            "v_align": self.valign_combo.currentData(),
            "border": self.border_check.isChecked(),
            "fill_opacity": (self.fill_opacity_spin.value() / 100.0
                             if self.fill_check.isChecked() else 1.0),
            "line_ends": [self._end.currentData()] if self._end is not None else [],
        }


class TextBoxDialog(QDialog):
    """Define a new text box or callout (see TextBoxForm)."""

    def __init__(self, name="", line_color="", font_color="",
                 callout_end: Optional[str] = None, parent=None):
        super().__init__(parent)
        noun = "callout" if callout_end is not None else "text box"
        self.setWindowTitle(noun.capitalize())
        self.setMinimumWidth(520)
        layout = ly.window_layout(self)
        self._form = TextBoxForm(name=name, line_color=line_color, font_color=font_color,
                                 callout_end=callout_end)
        layout.addWidget(self._form)
        layout.addWidget(_button_box(f"Add {noun}", self))
        self._form.text_edit.setFocus()

    def values(self) -> dict:
        return self._form.values()


class ExportDialog(QDialog):
    """Preview every object as a row, then write it out or copy it."""

    _FIELDNAMES = data_export.FIELDNAMES
    # Column headings for the preview. The exported field names themselves are
    # data and keep their own casing - sentence-casing them would change the
    # file the user gets.
    _HEADERS = [f.replace("_", " ").capitalize() for f in _FIELDNAMES]
    _NUMERIC = tuple(i for i, f in enumerate(_FIELDNAMES)
                     if f == "value" or f in data_export.MEASURE_FIELDS)

    def __init__(self, rows: List[dict], parent=None):
        """`rows` from core.data_export.rows."""
        super().__init__(parent)
        self.setWindowTitle("Export data")
        self.setMinimumSize(880, 520)
        self._rows = rows

        layout = ly.window_layout(self)

        self.preview = ly.results_table(
            self._HEADERS,
            empty_text="Nothing to export",
            stretch_last=False,
        )
        ly.fill_table(self.preview,
                      [[row[k] for k in self._FIELDNAMES] for row in self._rows],
                      numeric_columns=self._NUMERIC)
        layout.addWidget(self.preview, 1)

        self._status = ly.status_label()
        layout.addWidget(self._status)

        # One primary action per group: writing the file. Copying and closing
        # are alternatives to it, not rivals for the same emphasis.
        btn_csv = ly.button("Export CSV…", variant="primary",
                            on_click=self._export_csv)
        btn_json = ly.button("Export JSON…", on_click=self._export_json)
        btn_clip = ly.button("Copy to clipboard", on_click=self._copy_clipboard)
        btn_close = ly.button("Close", on_click=self.accept)

        row = ly.action_row(btn_csv, btn_json, btn_clip)
        row.addWidget(btn_close)
        layout.addLayout(row)

        has_rows = bool(self._rows)
        for btn in (btn_csv, btn_json, btn_clip):
            btn.setEnabled(has_rows)
            if not has_rows:
                btn.setToolTip("Nothing to export")

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export CSV", "",
                                              "CSV files (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=self._FIELDNAMES)
                writer.writeheader()
                writer.writerows(self._rows)
        except OSError as e:
            ly.set_status(self._status, f"Could not write {path}: {e}", "error")
            return
        ly.set_status(self._status,
                      f"{len(self._rows)} objects written to {path}", "success")

    def _export_json(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export JSON", "",
                                              "JSON files (*.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self._rows, f, indent=2)
        except OSError as e:
            ly.set_status(self._status, f"Could not write {path}: {e}", "error")
            return
        ly.set_status(self._status,
                      f"{len(self._rows)} objects written to {path}", "success")

    def _copy_clipboard(self):
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=self._FIELDNAMES)
        writer.writeheader()
        writer.writerows(self._rows)
        QApplication.clipboard().setText(buf.getvalue())
        ly.set_status(self._status,
                      f"{len(self._rows)} objects copied to the clipboard as CSV",
                      "success")
