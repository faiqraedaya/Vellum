"""The Properties panel: view and edit the selected object.

Each finished edit is applied to the object at once, as one undoable step,
so there is no Apply button to forget before selecting something else.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QCheckBox, QLabel, QScrollArea, QWidget

from ..core.models import DiagramObject
from . import icons
from . import layout as ly
from .dialogs import ObjectPropertiesForm, TextBoxForm, textbox_fields
from .panel import type_label
from .theme import Tokens as T


class PropertiesPanel(QWidget):
    """The selected object's properties. Call `sync()` whenever the objects
    or the selection change."""

    MIN_WIDTH = 288

    def __init__(self, viewer, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(self.MIN_WIDTH)
        self._viewer = viewer
        self._uid = ""                  # the object shown
        self._form: Optional[QWidget] = None
        self._error_shown = False
        # True while this panel's own edit is being applied, so the change it
        # causes does not rebuild the form being typed in.
        self._applying = False

        outer = ly.vbox(self, spacing=T.SPACING_ROW)
        outer.addWidget(ly.heading("Properties"))

        self._empty = ly.empty_state("")
        outer.addWidget(self._empty)

        self._kind_row = QWidget()
        row = ly.hbox(self._kind_row)
        self._kind_icon = QLabel()
        self._kind_text = QLabel()
        self._kind_text.setProperty("role", "value")
        row.addWidget(self._kind_icon)
        row.addWidget(self._kind_text, 1)
        outer.addWidget(self._kind_row)

        self._summary = ly.caption("")
        # One measurement per line; wrapping would misjudge the height.
        self._summary.setWordWrap(False)
        self._summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self._summary)

        self._hidden_check = QCheckBox("Hidden")
        self._hidden_check.toggled.connect(self._on_hidden_toggled)
        outer.addWidget(self._hidden_check)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer.addWidget(self._scroll, 1)
        outer.addStretch()
        self._show_nothing("")
        self.sync()

    # -- what is shown ---------------------------------------------------

    def sync(self) -> None:
        """Show the selected object's properties, or say why there are none."""
        sel = self._viewer._selection
        obj = None
        if len(sel) == 1 and self._viewer.current_tab_index >= 0:
            idx = next(iter(sel))
            obj = self._viewer.objects[idx]
        if self._applying and obj is not None and obj.uid == self._uid:
            self._update_summary(obj)
            return
        if obj is None:
            n = len(self._viewer._selection) if self._viewer.current_tab_index >= 0 else 0
            self._show_nothing(
                f"{n} objects selected" if n > 1 else "No object selected")
            return
        self._build(idx, obj)

    def _show_nothing(self, message: str):
        self._uid = ""
        self._set_form(None)
        self._empty.setText(message)
        self._empty.setVisible(True)
        for w in (self._kind_row, self._summary, self._hidden_check, self._scroll):
            w.setVisible(False)

    def _set_form(self, form: Optional[QWidget]):
        old = self._scroll.takeWidget()
        if old is not None:
            # Its signals must not reach this panel while it is going away.
            old.blockSignals(True)
            old.deleteLater()
        self._form = form
        if form is not None:
            self._scroll.setWidget(form)

    def _build(self, idx: int, obj: DiagramObject):
        self._uid = obj.uid
        self._error_shown = False
        if obj.kind in ("textbox", "callout"):
            form = TextBoxForm(
                name=obj.name, text=obj.text, font_family=obj.font_family,
                font_size=obj.font_size, font_color=obj.font_color,
                line_color=obj.color, fill_color=obj.fill_color,
                line_width=obj.line_width, line_style=obj.line_style,
                bold=obj.bold, italic=obj.italic, underline=obj.underline,
                h_align=obj.h_align, v_align=obj.v_align, border=obj.border,
                fill_opacity=obj.fill_opacity,
                callout_end=(list(obj.line_ends) or ["OpenArrow"])[0]
                if obj.kind == "callout" else None)
        else:
            form = ObjectPropertiesForm(obj, self._viewer.world_points(idx),
                                        self._viewer.scale_info.unit)
        form.changed.connect(self._apply)
        self._set_form(form)

        self._empty.setVisible(False)
        self._kind_icon.setPixmap(icons.kind_icon(obj.kind).pixmap(T.ICON_SIZE))
        self._kind_text.setText(type_label(obj))
        self._hidden_check.blockSignals(True)
        self._hidden_check.setChecked(obj.hidden)
        self._hidden_check.blockSignals(False)
        for w in (self._kind_row, self._hidden_check, self._scroll):
            w.setVisible(True)
        self._update_summary(obj)

    def _update_summary(self, obj: DiagramObject):
        """The object's measurements, read-only: they follow from its geometry."""
        if obj.kind == "point" and obj.points:
            wx, wy = self._viewer.img_to_world(QPointF(*obj.points[0]))
            lines = [f"X {wx:.6g}, Y {wy:.6g} {self._viewer.scale_info.unit}"]
        else:
            lines = [f"{label}: {value}" for label, value in obj.measurements()]
        self._summary.setText("\n".join(lines))
        self._summary.setVisible(bool(lines))

    # -- editing ---------------------------------------------------------

    def _index(self) -> int:
        for i, obj in enumerate(self._viewer.objects):
            if obj.uid == self._uid:
                return i
        return -1

    def _apply(self):
        idx = self._index()
        if idx < 0 or self._form is None:
            return
        try:
            if isinstance(self._form, TextBoxForm):
                fields = textbox_fields(self._form.values())
            else:
                fields = self._form.values()
        except ValueError as e:
            self._form.show_error(f"Not applied. {e}")
            self._error_shown = True
            return
        if self._viewer.objects[idx].locked and fields.pop("world_points", None) is not None:
            self._form.show_error("Locked. Unlock it to move or resize it.")
            self._error_shown = True
        elif self._error_shown:
            self._form.show_error("")
            self._error_shown = False
        self._applying = True
        try:
            self._viewer.update_object(idx, fields)
        finally:
            self._applying = False

    def _on_hidden_toggled(self, hidden: bool):
        idx = self._index()
        if idx >= 0:
            self._applying = True
            try:
                self._viewer.set_hidden([idx], hidden)
            finally:
                self._applying = False
