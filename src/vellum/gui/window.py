from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QPointF, QSettings, QSize, QTimer, Slot
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox,
    QProgressBar, QSizePolicy, QStackedWidget, QToolBar, QWidget,
)

from ..core import legend
from ..core.constants import Tool, TOOL_GROUPS, TOOL_HELP, TOOL_LABELS, TOOL_SHORTCUTS
from . import icons
from . import layout as ly
from .home import HomePage
from .theme import FONTS_DIR, Tokens as T

# The canvas, the panels, the dialogs and PyMuPDF are imported in the methods
# that use them rather than here. Loading them takes longer than everything
# else before the first paint, and the home page needs none of them, so the
# window appears first and they load just after (see _build_workspace).
if TYPE_CHECKING:
    from ..core.fonts import FontResolver
    from ..core.models import DiagramObject, Point, ScaleInfo


class MainWindow(QMainWindow):
    # Height covers the toolbar, a legible canvas, and the bar. The width is
    # the narrowest arrangement that does not clip: both sidebars at their
    # own minimum beside the canvas at its own (set in __init__).
    MIN_HEIGHT = 640

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Vellum")
        self.resize(1600, 900)

        # Only what the home page shows is built here: the page itself, the
        # menu titles and the status bar. Everything else is built by
        # _build_workspace once the window has first painted, so the window
        # is on screen without waiting for it. Input that arrives meanwhile
        # is queued behind that build, so nothing can reach a missing widget.
        self.home = HomePage()
        self.home.new_requested.connect(self.new_document)
        self.home.open_requested.connect(self.open_file)
        self.home.help_requested.connect(self.show_commands)
        self._stack = QStackedWidget()
        self._stack.addWidget(self.home)
        self._workspace = None

        central = QWidget()
        central.setObjectName("centralWidget")
        central_layout = ly.hbox(central, margin=0)
        central_layout.addWidget(self._stack)
        self.setCentralWidget(central)

        # Titles now, items in _build_menus: adding the bar later would push
        # the page down under the user's eyes.
        mb = self.menuBar()
        self._menus = [mb.addMenu(title)
                       for title in ("&File", "&Edit", "&View", "&Tools", "&Help")]
        self._build_status_bar()

        self._page_clipboard: bytes = b""
        self._commands_dialog = None
        self._untitled_count = 0
        self._last_open_dir = ""
        self._workspace_queued = False

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._workspace_queued:
            self._workspace_queued = True
            # Queued from inside the first paint, so it runs after that paint
            # has reached the screen.
            QTimer.singleShot(0, self._build_workspace)

    def _build_workspace(self):
        """Build the canvas, panels, menu items and toolbar, then offer the
        last file. Runs once, just after the window first paints."""
        from .document_panel import DocumentPanel
        from .legend_panel import LegendPanel
        from .pages_panel import PagesPanel
        from .panel import ObjectsPanel, Sidebar
        from .properties import PropertiesPanel
        from .search_panel import SearchPanel
        from .viewer import ImageViewer

        self.viewer = ImageViewer()
        self.objects_panel = ObjectsPanel()
        self.pages_panel = PagesPanel(self.viewer)
        self.document_panel = DocumentPanel(self.viewer)
        self.properties_panel = PropertiesPanel(self.viewer)
        self.search_panel = SearchPanel(self.viewer)
        self.legend_panel = LegendPanel(self.viewer)
        # The document and its pages on the left; the selected object, the
        # page's legends and text search on the right.
        self.left_sidebar = Sidebar([
            ("document", "Document properties", "document", self.document_panel),
            ("pages", "Pages", "pages", self.pages_panel),
            ("objects", "Objects", "objects", self.objects_panel),
        ], rail_side="left")
        self.left_sidebar.show_page("pages")
        self.sidebar = Sidebar([
            ("properties", "Properties", "properties", self.properties_panel),
            ("legend", "Legend", "legend", self.legend_panel),
            ("search", "Search  (Ctrl+F)", "search", self.search_panel),
        ])

        # The canvas runs flush to its pane; the sidebars carry the window
        # margins so their content is not welded to the splitter.
        splitter = ly.splitter(self.left_sidebar, self.viewer, self.sidebar,
                               sizes=[400, 1000, 400], stretch=[0, 1, 0])
        self.setMinimumSize(self.left_sidebar.minimumWidth() + self.viewer.minimumWidth()
                            + self.sidebar.minimumWidth() + 2 * splitter.handleWidth(),
                            self.MIN_HEIGHT)

        # The home page stands in for the workspace whenever no document is
        # open, so an empty window always offers a way to start.
        self._stack.addWidget(splitter)
        self._workspace = splitter

        self._build_menus()
        self._build_toolbar()
        self._connect_signals()

        self._set_tool(Tool.PAN)

        settings = QSettings("Vellum", "Vellum")
        self._recent_files: list[str] = settings.value("recentFiles", [])
        if isinstance(self._recent_files, str):
            self._recent_files = [self._recent_files]
        # Left behind by versions before 2.1, which saved JSON sessions.
        for key in ("recentSessions", "fileSessionMap"):
            settings.remove(key)

        self._update_recent_menu()
        self._refresh_ui_for_active_tab()
        # Asked once the window is on screen, so the question has a window
        # to belong to.
        QTimer.singleShot(0, self._offer_last_file)

    def _offer_last_file(self):
        """Offer to reopen the file opened or saved most recently."""
        if not self._recent_files or not os.path.exists(self._recent_files[0]):
            return
        path = self._recent_files[0]
        buttons = QMessageBox.StandardButton
        reply = QMessageBox.question(
            self, "Open last file",
            f"Open the file you were last working on?\n\n{path}",
            buttons.Yes | buttons.No, buttons.Yes)
        if reply == buttons.Yes:
            self._load_path(path)

    # ------------------------------------------------------------------
    # Menus
    # ------------------------------------------------------------------

    def _build_menus(self):
        from .dialogs import GridSpacingDialog

        file_menu, edit_menu, view_menu, tools_menu, help_menu = self._menus

        # File
        self._add_action(file_menu, "new", "&New page…",     "Ctrl+N",        self.new_document)
        self._add_action(file_menu, "open", "&Open…",         "Ctrl+O",        self.open_file)
        self._recent_menu = file_menu.addMenu(icons.action_icon("recent"), "Open &recent")
        file_menu.addSeparator()
        self._add_action(file_menu, "save", "&Save",          "Ctrl+S",        self.save)
        self._add_action(file_menu, "save-as", "Save &as…",      "Ctrl+Shift+S",  self.save_as)
        file_menu.addSeparator()
        self._add_action(file_menu, "export", "&Export data…",  "Ctrl+E",        self.show_export)
        self._add_action(file_menu, "export-image", "Export &view as image…", "Ctrl+Shift+E", self.export_view_image)
        self._add_action(file_menu, "snapshot", "Snapshot view to &clipboard", "Ctrl+Shift+C", self.snapshot_view_to_clipboard)
        file_menu.addSeparator()
        self._add_action(file_menu, "quit", "&Quit",          "Ctrl+Q",        self.close)

        # Edit
        self._add_action(edit_menu, "undo", "&Undo",          "Ctrl+Z",        self.viewer.undo)
        self._add_action(edit_menu, "redo", "&Redo",          "Ctrl+Y",        self.viewer.redo)
        edit_menu.addSeparator()
        self._add_action(edit_menu, "cut", "Cu&t",           "Ctrl+X",        self.viewer.cut_selection)
        self._add_action(edit_menu, "copy", "&Copy",          "Ctrl+C",        self.viewer.copy_selection)
        self._add_action(edit_menu, "paste", "&Paste",         "Ctrl+V",        self.viewer.paste)
        edit_menu.addSeparator()
        self._add_action(edit_menu, "select-all", "Select &all",    "Ctrl+A",        self.viewer.select_all)
        self._add_action(edit_menu, "delete", "&Delete selected", "Del",         self._on_delete_selected)
        edit_menu.addSeparator()
        self._add_action(edit_menu, "clear-all", "Clear &all",     None,            self._on_clear_all)
        edit_menu.addSeparator()
        self._add_action(edit_menu, "find", "&Find text…",    "Ctrl+F",        self.show_search)

        # View
        # The user's choice is remembered; the home page hides the toolbar
        # regardless, since none of its tools apply before a document is open.
        self._show_toolbar_act = QAction("Show &toolbar", self)
        self._show_toolbar_act.setCheckable(True)
        self._show_toolbar_act.setChecked(
            QSettings("Vellum", "Vellum").value("showToolbar", True, type=bool))
        self._show_toolbar_act.setShortcut(QKeySequence("Ctrl+T"))
        self._show_toolbar_act.toggled.connect(self._on_toolbar_toggled)
        view_menu.addAction(self._show_toolbar_act)
        view_menu.addSeparator()
        self._add_action(view_menu, "fit", "Fit to &window", "Ctrl+0",        self.viewer.fit_to_window)
        self._add_action(view_menu, "zoom-in", "Zoom &in",       "Ctrl+=",
                         lambda: self.viewer.set_zoom(self.viewer.zoom * 1.25))
        self._add_action(view_menu, "zoom-out", "Zoom &out",      "Ctrl+-",
                         lambda: self.viewer.set_zoom(self.viewer.zoom / 1.25))
        view_menu.addSeparator()
        self._show_objects_act = QAction("Show all &objects", self)
        self._show_objects_act.setCheckable(True)
        self._show_objects_act.setChecked(True)
        self._show_objects_act.setShortcut(QKeySequence("Ctrl+H"))
        self._show_objects_act.toggled.connect(self.viewer.set_objects_visible)
        view_menu.addAction(self._show_objects_act)

        self._show_labels_act = QAction("Show &labels", self)
        self._show_labels_act.setCheckable(True)
        self._show_labels_act.setChecked(True)
        self._show_labels_act.setShortcut(QKeySequence("Ctrl+L"))
        self._show_labels_act.toggled.connect(self.viewer.set_labels_visible)
        view_menu.addAction(self._show_labels_act)

        view_menu.addSeparator()
        self._show_legend_act = QAction("Show le&gend", self)
        self._show_legend_act.setCheckable(True)
        self._show_legend_act.setChecked(True)
        self._show_legend_act.toggled.connect(self.viewer.set_legend_visible)
        view_menu.addAction(self._show_legend_act)
        self._add_action(view_menu, "legend", "&Legend settings…", None,
                         lambda: self.show_legend(legend.STANDARD))
        self._add_action(view_menu, "edit-legend", "Risk contour st&yle…", None,
                         self.viewer.edit_risk_style)

        # Grid and snapping: remembered between runs, and shared by every
        # document, as the user sets them up once for the way they work.
        view_menu.addSeparator()
        self._snap_actions = [
            self._toggle_action("Show &grid", "Shift+F9", "grid", "showGrid",
                                self.viewer.set_grid_visible,
                                "Show grid"),
            self._toggle_action("Snap to g&rid", "Ctrl+Shift+F9", "snap-grid", "snapToGrid",
                                self.viewer.set_snap_to_grid,
                                "Snap to grid intersections"),
            self._toggle_action("Snap to &content", "Ctrl+Shift+F8", "snap-content",
                                "snapToContent", self.viewer.set_snap_to_content,
                                "Snap to the lines and corners of a PDF drawing"),
            self._toggle_action("Snap to &markup", "Ctrl+Shift+F7", "snap-markup",
                                "snapToMarkup", self.viewer.set_snap_to_markup,
                                "Snap to the vertices and edges of markups"),
        ]
        for act in self._snap_actions:
            view_menu.addAction(act)
        self._add_action(view_menu, "grid-spacing", "Grid &spacing…", None, self.edit_grid_spacing)
        settings = QSettings("Vellum", "Vellum")
        spacing_mm = settings.value("gridSpacingMm", self.viewer.grid_spacing_mm, type=float)
        if spacing_mm > 0:
            self.viewer.set_grid_spacing_mm(spacing_mm)
        spacing_world = settings.value("gridSpacingWorld", 0.0, type=float)
        if settings.value("gridUnit", "mm", type=str) == GridSpacingDialog.WORLD and spacing_world > 0:
            self.viewer.set_grid_spacing_world(spacing_world)

        # Tools
        for group, tools in TOOL_GROUPS:
            # The group takes the icon of its first tool.
            sub = tools_menu.addMenu(icons.tool_icon(tools[0]), group)
            for tool in tools:
                # The submenu already says what kind of tool it is.
                act = QAction(icons.tool_icon(tool),
                              TOOL_LABELS[tool].removeprefix("Add ").capitalize(), self)
                act.setShortcut(QKeySequence(TOOL_SHORTCUTS[tool]))
                act.triggered.connect(lambda checked, t=tool: self._set_tool(t))
                sub.addAction(act)

        # Help
        self._add_action(help_menu, "commands", "&Commands…", "F1", self.show_commands)
        help_menu.addSeparator()
        self._add_action(help_menu, "about", "&About", None, self.show_about)

    def _toggle_action(self, label: str, shortcut: str, glyph: str, key: str,
                       slot, tip: str) -> QAction:
        """A checkable action whose state is saved under `key` and applied
        through `slot`, now and on every toggle."""
        act = QAction(icons.action_icon(glyph), label, self)
        act.setCheckable(True)
        act.setShortcut(QKeySequence(shortcut))
        act.setToolTip(f"{tip}  ({shortcut})")
        # In a menu the icon would take the tick's place and hide the state,
        # so a toggle shows its tick there, like the other toggles.
        act.setIconVisibleInMenu(False)
        on = QSettings("Vellum", "Vellum").value(key, False, type=bool)
        act.setChecked(on)
        slot(on)
        name = label.replace("&", "")

        def toggled(checked: bool):
            slot(checked)
            QSettings("Vellum", "Vellum").setValue(key, checked)
            self.set_status(f"{name}: {'on' if checked else 'off'}")
        act.toggled.connect(toggled)
        return act

    def _add_action(self, menu, glyph: str, label: str, shortcut, slot):
        act = QAction(icons.action_icon(glyph), label, self)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(lambda checked=False, s=slot: s())
        menu.addAction(act)

    # ------------------------------------------------------------------
    # Toolbar
    # ------------------------------------------------------------------

    def _build_toolbar(self):
        tb = QToolBar("Tools", self)
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        self._toolbar = tb

        # File / document actions. Each tooltip names the action and its
        # shortcut, and every one has a labelled twin in the menus - the glyph
        # is never the only thing saying what a button does.
        new_act = tb.addAction(icons.action_icon("new"), "New")
        new_act.setToolTip("New blank page  (Ctrl+N)")
        new_act.triggered.connect(self.new_document)
        open_act = tb.addAction(icons.action_icon("open"), "Open")
        open_act.setToolTip("Open image or PDF  (Ctrl+O)")
        open_act.triggered.connect(self.open_file)
        save_act = tb.addAction(icons.action_icon("save"), "Save")
        save_act.setToolTip("Save  (Ctrl+S)")
        save_act.triggered.connect(self.save)
        export_act = tb.addAction(icons.action_icon("export"), "Export")
        export_act.setToolTip("Export data  (Ctrl+E)")
        export_act.triggered.connect(self.show_export)
        tb.addSeparator()

        # Tool actions — checkable and mutually exclusive
        self._tool_actions: dict[Tool, QAction] = {}
        self._tool_group = QActionGroup(self)
        self._tool_group.setExclusive(True)

        for gi, (_, group) in enumerate(TOOL_GROUPS):
            for tool in group:
                act = QAction(icons.tool_icon(tool), TOOL_LABELS[tool], self)
                act.setCheckable(True)
                act.setToolTip(f"{TOOL_LABELS[tool]}  ({TOOL_SHORTCUTS[tool]})")
                act.triggered.connect(lambda checked, t=tool: self._set_tool(t))
                self._tool_group.addAction(act)
                tb.addAction(act)
                self._tool_actions[tool] = act
            if gi < len(TOOL_GROUPS) - 1:
                tb.addSeparator()

        tb.addSeparator()
        for act in self._snap_actions:
            tb.addAction(act)

        # PDF navigation — hidden unless a multi-page PDF is active
        self._pdf_sep = tb.addSeparator()
        self._pdf_prev_act = tb.addAction(icons.action_icon("prev"), "Previous page")
        self._pdf_prev_act.setToolTip("Previous page of this PDF")
        self._pdf_prev_act.triggered.connect(self._go_prev_page)
        self._pdf_page_lbl = QLabel("1 / 1")
        self._pdf_page_lbl_act = tb.addWidget(self._pdf_page_lbl)
        self._pdf_next_act = tb.addAction(icons.action_icon("next"), "Next page")
        self._pdf_next_act.setToolTip("Next page of this PDF")
        self._pdf_next_act.triggered.connect(self._go_next_page)
        for a in (self._pdf_sep, self._pdf_prev_act,
                  self._pdf_page_lbl_act, self._pdf_next_act):
            a.setVisible(False)

    def _update_recent_menu(self):
        self._recent_menu.clear()
        for path in self._recent_files:
            act = QAction(icons.action_icon("recent-file"), path, self)
            act.triggered.connect(lambda checked, p=path: self._open_recent(p))
            self._recent_menu.addAction(act)
        self._recent_menu.setEnabled(bool(self._recent_files))

    def _open_recent(self, path: str):
        if not os.path.exists(path):
            QMessageBox.warning(self, "Open recent", f"File not found:\n{path}")
            self._recent_files = [p for p in self._recent_files if p != path]
            self._save_recents()
            self._update_recent_menu()
            return
        self._load_path(path)

    def _load_path(self, path: str):
        """Open `path` as a brand-new tab in the viewer."""
        try:
            self.viewer.open_in_new_tab(path)
        except ValueError as e:
            QMessageBox.warning(self, "Open file", str(e))
            return
        self._last_open_dir = os.path.dirname(path)
        self._remember_recent(path)
        self._refresh_ui_for_active_tab()
        if not path.lower().endswith(".pdf"):
            self.set_status(f"{os.path.basename(path)} opened as a new PDF")

    def _remember_recent(self, path: str):
        if path in self._recent_files:
            self._recent_files.remove(path)
        self._recent_files.insert(0, path)
        self._recent_files = self._recent_files[:10]
        self._save_recents()
        self._update_recent_menu()

    def _save_recents(self):
        QSettings("Vellum", "Vellum").setValue("recentFiles", self._recent_files)

    # ------------------------------------------------------------------
    # Tab events
    # ------------------------------------------------------------------

    @Slot(int)
    def _on_tab_changed(self, idx: int):
        # Search results point into the document they came from.
        self.search_panel.clear()
        self._refresh_ui_for_active_tab()

    @Slot(int)
    def _on_tab_close_requested(self, idx: int):
        if self._resolve_unsaved(idx):
            self.viewer.close_tab(idx)

    def _on_tab_menu(self, idx: int, global_pos):
        import subprocess
        path = self.viewer.tab_file_path(idx)
        on_disk = bool(path) and os.path.exists(path)

        def on_tab(slot):
            # Save and export act on the active tab, so the clicked one
            # becomes active first.
            return lambda: (self.viewer.set_current_tab(idx), slot())

        menu = QMenu(self)
        menu.addAction(icons.action_icon("close"), "Close", lambda: self._on_tab_close_requested(idx))
        menu.addAction(icons.action_icon("close-all"), "Close all", lambda: self._close_tabs(range(self.viewer.tab_count)))
        others = menu.addAction(icons.action_icon("close-others"), "Close others", lambda: self._close_tabs(
            i for i in range(self.viewer.tab_count) if i != idx))
        others.setEnabled(self.viewer.tab_count > 1)
        menu.addSeparator()
        menu.addAction(icons.action_icon("save"), "Save", on_tab(self.save))
        menu.addAction(icons.action_icon("save-as"), "Save as…", on_tab(self.save_as))
        menu.addAction(icons.action_icon("export"), "Export data…", on_tab(self.show_export))
        menu.addSeparator()
        menu.addAction(icons.action_icon("reveal"), "Show in Explorer", lambda: subprocess.Popen(
            f'explorer /select,"{os.path.normpath(path)}"')).setEnabled(on_disk)
        menu.addAction(icons.action_icon("copy"), "Copy path", lambda: QApplication.clipboard().setText(
            os.path.normpath(path))).setEnabled(bool(path))
        menu.exec(global_pos)

    def _close_tabs(self, indices):
        """Close tabs `indices`, offering to save each; stop if one is kept."""
        for idx in sorted(indices, reverse=True):
            if not self._resolve_unsaved(idx):
                return
            self.viewer.close_tab(idx)

    def _resolve_unsaved(self, idx: int) -> bool:
        """Offer to save tab `idx` if it has unsaved changes. True if it may
        close: saved, nothing to save, or the user chose to discard."""
        if not self.viewer.tab_is_modified(idx):
            return True
        # Show the document being asked about, and make it the one saved.
        self.viewer.set_current_tab(idx)
        buttons = QMessageBox.StandardButton
        reply = QMessageBox.question(
            self, "Unsaved changes",
            f"Save the changes to “{self.viewer.current_tab_label()}” before closing?",
            buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save,
        )
        if reply == buttons.Save:
            return self.save()
        return reply == buttons.Discard

    def closeEvent(self, event):
        # Closed before the first paint built the workspace: nothing is open.
        if self._workspace is None:
            event.accept()
            return
        for idx in range(self.viewer.tab_count):
            if not self._resolve_unsaved(idx):
                event.ignore()
                return
        event.accept()

    def createPopupMenu(self):
        """No right-click menu on the menu bar or toolbar area.

        Qt's default lists the toolbar's own visibility toggle, which would
        show it on the home page and bypass View > Show toolbar.
        """
        return None

    def _sync_toolbar(self):
        """Show the toolbar only over a document, and only if the user wants it."""
        has_document = self.viewer.current_tab_index >= 0
        self._toolbar.setVisible(has_document and self._show_toolbar_act.isChecked())
        # On the home page there is no toolbar to show, so the toggle would
        # appear to do nothing.
        self._show_toolbar_act.setEnabled(has_document)

    def _on_toolbar_toggled(self, checked: bool):
        QSettings("Vellum", "Vellum").setValue("showToolbar", checked)
        self._sync_toolbar()

    def _refresh_ui_for_active_tab(self):
        """Sync all dependent panels (objects list, scale, origin, zoom, title, PDF nav)
        to reflect the current tab — call after a tab switch or an undo."""
        self._rebuild_objects_list()

        has_document = self.viewer.current_tab_index >= 0
        self._stack.setCurrentWidget(self._workspace if has_document else self.home)
        self._sync_toolbar()
        self.pages_panel.sync()

        if not has_document:
            self._status_scale.setText("Scale: 1 px = 1 px")
            self._status_origin.setText("Origin: (0, 0)")
            self._status_zoom.setText("100%")
            self.set_status("")
            self._update_pdf_nav()
            return

        si = self.viewer.scale_info
        self._status_scale.setText(f"Scale: 1 px = {si.scale_factor:.6g} {si.unit}")

        ox, oy = self.viewer._origin_world
        self._status_origin.setText(f"Origin: ({ox:.4g}, {oy:.4g})")

        pct = f"{self.viewer.zoom * 100:.0f}%"
        self._status_zoom.setText(pct)

        self._show_legend_act.blockSignals(True)
        self._show_legend_act.setChecked(self.viewer.legend_visible)
        self._show_legend_act.blockSignals(False)

        self._update_pdf_nav()

    # ------------------------------------------------------------------
    # Status bar
    # ------------------------------------------------------------------

    def _build_status_bar(self):
        sb = self.statusBar()

        self._status_msg = QLabel("")
        self._status_msg.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Preferred)
        sb.addWidget(self._status_msg, 1)

        # Exists only while something is running, and appears at its final
        # position rather than animating into place.
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setTextVisible(False)
        self._progress.setVisible(False)
        sb.addWidget(self._progress)

        # The live readout is a measurement, so it takes primary ink; the
        # rest of the bar is reference state and stays tertiary.
        self._status_live   = QLabel("")
        self._status_live.setProperty("role", "value")
        self._status_scale  = QLabel("Scale: 1 px = 1 px")
        self._status_origin = QLabel("Origin: (0, 0)")
        self._status_coords = QLabel("x: —  y: —")
        self._status_zoom   = QLabel("100%")

        # Rules go between unrelated segments only - never between a value
        # and the unit that gives it meaning.
        segments = [self._status_live, self._status_scale, self._status_origin,
                    self._status_coords, self._status_zoom]
        for i, widget in enumerate(segments):
            if i:
                sb.addPermanentWidget(ly.vseparator())
            sb.addPermanentWidget(widget)

    # ------------------------------------------------------------------
    # Status protocol - any child widget reaches this through window()
    # ------------------------------------------------------------------

    def set_status(self, message: str) -> None:
        """Say what just happened, in the user's terms."""
        self._status_msg.setText(message)

    def set_busy(self, busy: bool, message: str = "") -> None:
        """Show or clear the running indicator, and say what is running."""
        self._progress.setVisible(busy)
        if message:
            self._status_msg.setText(message)

    def _set_inputs_enabled(self, enabled: bool) -> None:
        """Enable or disable everything that could re-enter a running job."""
        self._toolbar.setEnabled(enabled)
        self.menuBar().setEnabled(enabled)
        self.sidebar.setEnabled(enabled)
        self.left_sidebar.setEnabled(enabled)
        self.viewer.setEnabled(enabled)

    # ------------------------------------------------------------------
    # Signal connections
    # ------------------------------------------------------------------

    def _connect_signals(self):
        self.viewer.scale_set.connect(self._on_scale_set)
        self.viewer.origin_set.connect(self._on_origin_set)
        self.viewer.mouse_world_pos.connect(self._on_mouse_pos)
        self.viewer.zoom_changed.connect(self._on_zoom_changed)
        self.viewer.live_measure.connect(self._status_live.setText)
        self.viewer.state_restored.connect(self._refresh_ui_for_active_tab)
        self.viewer.tool_change_requested.connect(self._set_tool)
        self.viewer.objects_changed.connect(self._rebuild_objects_list)
        self.viewer.selection_changed.connect(self._on_viewer_selection_changed)
        self.viewer.delete_requested.connect(self._on_delete_selected)

        self.viewer.properties_requested.connect(self.show_properties)
        self.viewer.legend_requested.connect(self.show_legend)

        panel = self.objects_panel
        panel.selection_changed.connect(self._on_panel_selection_changed)
        panel.activated.connect(self._on_object_activated)
        panel.context_menu_requested.connect(self._on_list_context_menu)
        panel.visibility_toggled.connect(
            lambda i: self.viewer.set_hidden([i], not self.viewer.objects[i].hidden))
        panel.del_obj_btn.clicked.connect(self._on_delete_selected)
        panel.clear_all_btn.clicked.connect(self._on_clear_all)
        panel.export_btn.clicked.connect(self.show_export)
        panel.move_up_btn.clicked.connect(self.viewer.move_selected_up)
        panel.move_down_btn.clicked.connect(self.viewer.move_selected_down)

        self.viewer.tab_changed.connect(self._on_tab_changed)
        self.viewer.tab_close_requested.connect(self._on_tab_close_requested)
        self.viewer.tab_menu_requested.connect(self._on_tab_menu)

        self.viewer.pages_changed.connect(self.pages_panel.rebuild)
        self.pages_panel.page_activated.connect(self._go_to_page)
        self.pages_panel.pages_dropped.connect(self._on_pages_dropped)
        self.pages_panel.context_menu_requested.connect(self._on_pages_context_menu)

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    @Slot(Tool)
    def _set_tool(self, tool: Tool):
        self.viewer.set_tool(tool)
        act = self._tool_actions.get(tool)
        if act is not None and not act.isChecked():
            act.setChecked(True)
        self.set_status(TOOL_HELP[tool])

    @Slot(object)    # ScaleInfo: same PyObject signature, no import needed
    def _on_scale_set(self, si: ScaleInfo):
        text = f"1 px = {si.scale_factor:.6g} {si.unit}"
        self._status_scale.setText(f"Scale: {text}")
        self.set_status(f"Scale set: {text}")
        self._rebuild_objects_list()

    @Slot(object)    # Point
    def _on_origin_set(self, pt: Point):
        ox, oy = self.viewer._origin_world
        self._status_origin.setText(f"Origin: ({ox:.4g}, {oy:.4g})")
        self.set_status(
            f"Origin set at image ({pt.x:.1f}, {pt.y:.1f}) "
            f"= world ({ox:.4g}, {oy:.4g})"
        )
        self._rebuild_objects_list()

    @Slot(float, float)
    def _on_mouse_pos(self, wx: float, wy: float):
        self._status_coords.setText(f"x: {wx:.4f}  y: {wy:.4f}")

    @Slot(float)
    def _on_zoom_changed(self, zoom: float):
        self._status_zoom.setText(f"{zoom * 100:.0f}%")

    # ------------------------------------------------------------------
    # Objects list (unified)
    # ------------------------------------------------------------------

    def _rebuild_objects_list(self):
        panel = self.objects_panel
        panel.set_objects(self.viewer.objects, self._object_value)
        panel.select_indices(sorted(self.viewer._selection))
        self._refresh_action_state()
        self.properties_panel.sync()
        self.legend_panel.sync()
        self._refresh_title()

    def _refresh_title(self):
        """Name the document in the window title and its tab, marked with *
        while it has changes not yet saved into its PDF."""
        self.document_panel.refresh()
        idx = self.viewer.current_tab_index
        if idx < 0:
            self.setWindowTitle("Vellum")
            return
        self.viewer.refresh_tab_label(idx)
        star = " *" if self.viewer.tab_is_modified(idx) else ""
        self.setWindowTitle(f"Vellum — {self.viewer.current_tab_label()}{star}")

    def _refresh_action_state(self):
        """Keep the objects column and the tool palette honest about what applies."""
        has_objects = bool(self.viewer.objects)
        self.objects_panel.set_action_state(has_objects,
                                            bool(self.viewer._selection))
        # Every measurement tool needs a document to draw on. Without one they
        # would stay clickable and do nothing.
        has_document = self.viewer.current_tab_index >= 0
        for action in self._tool_actions.values():
            action.setEnabled(has_document)

    def _object_value(self, obj: DiagramObject) -> str:
        """The objects table's Value: a point's world coordinates, else the
        object's own value label."""
        if obj.kind == "point" and obj.points:
            wx, wy = self.viewer.img_to_world(QPointF(*obj.points[0]))
            return f"({wx:.4f}, {wy:.4f})"
        return obj.value_label()

    # ------------------------------------------------------------------
    # Objects table context menu
    # ------------------------------------------------------------------

    def _on_list_context_menu(self, global_pos):
        idx = self.objects_panel.index_at(global_pos)
        if idx >= 0 and idx not in self.viewer._selection:
            self.viewer.set_selection([idx])
            self.objects_panel.select_indices([idx])
            self._on_selection_updated()

        menu = QMenu(self)
        sel = sorted(self.viewer._selection)
        if len(sel) == 1:
            menu.addAction(icons.action_icon("properties"), "Properties", self.show_properties)
            menu.addAction(icons.action_icon("copy-coordinates"), "Copy coordinates", lambda: self.viewer._copy_coordinates(sel[0]))
            menu.addSeparator()
        if sel:
            self.viewer.add_format_actions(menu, sel)
            menu.addSeparator()
            self.viewer.add_lock_actions(menu, sel)
            self.viewer.add_legend_actions(menu, sel)
            objects = self.viewer.objects
            if any(not objects[i].hidden for i in sel):
                menu.addAction(icons.action_icon("hide"), "Hide", lambda: self.viewer.set_hidden(sel, True))
            if any(objects[i].hidden for i in sel):
                menu.addAction(icons.action_icon("show"), "Show", lambda: self.viewer.set_hidden(sel, False))
            menu.addSeparator()

        copy_a = menu.addAction(icons.action_icon("copy"), "Copy", self.viewer.copy_selection)
        paste_a = menu.addAction(icons.action_icon("paste"), "Paste", lambda: self.viewer.paste())
        dup_a = menu.addAction(icons.action_icon("duplicate"), "Duplicate", lambda: self.viewer.duplicate_selection())
        copy_a.setEnabled(bool(sel))
        paste_a.setEnabled(bool(self.viewer._clipboard))
        dup_a.setEnabled(bool(sel))

        if sel:
            menu.addSeparator()
            menu.addAction(icons.action_icon("delete"), "Delete", self._on_delete_selected)

        menu.exec(global_pos)

    # ------------------------------------------------------------------
    # Selection sync between the canvas and the objects table
    # ------------------------------------------------------------------

    def _on_selection_updated(self):
        self._refresh_action_state()
        self.properties_panel.sync()

    @Slot(list)
    def _on_viewer_selection_changed(self, indices: list):
        self.objects_panel.select_indices(indices)
        self._on_selection_updated()

    def _on_panel_selection_changed(self):
        self.viewer.set_selection(self.objects_panel.selected_indices())
        self._on_selection_updated()

    def _on_object_activated(self, idx: int):
        if self.viewer._selection != {idx}:
            self.viewer.set_selection([idx])
            self.objects_panel.select_indices([idx])
            self._on_selection_updated()
        self.show_properties()

    def show_properties(self):
        self.sidebar.show_page("properties")

    def show_legend(self, key: str):
        """Show the Legend panel at legend `key`'s settings (core.legend)."""
        if self.viewer.current_tab_index < 0:
            return
        self.sidebar.show_page("legend")
        self.legend_panel.focus(key)

    def show_search(self):
        if self.viewer.current_tab_index < 0:
            return
        self.sidebar.show_page("search")
        self.search_panel.focus_query()

    # ------------------------------------------------------------------
    # Delete / Clear
    # ------------------------------------------------------------------

    def _on_delete_selected(self):
        n = len(self.viewer._selection)
        if n == 0:
            return
        reply = QMessageBox.question(
            self, "Delete objects",
            f"Delete {n} selected object{'s' if n > 1 else ''}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.viewer.delete_selected()

    def _on_clear_all(self):
        n = len(self.viewer.objects)
        if n == 0:
            return
        reply = QMessageBox.question(
            self, "Clear all",
            f"Delete all {n} object{'s' if n > 1 else ''}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.viewer.clear_all_objects()

    # ------------------------------------------------------------------
    # Page navigation
    # ------------------------------------------------------------------

    def _go_to_page(self, index: int):
        self.viewer.go_to_page(index)
        self._update_pdf_nav()

    def _go_prev_page(self):
        self.viewer.go_to_page(self.viewer.current_page - 1)
        self._update_pdf_nav()

    def _go_next_page(self):
        self.viewer.go_to_page(self.viewer.current_page + 1)
        self._update_pdf_nav()

    # ------------------------------------------------------------------
    # Page commands (the Pages panel's context menu)
    # ------------------------------------------------------------------

    def _on_pages_context_menu(self, global_pos):
        if self.viewer.current_document() is None:
            return
        rows = self.pages_panel.selected_pages()
        count = self.viewer.pdf_page_count
        what = "page" if len(rows) == 1 else f"{len(rows)} pages"
        # A PDF must keep at least one page.
        removable = bool(rows) and len(rows) < count

        menu = QMenu(self)
        menu.addAction(icons.action_icon("cut"), f"Cut {what}", lambda: self._cut_pages(rows)).setEnabled(removable)
        menu.addAction(icons.action_icon("copy"), f"Copy {what}", lambda: self._copy_pages(rows)).setEnabled(bool(rows))
        paste = menu.addAction(icons.action_icon("paste"), "Paste after", lambda: self._paste_pages(rows))
        paste.setEnabled(bool(self._page_clipboard))
        menu.addAction(icons.action_icon("delete"), f"Delete {what}…", lambda: self._delete_pages(rows)).setEnabled(removable)
        menu.addSeparator()
        insert = menu.addMenu(icons.action_icon("insert-page"), "Insert after")
        insert.addAction(icons.action_icon("blank-page"), "Blank page", lambda: self._insert_blank_page(rows))
        insert.addAction(icons.action_icon("from-file"), "Pages from file…", lambda: self._insert_pages_from_file(rows))
        menu.addSeparator()
        menu.addAction(icons.action_icon("extract"), f"Extract {what} to new tab",
                       lambda: self._extract_pages(rows)).setEnabled(bool(rows))
        menu.addAction(icons.action_icon("export"), f"Export {what}…", lambda: self._export_pages(rows)).setEnabled(bool(rows))
        menu.addSeparator()
        menu.addAction(icons.action_icon("rename"), "Rename page label…",
                       lambda: self._rename_page_label(rows[0])).setEnabled(len(rows) == 1)
        menu.addAction(icons.action_icon("reset"), "Reset page numbering", self._reset_page_numbering)
        menu.exec(global_pos)

    def _on_pages_dropped(self, rows: list, gap: int):
        from ..core import pages
        order = pages.moved_order(self.viewer.pdf_page_count, rows, gap)
        if order == list(range(len(order))):
            return
        self.viewer.rearrange_pages(order)
        n = len(rows)
        self.set_status(f"Moved {n} page{'s' if n != 1 else ''}")

    def _pages_pdf(self, rows: list) -> tuple[bytes, list]:
        """Pages `rows` of the active document, with their markups written
        in as annotations, as a PDF of their own. Also returns any warnings
        from writing the markups."""
        import fitz  # PyMuPDF
        from ..core import page_labels
        from ..core.pdf_export import export_pdf_bytes
        v = self.viewer
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            sub = fitz.open("pdf", v.current_tab_pdf_bytes())
            carried = page_labels.read(sub)
            sub.select(rows)
            page_labels.write(sub, [carried[i] for i in rows])
            new_index = {old: new for new, old in enumerate(rows)}
            markups = [replace(m, index=new_index[m.index])
                       for m in v.export_pages() if m.index in new_index]
            data, report = export_pdf_bytes(sub.tobytes(), markups, v.current_tab_dpi(),
                                            v.export_style(), self._font_resolver())
            sub.close()
        finally:
            QApplication.restoreOverrideCursor()
        return data, report.warnings

    def _copy_pages(self, rows: list) -> bool:
        try:
            self._page_clipboard, warnings = self._pages_pdf(rows)
        except Exception as e:
            QMessageBox.critical(self, "Copy pages", f"Could not copy the pages.\n\n{e}")
            return False
        if warnings:
            QMessageBox.warning(self, "Copy pages", "\n".join(warnings))
        n = len(rows)
        self.set_status(f"Copied {n} page{'s' if n != 1 else ''}")
        return True

    def _cut_pages(self, rows: list):
        if self._copy_pages(rows):
            self.viewer.rearrange_pages(
                [i for i in range(self.viewer.pdf_page_count) if i not in set(rows)])
            n = len(rows)
            self.set_status(f"Cut {n} page{'s' if n != 1 else ''}")

    def _paste_pages(self, rows: list):
        import fitz  # PyMuPDF
        if not self._page_clipboard:
            return
        self._insert_document(fitz.open("pdf", self._page_clipboard), rows, "Pasted")

    def _insert_document(self, src, rows: list, verb: str):
        """Insert the pages of `src` after the last of pages `rows`, or at
        the end if none is selected."""
        at = rows[-1] + 1 if rows else self.viewer.pdf_page_count
        n = len(src)
        try:
            self.viewer.insert_pages(src, at)
        except ValueError as e:      # data from a newer Vellum
            src.close()
            QMessageBox.warning(self, verb, str(e))
            return
        src.close()
        where = f"after page {at}" if at else "at the start"
        self.set_status(f"{verb} {n} page{'s' if n != 1 else ''} {where}")

    def _delete_pages(self, rows: list):
        n = len(rows)
        buttons = QMessageBox.StandardButton
        reply = QMessageBox.question(
            self, "Delete pages",
            f"Delete {n} page{'s' if n != 1 else ''}? This cannot be undone.",
            buttons.Yes | buttons.Cancel, buttons.Cancel)
        if reply != buttons.Yes:
            return
        self.viewer.rearrange_pages(
            [i for i in range(self.viewer.pdf_page_count) if i not in set(rows)])
        self.set_status(f"Deleted {n} page{'s' if n != 1 else ''}")

    def _insert_blank_page(self, rows: list):
        """A blank page the size of the page it follows."""
        import fitz  # PyMuPDF
        doc = self.viewer.current_document()
        ref = doc[rows[-1] if rows else len(doc) - 1].rect
        src = fitz.open()
        src.new_page(width=ref.width, height=ref.height)
        self._insert_document(src, rows, "Inserted")

    def _insert_pages_from_file(self, rows: list):
        import fitz  # PyMuPDF
        from ..core import pages
        path, _ = QFileDialog.getOpenFileName(
            self, "Insert pages from", self._last_open_dir,
            "Images & PDF (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.pdf);;All Files (*)",
        )
        if not path:
            return
        p = Path(path)
        is_pdf = p.suffix.lower() == ".pdf"
        try:
            src = (fitz.open("pdf", p.read_bytes()) if is_pdf
                   else pages.image_pdf(path, self.viewer.current_tab_dpi()))
        except (OSError, RuntimeError, ValueError, fitz.mupdf.FzErrorBase) as e:
            what = "a PDF" if is_pdf else "an image"
            QMessageBox.warning(self, "Insert pages",
                                f"{p.name} could not be read as {what}.\n\n{e}")
            return
        self._last_open_dir = str(p.parent)
        self._insert_document(src, rows, "Inserted")

    def _pages_name(self, rows: list) -> str:
        """The active document's name with the pages `rows` cover."""
        base = os.path.splitext(self.viewer.current_tab_label())[0]
        first, last = rows[0] + 1, rows[-1] + 1
        if len(rows) == 1:
            return f"{base} page {first}"
        if rows == list(range(rows[0], rows[-1] + 1)):
            return f"{base} pages {first}-{last}"
        return f"{base} pages {first}-{last} (part)"

    def _extract_pages(self, rows: list):
        import fitz  # PyMuPDF
        try:
            data, warnings = self._pages_pdf(rows)
        except Exception as e:
            QMessageBox.critical(self, "Extract pages", f"Could not extract the pages.\n\n{e}")
            return
        name = self._pages_name(rows)
        if self.viewer.open_document(fitz.open("pdf", data), self.viewer.current_tab_dpi(),
                                     title=name) < 0:
            QMessageBox.warning(self, "Extract pages", "Could not show the extracted pages.")
            return
        self._refresh_ui_for_active_tab()
        if warnings:
            QMessageBox.warning(self, "Extract pages", "\n".join(warnings))
        self.set_status(f"Extracted to a new tab: {name}")

    def _export_pages(self, rows: list):
        folder = (os.path.dirname(self.viewer.current_tab_file_path())
                  or self._last_open_dir)
        start = os.path.join(folder, f"{self._pages_name(rows)}.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Export pages as PDF", start,
                                              "PDF Files (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        try:
            data, warnings = self._pages_pdf(rows)
            Path(path).write_bytes(data)
        except Exception as e:
            QMessageBox.critical(self, "Export pages", f"Could not export to:\n{path}\n\n{e}")
            return
        if warnings:
            QMessageBox.warning(self, "Export pages", "\n".join(warnings))
        n = len(rows)
        self.set_status(f"Exported {n} page{'s' if n != 1 else ''} to {path}")

    def _rename_page_label(self, row: int):
        current = self.viewer.page_labels()[row]
        text, ok = QInputDialog.getText(
            self, "Rename page label", f"Label for page {row + 1}:",
            text=current)
        if not ok:
            return
        self.viewer.set_page_label(row, text.strip() or None)
        self.set_status(f"Page {row + 1} labelled “{self.viewer.page_labels()[row]}”")

    def _reset_page_numbering(self):
        labels = self.viewer.page_labels()
        if labels == [str(i + 1) for i in range(len(labels))]:
            return
        buttons = QMessageBox.StandardButton
        reply = QMessageBox.question(
            self, "Reset page numbering",
            "Number the pages 1, 2, 3… by position? This cannot be undone.",
            buttons.Yes | buttons.Cancel, buttons.Cancel)
        if reply != buttons.Yes:
            return
        self.viewer.reset_page_labels()
        self.set_status("Pages numbered 1 to "
                        f"{self.viewer.pdf_page_count} by position")

    # ------------------------------------------------------------------
    # File operations
    # ------------------------------------------------------------------

    def new_document(self):
        """Ask for a page size, then open a blank page of it in a new tab."""
        from ..core import pages
        from .new_page import NewPageDialog
        name = f"Untitled {self._untitled_count + 1}"
        dlg = NewPageDialog(name, self)
        if dlg.exec() != NewPageDialog.DialogCode.Accepted:
            return
        w_px, h_px = dlg.pixel_size()
        doc = pages.blank_pdf(w_px, h_px, dlg.dpi())
        if self.viewer.open_document(doc, dlg.dpi(), title=dlg.page_name()) < 0:
            QMessageBox.warning(self, "New page", "Could not create the blank page.")
            return
        self._untitled_count += 1
        self._refresh_ui_for_active_tab()
        self.set_status(f"New page: {w_px:,} × {h_px:,} px at {dlg.dpi()} px/in")

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open image or PDF", self._last_open_dir,
            "Images & PDF (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.pdf);;All Files (*)",
        )
        if path:
            self._load_path(path)

    def _update_pdf_nav(self):
        count = self.viewer.pdf_page_count
        multi = count > 1
        for a in (self._pdf_sep, self._pdf_prev_act,
                  self._pdf_page_lbl_act, self._pdf_next_act):
            a.setVisible(multi)
        if multi:
            self._pdf_page_lbl.setText(f"{self.viewer.current_page + 1} / {count}")

    # ------------------------------------------------------------------
    # Saving: the markups go into the PDF itself
    # ------------------------------------------------------------------

    def save(self) -> bool:
        """Save the markups into the document's PDF. A document with no PDF
        of its own yet (a blank page, an opened image) asks where to put
        one. True if it was saved."""
        if self.viewer.current_tab_index < 0:
            return False
        path = self.viewer.current_tab_file_path()
        if not path:
            return self.save_as()
        return self._write_pdf(path)

    def save_as(self) -> bool:
        """Save the document and its markups as a new PDF, which the tab then
        saves to. True if it was saved."""
        if self.viewer.current_tab_index < 0:
            return False
        start = (self.viewer.current_tab_file_path()
                 or self.viewer.current_tab_suggested_path()
                 or os.path.join(self._last_open_dir, f"{self.viewer.current_tab_label()}.pdf"))
        path, _ = QFileDialog.getSaveFileName(self, "Save as PDF", start, "PDF Files (*.pdf)")
        if not path:
            return False
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        return self._write_pdf(path)

    def _write_pdf(self, path: str) -> bool:
        """Write the active document with its markups as native PDF
        annotations to `path`, which Bluebeam, Acrobat and other editors can
        edit. True on success."""
        from ..core.pdf_export import export_pdf
        # Writing runs on the UI thread, so everything that could start a
        # second save or change the objects mid-write is disabled meanwhile.
        self._set_inputs_enabled(False)
        self.set_busy(True, "Saving…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        report = error = None
        try:
            report = export_pdf(self.viewer.current_tab_pdf_bytes(), path,
                                self.viewer.export_pages(), self.viewer.current_tab_dpi(),
                                self.viewer.export_style(), self._font_resolver())
        except Exception as e:
            error = e
        finally:
            QApplication.restoreOverrideCursor()
            self._set_inputs_enabled(True)
        if error is not None:
            self.set_busy(False, "Save failed")
            QMessageBox.critical(self, "Save", f"Could not save to:\n{path}\n\n{error}")
            return False
        self.viewer.mark_current_tab_saved(path)
        self._last_open_dir = os.path.dirname(path)
        self._remember_recent(path)
        self._refresh_title()
        n = report.annotations
        self.set_busy(False, f"Saved {n} markup{'s' if n != 1 else ''} to {path}")
        if report.warnings:
            QMessageBox.warning(self, "Save", "\n".join(report.warnings))
        return True

    # ------------------------------------------------------------------
    # Export / About
    # ------------------------------------------------------------------

    def show_export(self):
        from ..core import data_export
        from .dialogs import ExportDialog
        v = self.viewer
        labels = v.page_labels()
        page = v.current_page
        path = v.current_tab_file_path()
        rows = data_export.rows(
            v.objects,
            document=os.path.basename(path) if path else v.current_tab_label(),
            page=labels[page] if page < len(labels) else str(page + 1),
            scale=v.scale_info,
            origin_image=(v.origin.x, v.origin.y),
            origin_world=v._origin_world,
            rotation_deg=v.rotation_deg,
            check=v.check_point_error(),
            to_world=lambda x, y: v.img_to_world(QPointF(x, y)))
        ExportDialog(rows, self).exec()

    def export_view_image(self):
        if self.viewer.current_tab_index < 0:
            QMessageBox.information(self, "Export view", "Open an image or PDF first.")
            return
        tab_path = self.viewer.current_tab_file_path()
        base = os.path.splitext(os.path.basename(tab_path))[0] if tab_path else "view"
        start = os.path.join(self._last_open_dir, f"{base}.png") if self._last_open_dir else f"{base}.png"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export view as image", start,
            "PNG Image (*.png);;JPEG Image (*.jpg *.jpeg);;All Files (*)",
        )
        if not path:
            return
        pixmap = self.viewer.grab_canvas()
        if pixmap.isNull() or not pixmap.save(path):
            QMessageBox.critical(self, "Export view", f"Could not save image to:\n{path}")
            return
        self.set_status(f"View exported to {path}")

    def _font_resolver(self) -> FontResolver:
        """Installed fonts plus the bundled Inter, under the family name the
        canvas draws labels with. Built once: reading the font registry is
        not free."""
        from ..core.fonts import FontResolver
        if getattr(self, "_fonts", None) is None:
            self._fonts = FontResolver()
            for path in FONTS_DIR.glob("*.ttf"):
                self._fonts.register(T.FONT_FAMILY, str(path),
                                     italic="italic" in path.stem.lower())
        return self._fonts

    def snapshot_view_to_clipboard(self):
        if self.viewer.current_tab_index < 0:
            QMessageBox.information(self, "Snapshot view", "Open an image or PDF first.")
            return
        pixmap = self.viewer.grab_canvas()
        if pixmap.isNull():
            QMessageBox.critical(self, "Snapshot view", "Could not capture the current view.")
            return
        QApplication.clipboard().setPixmap(pixmap)
        self.set_status("View copied to clipboard")

    def edit_grid_spacing(self):
        from ..core.snap import MM_PER_INCH
        from .dialogs import GridSpacingDialog
        settings = QSettings("Vellum", "Vellum")
        v = self.viewer
        if v.grid_spacing_world is not None:
            spacing, unit = v.grid_spacing_world, GridSpacingDialog.WORLD
        else:
            unit = "in" if settings.value("gridUnit", "mm", type=str) == "in" else "mm"
            spacing = v.grid_spacing_mm / (MM_PER_INCH if unit == "in" else 1.0)
        dlg = GridSpacingDialog(spacing, unit, v.scale_info.unit, v.world_per_mm(), self)
        if dlg.exec() != GridSpacingDialog.DialogCode.Accepted:
            return
        spacing, unit = dlg.values()
        if unit == GridSpacingDialog.WORLD:
            v.set_grid_spacing_world(spacing)
            settings.setValue("gridSpacingWorld", spacing)
            shown = v.scale_info.unit
        else:
            spacing_mm = spacing * (MM_PER_INCH if unit == "in" else 1.0)
            v.set_grid_spacing_mm(spacing_mm)
            settings.setValue("gridSpacingMm", spacing_mm)
            shown = unit
        settings.setValue("gridUnit", unit)
        self.set_status(f"Grid spacing: {spacing:g} {shown}")

    def show_commands(self):
        """Every command and its shortcut, in one non-modal window."""
        from .commands import CommandsDialog
        if self._commands_dialog is None:
            self._commands_dialog = CommandsDialog(self.menuBar(), self)
        self._commands_dialog.show()
        self._commands_dialog.raise_()
        self._commands_dialog.activateWindow()

    def show_about(self):
        QMessageBox.about(
            self, "About Vellum",
            "<b>Vellum v2.1</b><br>"
            "Mark up images and PDFs: measurements, annotations and "
            "contours, to scale.<br><br>"
            "Features:<br>"
            "• Open multi-page PDFs, and images (PNG, JPEG, BMP, TIFF) as new PDFs<br>"
            "• Start from a blank page: paper and screen presets, or any size and resolution<br>"
            "• Pan and zoom · middle-click or scroll · Zoom rectangle (Z)<br>"
            "• Set origin and scale (by distance or coordinates)<br>"
            "• Add labelled points, lines, angles, polygons, polylines, ellipses, text<br>"
            "• Draw polyline / point contours with merged same-label levels<br>"
            "• Draw polyline / point risk contours, summed into iso-risk lines per decade<br>"
            "• On-canvas legend (editable title) · toggle labels · per-object colours<br>"
            "• Annotations persist on canvas with labels<br>"
            "• Select, move, cut, copy and paste objects in pan / zoom mode<br>"
            "• Drag vertex handles directly when an object is selected<br>"
            "• Right-click a vertex to delete it · right-click an edge to insert<br>"
            "• Shift-lock to cardinal directions while measuring<br>"
            "• Grid, and snapping to the grid, PDF content and markups<br>"
            "• Double-click to finish polygon or polyline<br>"
            "• Undo and redo · export measurements to CSV/JSON<br>"
            "• Saves markups into the PDF as native, editable annotations<br><br>"
            "Built with PySide6 and PyMuPDF.",
        )

