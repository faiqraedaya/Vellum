import base64
import math
import os
from copy import deepcopy
from pathlib import Path
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import fitz  # PyMuPDF
from PySide6.QtCore import QByteArray, QEvent, QPoint, Qt, QPointF, QRect, QRectF, QSize, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontInfo, QFontMetricsF, QImage, QPainter, QPalette, QPen,
    QPixmap, QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QMenu, QMessageBox, QPlainTextEdit,
    QSizePolicy, QTabBar, QToolButton, QWidget,
)
from PySide6.QtSvg import QSvgRenderer

from ..core.constants import Tool
from ..core import calibration, contours, legend, measure, page_labels, pages, risk, snap
from .dialogs import (
    ContourLevelsDialog, NameDialog, RiskLevelsDialog, RiskStyleDialog,
    ScaleCoordsDialog, ScaleDistanceDialog, SetOriginDialog, TextBoxDialog,
    textbox_fields,
)
from ..core.models import (
    CONTOUR_KINDS, POINT_CONTOUR_KINDS, POLYLINE_CONTOUR_KINDS, DiagramObject, Point,
    ScaleInfo, callout_leader, is_svg, now_stamp,
)
from ..core.pdf_export import ExportStyle, PageMarkup, arc_points, arrowhead
from ..core.pdf_import import PageImport, import_markups
from . import icons
from .theme import Tokens as T

_HIT_R      = 8   # hit-test radius in screen pixels
_DRAG_THRESH = 4  # pixels before a press becomes a drag
_LEGEND_HANDLE = 8  # side of a selected legend's corner handles, screen pixels
_MAX_UNDO   = 100 # maximum retained undo steps (per page)
# Wait this long after the view stops changing before redrawing the PDF page
# sharp: long enough to skip every frame of a pan or zoom, short enough to
# feel immediate.
_SHARP_DELAY_MS = 120
# Qt measures a mitre from the join point in pen widths; the PDF default
# limit of 10 (ISO 32000-1, 8.4.3.5) is the full mitre length, twice that.
_MITER_LIMIT = 5.0
# A new callout's leader leaves its box straight for this many points before
# turning to the tip; Bluebeam Revu's callouts in the reference file have a
# 19.8 pt landing.
_CALLOUT_LANDING_PT = 20.0
# Snapping. The radius is how near the cursor must come to a corner, line or
# markup to snap to it; a little wider than the hit radius, since a snap
# target cannot be clicked twice to correct a miss.
_SNAP_R = 10          # screen pixels
_SNAP_MARK_R = 5.0    # half-size of the snap marker, screen pixels
# Grid lines closer than this on screen are thinned for drawing (every 2nd,
# 3rd... line); snapping still uses every intersection.
_GRID_MIN_GAP = 8     # screen pixels
_GRID_ALPHA = 0.3     # faint, so the grid never competes with the drawing

# Text search highlight: a wash light enough that the text under it still
# reads, and a margin so the outline clears the glyphs.
_SEARCH_FILL_ALPHA = 0.2
_SEARCH_PAD_PX = 3    # screen pixels

# Tools where Shift locks the next point to horizontal or vertical (or, for
# an ellipse or rectangle, to a square box). Shift overrides snapping.
_LOCKABLE_TOOLS = {
    Tool.ADD_LINE, Tool.ADD_ANGLE, Tool.ADD_POLYGON, Tool.ADD_POLYLINE,
    Tool.ADD_POLYLINE_CONTOUR, Tool.ADD_POLYLINE_RISK_CONTOUR, Tool.ADD_ELLIPSE,
    Tool.ADD_ARROW, Tool.ADD_RECTANGLE, Tool.SET_SCALE_DISTANCE, Tool.SET_SCALE_COORDS,
}
# Tools that place a contour, and so need a scale; and, of those, the ones
# that place a polyline (clicked vertex by vertex) and a risk contour.
_CONTOUR_TOOLS = {Tool.ADD_POINT_CONTOUR, Tool.ADD_POLYLINE_CONTOUR,
                  Tool.ADD_POINT_RISK_CONTOUR, Tool.ADD_POLYLINE_RISK_CONTOUR}
_POLYLINE_CONTOUR_TOOLS = {Tool.ADD_POLYLINE_CONTOUR: "polyline_contour",
                           Tool.ADD_POLYLINE_RISK_CONTOUR: "polyline_risk_contour"}
_POINT_CONTOUR_TOOLS = {Tool.ADD_POINT_CONTOUR: "point_contour",
                        Tool.ADD_POINT_RISK_CONTOUR: "point_risk_contour"}
# Tools that do not place points, so never snap.
_NON_PLACING_TOOLS = {Tool.PAN, Tool.SELECT, Tool.ZOOM_RECT}

# Every colour here comes from theme.py. A mark is an encoded value drawn on
# top of the user's document, so it keeps its colour - and every mark carries
# its own drawn label, so colour is never the only thing identifying it.
_KIND_COLOR = {
    "point":    QColor(T.MARK_POINT),
    "distance": QColor(T.MARK_DISTANCE),
    "angle":    QColor(T.MARK_ANGLE),
    "polygon":  QColor(T.MARK_POLYGON),
    "polyline": QColor(T.MARK_POLYLINE),
    "ellipse":  QColor(T.MARK_ELLIPSE),
    "textbox":  QColor(T.MARK_TEXTBOX),
    "polyline_contour": QColor(T.MARK_CONTOUR),
    "point_contour":    QColor(T.MARK_CONTOUR),
    "polyline_risk_contour": QColor(T.MARK_CONTOUR),
    "point_risk_contour":    QColor(T.MARK_CONTOUR),
    "arrow":     QColor(T.MARK_MARKUP),
    "rectangle": QColor(T.MARK_MARKUP),
    "arc":       QColor(T.MARK_MARKUP),
    "callout":   QColor(T.MARK_MARKUP),
    "image":     QColor(T.MARK_MARKUP),
}

_SEL_COLOR      = QColor(T.MARK_SELECTED)   # the current selection
_LABEL_COLOR    = QColor(T.MARK_TEXTBOX)    # a label with no colour of its own
_PREVIEW_COLOR  = QColor(T.MARK_PREVIEW)    # geometry still being placed
_HANDLE_COLOR   = QColor(T.MARK_SELECTED)   # draggable vertex handles
_DATUM_COLOR    = QColor(T.MARK_ORIGIN)     # origin and scale references
_SKELETON_COLOR = QColor(T.MARK_GUIDE)      # thin dashed defining geometry of contours
_BBOX_COLOR     = QColor(T.MARK_GUIDE)      # thin dashed bounding box (ellipse/textbox)

_PEN_STYLES = {
    "solid":   Qt.PenStyle.SolidLine,
    "dashed":  Qt.PenStyle.DashLine,
    "dotted":  Qt.PenStyle.DotLine,
    "dashdot": Qt.PenStyle.DashDotLine,
}

_H_ALIGN = {
    "left":   Qt.AlignmentFlag.AlignLeft,
    "center": Qt.AlignmentFlag.AlignHCenter,
    "right":  Qt.AlignmentFlag.AlignRight,
}
_V_ALIGN = {
    "top":    Qt.AlignmentFlag.AlignTop,
    "middle": Qt.AlignmentFlag.AlignVCenter,
    "bottom": Qt.AlignmentFlag.AlignBottom,
}


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _dist_pt_to_seg(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _point_in_polygon(px, py, poly) -> bool:
    n = len(poly)
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and px < (xj - xi) * (py - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _polygon(points) -> QPolygonF:
    """A QPolygonF through `points` ([x, y] pairs), copied in as one block:
    a risk contour line can run to thousands of points, and a QPointF made
    per point costs about three times as long. A QPolygonF stores its points
    as (x, y) pairs of qreal, which is double on desktop builds of Qt, so
    its storage is an (n, 2) float64 array."""
    import numpy as np
    import shiboken6

    xy = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    poly = QPolygonF()
    poly.resize(len(xy))
    if len(xy):
        store = shiboken6.VoidPtr(poly.data(), xy.nbytes, True)
        np.frombuffer(store, dtype=np.float64).reshape(-1, 2)[:] = xy
    return poly


# Most points in one piece of a contour line as drawn (_polyline_pieces).
_CONTOUR_PIECE_POINTS = 256


def _polyline_pieces(points) -> List[Tuple[QRectF, QPolygonF]]:
    """The polyline through `points` ([x, y] pairs) cut into pieces of at
    most _CONTOUR_PIECE_POINTS segments, each (its bounding box, polygon).
    Each piece starts at the last point of the one before, so together they
    draw the whole line. A repaint strokes only the pieces on screen: zoomed
    in, that is a small part of a long contour line."""
    import numpy as np

    xy = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    pieces = []
    for start in range(0, max(len(xy) - 1, 1), _CONTOUR_PIECE_POINTS):
        poly = _polygon(xy[start:start + _CONTOUR_PIECE_POINTS + 1])
        pieces.append((poly.boundingRect(), poly))
    return pieces


def _snap_cardinal(base: QPointF, pos: QPointF) -> QPointF:
    dx = pos.x() - base.x()
    dy = pos.y() - base.y()
    angle = math.atan2(dy, dx)
    snapped = round(angle / (math.pi / 2)) * (math.pi / 2)
    dist = math.hypot(dx, dy)
    return QPointF(base.x() + dist * math.cos(snapped), base.y() + dist * math.sin(snapped))


def _square_box(base: QPointF, pos: QPointF, aspect: float = 1.0) -> QPointF:
    """Constrain the opposite corner so the box base→pos has width/height
    `aspect` (1 gives a square, for a circle while holding Shift)."""
    dx = pos.x() - base.x()
    dy = pos.y() - base.y()
    w = max(abs(dx), abs(dy) * aspect)
    sx = -1.0 if dx < 0 else 1.0
    sy = -1.0 if dy < 0 else 1.0
    return QPointF(base.x() + sx * w, base.y() + sy * w / aspect)


def _decode_picture(data: bytes):
    """An image markup's picture: a QSvgRenderer for SVG (drawn as vectors),
    else a QPixmap; None if the data cannot be read."""
    if is_svg(data):
        renderer = QSvgRenderer(QByteArray(data))
        return renderer if renderer.isValid() else None
    img = QImage.fromData(data)
    return None if img.isNull() else QPixmap.fromImage(img)


def _picture_size(pic) -> Optional[Tuple[float, float]]:
    """A picture's natural width and height, or None if it has no area. An
    SVG's is its viewBox, falling back to its width and height attributes."""
    if isinstance(pic, QSvgRenderer):
        box = pic.viewBoxF()
        w, h = (box.width(), box.height()) if box.isValid() else (
            pic.defaultSize().width(), pic.defaultSize().height())
    else:
        w, h = pic.width(), pic.height()
    return (w, h) if w > 0 and h > 0 else None


def _circle_through(a, b, c) -> Optional[Tuple[float, float, float]]:
    """(cx, cy, r) of the circle through three points, or None if they are
    in a line."""
    (ax, ay), (bx, by), (cx, cy) = a, b, c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-9:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    return ux, uy, math.hypot(ax - ux, ay - uy)


def _arc_through(a, b, c):
    """The arc from `a` through `b` to `c` as (box, start_deg, end_deg) in the
    DiagramObject arc convention, or None if the points are in a line."""
    circle = _circle_through(a, b, c)
    if circle is None:
        return None
    ux, uy, r = circle

    def angle(p):
        return math.degrees(math.atan2(-(p[1] - uy), p[0] - ux)) % 360.0
    a1, a2, a3 = angle(a), angle(b), angle(c)
    # Arcs run anticlockwise as seen: if that way round from the first
    # point misses the middle one, the arc runs from the last point instead.
    if (a2 - a1) % 360.0 > (a3 - a1) % 360.0:
        a1, a3 = a3, a1
    return [[ux - r, uy - r], [ux + r, uy + r]], a1, a3


def _seg_insert_point(screen_pos: QPointF, sa: QPointF, sb: QPointF) -> QPointF:
    """Project screen_pos onto segment sa→sb and return the closest screen point."""
    ax, ay = sa.x(), sa.y()
    bx, by = sb.x(), sb.y()
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((screen_pos.x() - ax) * dx + (screen_pos.y() - ay) * dy) / denom)) if denom else 0.0
    return QPointF(ax + t * dx, ay + t * dy)


# ---------------------------------------------------------------------------
# Inline text-box editor (overlay shown on double-click)
# ---------------------------------------------------------------------------

class _InlineTextEditor(QPlainTextEdit):
    """A floating editor for changing a text box's content in place. Commits on
    focus-out or Ctrl+Enter; cancels on Escape."""
    committed = Signal(str)
    cancelled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._done = False

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._done = True
            self.cancelled.emit()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self._done = True
            self.committed.emit(self.toPlainText())
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        if not self._done:
            self._done = True
            self.committed.emit(self.toPlainText())
        super().focusOutEvent(event)


# ---------------------------------------------------------------------------
# PageState — per-page annotation + measurement state
# DocumentTab — per-document state held by ImageViewer
# ---------------------------------------------------------------------------

@dataclass
class PageState:
    """All annotation / measurement state that belongs to a single page. An
    image has exactly one page (index 0); a PDF has one PageState per page so
    annotations, scale, origin and history are kept independent per page."""
    origin: Point = field(default_factory=lambda: Point(0.0, 0.0))
    origin_world: Tuple[float, float] = (0.0, 0.0)
    scale_info: ScaleInfo = field(default_factory=lambda: ScaleInfo(1.0, 1.0, "px"))
    # Anticlockwise angle from the page's x axis to the world x axis.
    rotation_deg: float = 0.0
    # The last calibration check: {"image": [x, y], "world": [X, Y]}, or {}.
    # Cleared whenever the calibration changes, since it no longer applies.
    check_point: dict = field(default_factory=dict)

    temp: List[Point] = field(default_factory=list)
    objects: List[DiagramObject] = field(default_factory=list)
    selection: set = field(default_factory=set)

    undo_stack: List[dict] = field(default_factory=list)
    redo_stack: List[dict] = field(default_factory=list)

    # The page's two legends (core.legend); legend_visible shows or hides both.
    legends: Dict[str, legend.LegendSettings] = field(default_factory=legend.default_legends)
    legend_visible: bool = True


@dataclass
class DocumentTab:
    """All state that belongs to a single opened document (image or PDF). Page
    annotations live in `pages` (keyed by page index); everything here is shared
    across the document's pages (the open file, current view, PDF handle)."""
    file_path: str = ""                 # the PDF it saves to; "" until first saved
    title: str = ""                     # name of a document not yet saved
    suggested_path: str = ""            # offered on the first save
    pixmap: Optional[QPixmap] = None
    pdf_doc: object = None              # fitz.Document or None
    pdf_page_index: int = 0
    pdf_dpi: int = 150

    zoom: float = 1.0
    pan: QPointF = field(default_factory=QPointF)

    pages: Dict[int, PageState] = field(default_factory=dict)
    # The pages as they were when last opened or saved, so a document can
    # tell whether it holds changes not yet saved into its PDF.
    baseline: dict = field(default_factory=dict)
    # The shown PDF page as a MuPDF display list: parsed once, then redrawn
    # at whatever zoom the view needs (see ImageViewer._render_sharp).
    display_list: object = None
    # Snap targets from each page's vector content (core.snap.SnapIndex),
    # built the first time snapping to content needs them.
    snap_content: Dict[int, object] = field(default_factory=dict)
    # Pages moved, inserted, deleted or relabelled since opening or saving:
    # changes the per-page state comparison against `baseline` cannot see.
    structure_changed: bool = False
    # How the summed risk contour lines are drawn on every page: stroke
    # width (image px) and decade colours (core.risk.decade_color). Saved in
    # each page's data, as the PDF has no document-wide Vellum data.
    risk_line_width: float = contours.DEFAULT_CONTOUR_WIDTH
    risk_ramp: tuple = T.RISK_RAMP

    def page(self, index: int) -> PageState:
        """Return the PageState for `index`, creating it on first access."""
        ps = self.pages.get(index)
        if ps is None:
            ps = PageState()
            self.pages[index] = ps
        return ps

    @property
    def current_page_state(self) -> PageState:
        return self.page(self.pdf_page_index)

    def display_label(self) -> str:
        if self.file_path:
            return os.path.basename(self.file_path)
        return self.title or "Untitled"


# ---------------------------------------------------------------------------
# ImageViewer
# ---------------------------------------------------------------------------

class ImageViewer(QWidget):
    # Informational
    scale_set          = Signal(ScaleInfo)
    origin_set         = Signal(Point)
    mouse_world_pos    = Signal(float, float)
    zoom_changed       = Signal(float)
    live_measure       = Signal(str)

    # State changes
    state_restored        = Signal()
    tool_change_requested = Signal(Tool)
    objects_changed       = Signal()
    selection_changed     = Signal(list)
    delete_requested      = Signal()
    properties_requested  = Signal()      # show the selection's properties
    legend_requested      = Signal(str)   # show the settings of this legend (core.legend key)

    # Tab lifecycle
    tab_changed          = Signal(int)     # active tab index changed (or -1)
    tab_close_requested  = Signal(int)     # user clicked X — MainWindow decides
    tab_menu_requested   = Signal(int, QPoint)  # tab index, global position
    pages_changed        = Signal()        # pages moved, added, removed or relabelled

    def __init__(self, parent=None):
        super().__init__(parent)

        # --- Shared (cross-tab) state ---
        self.current_tool  = Tool.PAN
        self._clipboard: List[DiagramObject] = []
        # The object whose format the format painter applies, or None.
        self._format_source: Optional[DiagramObject] = None
        self._mouse_img: Optional[QPointF] = None

        # Transient interaction state (also cross-tab; cancelled on tab switch)
        self._panning      = False
        self._pan_start_screen = QPointF()
        self._pan_start_pan    = QPointF()
        self._pan_moved        = False

        # Vertex drag (in PAN mode, on selected object)
        self._vtx_drag_obj    = -1
        self._vtx_drag_vtx    = -1
        self._vtx_drag_active = False
        self._vtx_drag_start_img  = QPointF()
        self._vtx_drag_start_pts: list = []
        self._vtx_drag_snap: dict = {}

        # Selection drag (PAN mode, moving whole objects)
        self._sel_press_obj = -1
        self._sel_press_pos: Optional[QPointF] = None
        self._sel_drag_active   = False
        self._sel_drag_start    = QPointF()
        self._sel_drag_start_pts: dict = {}
        self._sel_drag_snap: dict = {}

        # Zoom-rect tool
        self._zoom_rect_start: Optional[QPointF] = None   # screen coords

        # Box-select tool
        self._box_sel_start: Optional[QPointF] = None     # screen coords
        self._box_sel_additive = False                    # Ctrl-drag → add to selection
        self._box_sel_base: set = set()                   # selection at drag start

        # View toggles
        self._show_objects = True
        self._show_labels = True

        # Inline text-box editor (created on demand)
        self._inline_editor: Optional[_InlineTextEditor] = None
        self._inline_obj_idx = -1

        # Contour render cache (rebuilt only when the signature changes)
        self._contour_cache: list = []
        self._contour_rings: list = []    # per group: its rings' pieces (_polyline_pieces)
        self._contour_cache_sig = None
        # Last drawn legend boxes, screen px, by legend key; the legend
        # clicked last, shown with corner handles; and a legend being dragged:
        # (key, -1 to move it or the corner dragged to resize it (0 top left,
        # clockwise), press position, box at press, text px at press, undo
        # snapshot, moved yet), screen px.
        self._legend_rects: Dict[str, QRectF] = {}
        self._legend_selected: Optional[str] = None
        self._legend_drag: Optional[tuple] = None

        # Arrow-key nudge burst tracking
        self._nudge_burst_active = False

        # True after calibrating with a check requested: the next click on
        # the page is the check point.
        self._check_pending = False

        # Grid and snapping (shared by every tab, like the view toggles)
        self._grid_visible = False
        self._snap_to_grid = False
        self._snap_to_content = False
        self._snap_to_markup = False
        self._grid_spacing_mm = snap.DEFAULT_GRID_SPACING_MM
        # Spacing in drawing units at each page's scale, or None for the
        # spacing on paper above.
        self._grid_spacing_world: Optional[float] = None
        self._snap_hit: Optional[tuple] = None   # (x, y, kind) under the cursor
        self._markup_snap: Optional[tuple] = None  # (signature, SnapIndex)

        # The visible part of the PDF page drawn from its vectors at screen
        # resolution: (view key, image-px rect it covers, pixmap).
        self._sharp: Optional[tuple] = None
        self._sharp_timer = QTimer(self)
        self._sharp_timer.setSingleShot(True)
        self._sharp_timer.setInterval(_SHARP_DELAY_MS)
        self._sharp_timer.timeout.connect(self._render_sharp)

        # Decoded image markups: uid -> (hash of the encoded data, QPixmap).
        self._image_cache: Dict[str, tuple] = {}

        # The text search result being shown: (tab, page index, image-px rect).
        self._search_hit: Optional[tuple] = None

        # --- Tabs ---
        self._tabs: List[DocumentTab] = []
        self._active_idx: int = -1
        self._suppress_tab_signal = False

        # Tab bar (positioned at top by resizeEvent)
        self._tab_bar = QTabBar(self)
        self._tab_bar.setObjectName("documentTabs")
        self._tab_bar.setTabsClosable(True)
        self._tab_bar.setElideMode(Qt.TextElideMode.ElideMiddle)
        self._tab_bar.setMovable(True)
        self._tab_bar.setDocumentMode(True)
        self._tab_bar.setExpanding(False)
        self._tab_bar.setDrawBase(False)
        self._tab_bar.setUsesScrollButtons(True)
        self._tab_bar.currentChanged.connect(self._on_tab_bar_current_changed)
        self._tab_bar.tabCloseRequested.connect(self._on_tab_bar_close_requested)
        self._tab_bar.tabMoved.connect(self._on_tab_bar_moved)
        # The tab bar ignores right-clicks, which would otherwise fall
        # through to the canvas and open its menu.
        self._tab_bar.installEventFilter(self)
        self._tab_bar.hide()

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        # The canvas keeps a usable width however far the splitter is dragged:
        # below this a fitted page is too small to measure on.
        self.setMinimumSize(420, 320)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    # ------------------------------------------------------------------
    # Per-tab state — delegating properties
    # ------------------------------------------------------------------

    @property
    def _active(self) -> Optional[DocumentTab]:
        if 0 <= self._active_idx < len(self._tabs):
            return self._tabs[self._active_idx]
        return None

    @property
    def _page(self) -> Optional[PageState]:
        """The active document's currently-shown page state (or None)."""
        a = self._active
        return a.current_page_state if a is not None else None

    @property
    def _pixmap(self) -> Optional[QPixmap]:
        return self._active.pixmap if self._active else None
    @_pixmap.setter
    def _pixmap(self, val):
        if self._active is not None:
            self._active.pixmap = val

    @property
    def _pdf_doc(self):
        return self._active.pdf_doc if self._active else None
    @_pdf_doc.setter
    def _pdf_doc(self, val):
        if self._active is not None:
            self._active.pdf_doc = val

    @property
    def _pdf_page_index(self) -> int:
        return self._active.pdf_page_index if self._active else 0
    @_pdf_page_index.setter
    def _pdf_page_index(self, val):
        if self._active is not None:
            self._active.pdf_page_index = val

    @property
    def _pdf_dpi(self) -> int:
        return self._active.pdf_dpi if self._active else 150
    @_pdf_dpi.setter
    def _pdf_dpi(self, val):
        if self._active is not None:
            self._active.pdf_dpi = val

    @property
    def _zoom(self) -> float:
        return self._active.zoom if self._active else 1.0
    @_zoom.setter
    def _zoom(self, val):
        if self._active is not None:
            self._active.zoom = val

    @property
    def _pan(self) -> QPointF:
        return self._active.pan if self._active else QPointF(0.0, 0.0)
    @_pan.setter
    def _pan(self, val):
        if self._active is not None:
            self._active.pan = val

    @property
    def origin(self) -> Point:
        return self._page.origin if self._page else Point(0.0, 0.0)
    @origin.setter
    def origin(self, val):
        if self._page is not None:
            self._page.origin = val

    @property
    def _origin_world(self) -> Tuple[float, float]:
        return self._page.origin_world if self._page else (0.0, 0.0)
    @_origin_world.setter
    def _origin_world(self, val):
        if self._page is not None:
            self._page.origin_world = val

    @property
    def rotation_deg(self) -> float:
        return self._page.rotation_deg if self._page else 0.0
    @rotation_deg.setter
    def rotation_deg(self, val):
        if self._page is not None:
            self._page.rotation_deg = val

    @property
    def check_point(self) -> dict:
        return self._page.check_point if self._page else {}
    @check_point.setter
    def check_point(self, val):
        if self._page is not None:
            self._page.check_point = val

    def check_point_error(self) -> Optional[Tuple[float, float]]:
        """(distance, percent of the calibration baseline) by which the
        page's check point misses its known coordinates, or None."""
        cp = self.check_point
        if not cp:
            return None
        predicted = self.img_to_world(QPointF(*cp["image"]))
        return calibration.check_error(predicted, cp["world"], self.scale_info.real_distance)

    @property
    def scale_info(self) -> ScaleInfo:
        return self._page.scale_info if self._page else ScaleInfo(1.0, 1.0, "px")
    @scale_info.setter
    def scale_info(self, val):
        if self._page is not None:
            self._page.scale_info = val

    @property
    def _temp(self) -> List[Point]:
        return self._page.temp if self._page else []
    @_temp.setter
    def _temp(self, val):
        if self._page is not None:
            self._page.temp = val

    @property
    def objects(self) -> List[DiagramObject]:
        return self._page.objects if self._page else []
    @objects.setter
    def objects(self, val):
        if self._page is not None:
            self._page.objects = val

    @property
    def _selection(self) -> set:
        return self._page.selection if self._page else set()
    @_selection.setter
    def _selection(self, val):
        if self._page is not None:
            self._page.selection = val

    @property
    def _undo_stack(self) -> List[dict]:
        return self._page.undo_stack if self._page else []
    @_undo_stack.setter
    def _undo_stack(self, val):
        if self._page is not None:
            self._page.undo_stack = val

    @property
    def _redo_stack(self) -> List[dict]:
        return self._page.redo_stack if self._page else []
    @_redo_stack.setter
    def _redo_stack(self, val):
        if self._page is not None:
            self._page.redo_stack = val

    @property
    def legends(self) -> Dict[str, legend.LegendSettings]:
        return self._page.legends if self._page else legend.default_legends()

    @property
    def risk_line_width(self) -> float:
        return self._active.risk_line_width if self._active else contours.DEFAULT_CONTOUR_WIDTH

    @property
    def risk_ramp(self) -> tuple:
        return self._active.risk_ramp if self._active else T.RISK_RAMP

    @property
    def legend_visible(self) -> bool:
        return self._page.legend_visible if self._page else True
    @legend_visible.setter
    def legend_visible(self, val):
        if self._page is not None:
            self._page.legend_visible = val

    # ------------------------------------------------------------------
    # Tab management
    # ------------------------------------------------------------------

    @property
    def tab_count(self) -> int:
        return len(self._tabs)

    @property
    def current_tab_index(self) -> int:
        return self._active_idx

    def tab_file_path(self, idx: int) -> str:
        if 0 <= idx < len(self._tabs):
            return self._tabs[idx].file_path
        return ""

    def current_tab_file_path(self) -> str:
        return self._active.file_path if self._active else ""

    def current_tab_label(self) -> str:
        return self._active.display_label() if self._active else ""

    def current_tab_pdf_bytes(self) -> bytes:
        """The active document as PDF bytes, without the markups Vellum took
        over as objects: what a save writes those objects into."""
        if self._active is None or self._active.pdf_doc is None:
            return b""
        return self._active.pdf_doc.tobytes()

    def current_tab_suggested_path(self) -> str:
        """Where a document not yet saved is offered to be saved first."""
        return self._active.suggested_path if self._active else ""

    def add_tab(self, file_path: str = "", activate: bool = True, title: str = "") -> int:
        """Create a new (empty) tab and optionally make it active."""
        tab = DocumentTab(file_path=file_path, title=title)
        self._tabs.append(tab)
        idx = len(self._tabs) - 1

        self._suppress_tab_signal = True
        self._tab_bar.addTab(self._tab_label_for(tab))
        self._tab_bar.setTabToolTip(idx, file_path or tab.display_label())
        self._tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide,
                                   self._make_close_button())
        self._tab_bar.show()
        self._suppress_tab_signal = False

        if activate:
            self.set_current_tab(idx)
        self._update_geometry()
        return idx

    def close_tab(self, idx: int) -> bool:
        """Close the tab at idx. Returns True if removed."""
        if not (0 <= idx < len(self._tabs)):
            return False
        tab = self._tabs[idx]
        if tab.pdf_doc is not None:
            try:
                tab.pdf_doc.close()
            except Exception:
                pass

        del self._tabs[idx]

        self._suppress_tab_signal = True
        self._tab_bar.removeTab(idx)
        self._suppress_tab_signal = False

        if not self._tabs:
            self._active_idx = -1
            self._tab_bar.hide()
            self._cancel_transient_interactions()
            self.tab_changed.emit(-1)
            self.update()
            self._update_geometry()
            return True

        # Adjust active index to stay valid
        new_active = self._tab_bar.currentIndex()
        if new_active < 0:
            new_active = min(idx, len(self._tabs) - 1)
        self._active_idx = new_active
        self._cancel_transient_interactions()
        self.tab_changed.emit(self._active_idx)
        self.update()
        self._update_geometry()
        return True

    def set_current_tab(self, idx: int):
        if not (0 <= idx < len(self._tabs)):
            return
        if idx == self._active_idx:
            # Make sure tab bar reflects it
            if self._tab_bar.currentIndex() != idx:
                self._suppress_tab_signal = True
                self._tab_bar.setCurrentIndex(idx)
                self._suppress_tab_signal = False
            return
        self._cancel_transient_interactions()
        self._active_idx = idx
        if self._tab_bar.currentIndex() != idx:
            self._suppress_tab_signal = True
            self._tab_bar.setCurrentIndex(idx)
            self._suppress_tab_signal = False
        self.tab_changed.emit(idx)
        self.update()

    def refresh_tab_label(self, idx: int):
        if 0 <= idx < len(self._tabs):
            tab = self._tabs[idx]
            self._tab_bar.setTabText(idx, self._tab_label_for(tab))
            self._tab_bar.setTabToolTip(idx, tab.file_path or tab.display_label())

    def _tab_label_for(self, tab: DocumentTab) -> str:
        label = tab.display_label()
        if tab.pdf_doc is not None and len(tab.pdf_doc) > 1:
            label = f"{label}  [{tab.pdf_page_index + 1}/{len(tab.pdf_doc)}]"
        if self._tab_modified(tab):
            label += " *"
        return label

    def _cancel_transient_interactions(self):
        self._finish_inline_edit()
        self._panning = False
        self._pan_moved = False
        self._vtx_drag_active = False
        self._vtx_drag_obj = -1
        self._vtx_drag_vtx = -1
        self._vtx_drag_start_pts = []
        self._sel_drag_active = False
        self._sel_press_obj = -1
        self._sel_press_pos = None
        self._legend_drag = None
        self._zoom_rect_start = None
        self._box_sel_start = None
        self._box_sel_base = set()
        self._nudge_burst_active = False
        self._check_pending = False

    def _on_tab_bar_current_changed(self, idx: int):
        if self._suppress_tab_signal:
            return
        if 0 <= idx < len(self._tabs):
            self.set_current_tab(idx)

    def _make_close_button(self) -> QToolButton:
        """The tab's close control, in the app's own icon family.

        Qt's built-in closable tab draws the platform style's close glyph,
        which on Fusion is a red cross that belongs to no other part of this
        app. The button is looked up by identity when clicked, because a tab's
        index changes as tabs are closed and dragged.
        """
        button = QToolButton(self._tab_bar)
        button.setIcon(icons.icon("close"))
        button.setIconSize(QSize(T.ICON_SIZE, T.ICON_SIZE))
        button.setAutoRaise(True)
        button.setToolTip("Close this document")
        button.clicked.connect(lambda: self._close_button_clicked(button))
        return button

    def _close_button_clicked(self, button: QToolButton):
        for i in range(self._tab_bar.count()):
            if self._tab_bar.tabButton(
                    i, QTabBar.ButtonPosition.RightSide) is button:
                self._on_tab_bar_close_requested(i)
                return

    def _on_tab_bar_close_requested(self, idx: int):
        # MainWindow decides whether to close (with confirmation if needed).
        self.tab_close_requested.emit(idx)

    def eventFilter(self, watched, event):
        if (watched is self._tab_bar and event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.RightButton):
            idx = self._tab_bar.tabAt(event.position().toPoint())
            if idx >= 0:
                self.tab_menu_requested.emit(idx, event.globalPosition().toPoint())
            return True
        return super().eventFilter(watched, event)

    def _on_tab_bar_moved(self, from_idx: int, to_idx: int):
        if from_idx == to_idx:
            return
        tab = self._tabs.pop(from_idx)
        self._tabs.insert(to_idx, tab)
        self._active_idx = self._tab_bar.currentIndex()
        self.update()

    # ------------------------------------------------------------------
    # Canvas-area helpers (region below the tab bar)
    # ------------------------------------------------------------------

    def _canvas_top(self) -> int:
        return self._tab_bar.height() if self._tab_bar.isVisible() else 0

    def _canvas_width(self) -> int:
        return self.width()

    def _canvas_height(self) -> int:
        return max(0, self.height() - self._canvas_top())

    def _canvas_center(self) -> Tuple[float, float]:
        top = self._canvas_top()
        return self.width() / 2.0, top + (self.height() - top) / 2.0

    def _update_geometry(self):
        """Reposition the tab bar across the top of the viewer."""
        if self._tabs:
            h = self._tab_bar.sizeHint().height()
            self._tab_bar.setGeometry(0, 0, self.width(), h)
            self._tab_bar.show()
        else:
            self._tab_bar.hide()

    def resizeEvent(self, event):
        self._finish_inline_edit()
        self._update_geometry()
        super().resizeEvent(event)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def objects_visible(self) -> bool:
        return self._show_objects

    def set_objects_visible(self, visible: bool):
        if self._show_objects == visible:
            return
        self._show_objects = visible
        self.update()

    @property
    def labels_visible(self) -> bool:
        return self._show_labels

    def set_labels_visible(self, visible: bool):
        if self._show_labels == visible:
            return
        self._show_labels = visible
        self.update()

    def set_legend_visible(self, visible: bool):
        if self._page is None or self._page.legend_visible == visible:
            return
        self._page.legend_visible = visible
        # Saved with the page, so it counts as a change to the document.
        self.objects_changed.emit()
        self.update()

    def set_grid_visible(self, on: bool):
        self._grid_visible = on
        self.update()

    def set_snap_to_grid(self, on: bool):
        self._snap_to_grid = on
        self._snap_hit = None
        self.update()

    def set_snap_to_content(self, on: bool):
        self._snap_to_content = on
        self._snap_hit = None
        self.update()

    def set_snap_to_markup(self, on: bool):
        self._snap_to_markup = on
        self._snap_hit = None
        self.update()

    @property
    def grid_spacing_mm(self) -> float:
        return self._grid_spacing_mm

    def set_grid_spacing_mm(self, spacing_mm: float):
        """Space the grid `spacing_mm` apart on the page as printed."""
        if spacing_mm <= 0:
            raise ValueError(f"Grid spacing must be positive, got {spacing_mm} mm")
        self._grid_spacing_mm = spacing_mm
        self._grid_spacing_world = None
        self._snap_hit = None
        self.update()

    @property
    def grid_spacing_world(self) -> Optional[float]:
        """The spacing in drawing units, or None if it is set on paper."""
        return self._grid_spacing_world

    def set_grid_spacing_world(self, spacing: float):
        """Space the grid `spacing` drawing units apart at each page's scale,
        with lines on round world coordinates."""
        if spacing <= 0:
            raise ValueError(f"Grid spacing must be positive, got {spacing}")
        self._grid_spacing_world = spacing
        self._snap_hit = None
        self.update()

    def world_per_mm(self) -> float:
        """Drawing units per millimetre of this page as printed."""
        return snap.grid_spacing_px(1.0, self._pdf_dpi) * self.scale_info.scale_factor

    def _grid(self) -> Tuple[float, Tuple[float, float]]:
        """The grid's spacing in image px, and an intersection on it."""
        sf = self.scale_info.scale_factor
        if self._grid_spacing_world is None or sf <= 0:
            return snap.grid_spacing_px(self._grid_spacing_mm, self._pdf_dpi), (0.0, 0.0)
        o = self._world_to_img(0.0, 0.0)
        return self._grid_spacing_world / sf, (o.x(), o.y())

    def set_legend(self, key: str, settings: legend.LegendSettings) -> None:
        """Give the active page's legend `key` the settings `settings`, as
        one undoable change."""
        if self._page is None or self._page.legends[key] == settings:
            return
        self._push_undo()
        self._page.legends[key] = settings
        self.objects_changed.emit()
        self.update()

    def legend_entries(self) -> Dict[str, List[dict]]:
        """Every entry each legend on the active page could show (core.legend
        .entries), before the user's order, hiding and labels."""
        return legend.entries(self._contour_groups(), self.objects,
                              {k: c.name() for k, c in _KIND_COLOR.items()})

    def edit_risk_style(self):
        """Set the stroke width and decade colours of the summed risk contour
        lines on every page of the active document. Not undoable: undo
        history is per page, and this belongs to no one page (as Show
        legend)."""
        tab = self._active
        if tab is None:
            return
        dlg = RiskStyleDialog(tab.risk_line_width, tab.risk_ramp, T.RISK_RAMP, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        # Qt names colours in lower case, the theme in upper case.
        if (dlg.width() == tab.risk_line_width
                and [c.lower() for c in dlg.colors()] == [c.lower() for c in tab.risk_ramp]):
            return
        tab.risk_line_width, tab.risk_ramp = dlg.width(), dlg.colors()
        # Saved with the document, so it counts as a change to it.
        self.objects_changed.emit()
        self.update()

    @property
    def current_page(self) -> int:
        return self._pdf_page_index

    @property
    def pdf_page_count(self) -> int:
        return len(self._pdf_doc) if self._pdf_doc is not None else 0

    # ------------------------------------------------------------------
    # Coordinate transforms
    # ------------------------------------------------------------------

    def _img_to_screen(self, img_pt: QPointF) -> QPointF:
        cx, cy = self._canvas_center()
        return QPointF(
            (img_pt.x() - self._pan.x()) * self._zoom + cx,
            (img_pt.y() - self._pan.y()) * self._zoom + cy,
        )

    def _screen_to_img(self, screen_pt: QPointF) -> QPointF:
        cx, cy = self._canvas_center()
        return QPointF(
            (screen_pt.x() - cx) / self._zoom + self._pan.x(),
            (screen_pt.y() - cy) / self._zoom + self._pan.y(),
        )

    def img_to_world(self, img_pt: QPointF) -> Tuple[float, float]:
        return calibration.img_to_world(
            (img_pt.x(), img_pt.y()), (self.origin.x, self.origin.y), self._origin_world,
            self.scale_info.scale_factor, self.rotation_deg)

    def _world_to_img(self, wx: float, wy: float) -> QPointF:
        sf = self.scale_info.scale_factor
        if sf == 0:
            return QPointF(self.origin.x, self.origin.y)
        return QPointF(*calibration.world_to_img(
            (wx, wy), (self.origin.x, self.origin.y), self._origin_world, sf,
            self.rotation_deg))

    # ------------------------------------------------------------------
    # File loading
    # ------------------------------------------------------------------

    def open_in_new_tab(self, path: str) -> int:
        """Open the PDF or image at `path` in a new tab; return its index.

        A PDF is read into memory, so its file stays free to be saved over.
        An image becomes a one-page PDF and opens unsaved: it gets a PDF file
        of its own the first time it is saved.

        Raises ValueError, saying why, if the file cannot be opened.
        """
        p = Path(path)
        is_pdf = p.suffix.lower() == ".pdf"
        try:
            doc = (fitz.open("pdf", p.read_bytes()) if is_pdf
                   else pages.image_pdf(path, pages.DEFAULT_DPI))
        except (OSError, RuntimeError, fitz.mupdf.FzErrorBase) as e:
            what = "a PDF" if is_pdf else "an image"
            raise ValueError(f"{p.name} could not be read as {what}.\n\n{e}") from e
        if is_pdf:
            idx = self.open_document(doc, pages.DEFAULT_DPI, file_path=path)
        else:
            idx = self.open_document(doc, pages.DEFAULT_DPI, title=p.stem,
                                     suggested_path=str(p.with_suffix(".pdf")))
        if idx < 0:
            raise ValueError(f"{p.name} opened, but its first page could not be drawn.")
        return idx

    def open_document(self, doc, dpi: int, file_path: str = "", title: str = "",
                      suggested_path: str = "") -> int:
        """Open the PDF `doc` in a new tab, taking its markups over as
        objects. `file_path` is the file it saves to; leave it empty for a
        document not yet saved (a blank page, a converted image), with
        `suggested_path` offered on its first save. Returns the tab index,
        or -1 if the first page could not be drawn."""
        idx = self.add_tab(file_path=file_path, activate=True, title=title)
        tab = self._tabs[idx]
        tab.pdf_dpi = dpi
        tab.pdf_doc = doc
        tab.suggested_path = suggested_path
        try:
            clashes = self._import_markups()
        except ValueError:
            # NewerFormatError: the caller reports it; no half-open tab.
            self.close_tab(idx)
            raise
        if not self._render_pdf_page():
            self.close_tab(idx)
            return -1
        self.fit_to_window()
        self.refresh_tab_label(idx)
        self._warn_style_clashes(clashes)
        return idx

    def _import_markups(self):
        """Take the PDF's markups over as objects (see core.pdf_import). They
        are deleted from the in-memory document the page is rendered from,
        so each is drawn once - as an editable object - and markups Vellum
        cannot draw stay part of the rendered page."""
        tab = self._active
        tab.pages.clear()
        imported = import_markups(tab.pdf_doc, tab.pdf_dpi)
        for idx, imp in imported.items():
            self._apply_import(tab.page(idx), imp)
        # Every page Vellum saved carries the document's risk style; take the
        # first. Colours for a different number of decades than this
        # version's ramp cannot be matched to decades, so they are not used.
        pages = [imp for _, imp in sorted(imported.items())]
        tab.risk_line_width = next(
            (imp.risk_line_width for imp in pages if imp.risk_line_width is not None),
            contours.DEFAULT_CONTOUR_WIDTH)
        tab.risk_ramp = next(
            (tuple(imp.risk_ramp) for imp in pages
             if imp.risk_ramp is not None and len(imp.risk_ramp) == len(T.RISK_RAMP)),
            T.RISK_RAMP)
        clashes = self._unify_contour_styles()
        tab.baseline = self._pages_dict(tab)
        return clashes

    def _unify_contour_styles(self, first=(), last=()) -> List[str]:
        """Give contour levels that share a reference one colour and width
        across every page of the active document (see
        contours.unify_styles). Objects in `first` set the style (an edit);
        objects in `last` take the existing one (a new or pasted contour).
        Returns the references whose styles clashed."""
        tab = self._active
        if tab is None:
            return []
        ends = {id(o) for o in (*first, *last)}
        rest = [o for ps in tab.pages.values() for o in ps.objects if id(o) not in ends]
        return contours.unify_styles([*first, *rest, *last])

    def _warn_style_clashes(self, clashes: List[str]) -> None:
        if clashes:
            QMessageBox.warning(
                self, "Contour colours",
                "Contours with the same reference had different colours or widths. "
                "Each reference now uses the first style found in the document:\n\n"
                + "\n".join(clashes))

    def _apply_import(self, ps: PageState, imp: PageImport):
        """Give page `ps` the objects, scale, origin and legend a page's
        markups were imported as."""
        ps.objects = imp.objects
        if imp.scale is not None:
            ps.scale_info = imp.scale
        if imp.origin is not None:
            ps.origin = imp.origin
        ps.origin_world = imp.origin_world
        ps.rotation_deg = imp.rotation_deg
        ps.check_point = imp.check_point
        ps.legends = imp.legends
        ps.legend_visible = imp.legend_visible
        for obj in ps.objects:
            if obj.kind != "point":
                self._recalculate_object(obj, ps.scale_info)

    def _render_pdf_page(self) -> bool:
        if self._pdf_doc is None:
            return False
        page = self._pdf_doc[self._pdf_page_index]
        self._active.display_list = page.get_displaylist()
        mat = fitz.Matrix(self._pdf_dpi / 72, self._pdf_dpi / 72)
        pix = self._active.display_list.get_pixmap(matrix=mat, alpha=False)
        qimg = QImage.fromData(pix.tobytes("png"))
        if qimg.isNull():
            return False
        self._pixmap = QPixmap.fromImage(qimg)
        self._sharp = None
        return True

    def _view_key(self) -> tuple:
        return (self._active, self._pdf_page_index, self._zoom, self._pan.x(), self._pan.y(),
                self.width(), self.height(), self.devicePixelRatioF())

    def _render_sharp(self):
        """Redraw the part of the PDF page on screen from its vectors, at the
        screen's own resolution. The page pixmap is a raster at pdf_dpi -
        object coordinates are its pixels - so magnified it blurs and shrunk
        it loses thin lines; this covers it, once the view has settled."""
        tab = self._active
        if tab is None or tab.display_list is None or self._pixmap is None:
            return
        top = self._canvas_top()
        visible = QRectF(self._screen_to_img(QPointF(0, top)),
                         self._screen_to_img(QPointF(self.width(), self.height())))
        visible = visible.intersected(QRectF(self._pixmap.rect()))
        if visible.isEmpty():
            return
        pt_per_px = 72.0 / self._pdf_dpi
        clip = fitz.Rect(visible.left() * pt_per_px, visible.top() * pt_per_px,
                         visible.right() * pt_per_px, visible.bottom() * pt_per_px)
        scale = self._zoom * self.devicePixelRatioF() / pt_per_px    # pt -> device px
        pix = tab.display_list.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip,
                                          alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                     QImage.Format.Format_RGB888).copy()
        # The pixmap covers whole device pixels: place it by its own extent.
        px_per_dev = 1.0 / (scale * pt_per_px)
        covers = QRectF(pix.x * px_per_dev, pix.y * px_per_dev,
                        pix.width * px_per_dev, pix.height * px_per_dev)
        self._sharp = (self._view_key(), covers, QPixmap.fromImage(img))
        self.update()

    def _paint_sharp(self, painter: QPainter):
        """Draw the sharp redraw over the page pixmap, and ask for a new one
        whenever the view has moved on from it."""
        if self._active is None or self._active.display_list is None:
            return
        key = self._view_key()
        sharp = self._sharp
        if sharp is not None and sharp[0][:2] == key[:2]:
            # Same page: even after a zoom it is closer than the raster.
            covers, pm = sharp[1], sharp[2]
            painter.drawPixmap(QRectF(self._img_to_screen(covers.topLeft()),
                                      self._img_to_screen(covers.bottomRight())),
                               pm, QRectF(pm.rect()))
        if sharp is None or sharp[0] != key:
            self._sharp_timer.start()

    def go_to_page(self, index: int):
        if self._pdf_doc is None:
            return
        clamped = max(0, min(index, len(self._pdf_doc) - 1))
        if clamped == self._pdf_page_index:
            return
        # Commit any in-progress edit and drop drag state that refers to the
        # current page's objects before switching to the new page's state.
        self._cancel_transient_interactions()
        self._pdf_page_index = clamped
        if self._render_pdf_page():
            if self._active is not None:
                self.refresh_tab_label(self._active_idx)
            # The active page's annotations / scale / origin / legend all changed;
            # state_restored prompts the window to resync its panels.
            self.state_restored.emit()
            self.update()

    # ------------------------------------------------------------------
    # Page structure: move, insert, delete and relabel pages
    # ------------------------------------------------------------------

    def page_labels(self) -> List[str]:
        """The label each page of the active document shows."""
        doc = self._pdf_doc
        return page_labels.resolve(page_labels.read(doc)) if doc is not None else []

    def rearrange_pages(self, order: List[int]):
        """Keep the active document's pages listed in `order`, in that
        order: a permutation moves pages, a subset deletes the others. Each
        page keeps its markups, scale, origin, undo history and label."""
        tab = self._active
        if tab is None or tab.pdf_doc is None or not order:
            return
        if order == list(range(len(tab.pdf_doc))):
            return
        if len(set(order)) != len(order):
            raise ValueError("A page cannot be kept twice")
        # Commits an open text edit to the page it belongs to, before the
        # pages are renumbered under it.
        self._cancel_transient_interactions()
        carried = page_labels.read(tab.pdf_doc)
        tab.pdf_doc.select(order)
        page_labels.write(tab.pdf_doc, [carried[i] for i in order])
        new_index = {old: new for new, old in enumerate(order)}
        tab.pages = {new_index[i]: ps for i, ps in tab.pages.items() if i in new_index}
        tab.snap_content = {new_index[i]: s for i, s in tab.snap_content.items()
                            if i in new_index}
        current = tab.pdf_page_index
        if current in new_index:
            tab.pdf_page_index = new_index[current]
        else:
            # Deleted: show the page that now sits where it was.
            before = sum(1 for i in order if i < current)
            tab.pdf_page_index = min(before, len(order) - 1)
        self._after_pages_changed()

    def insert_pages(self, src, at: int):
        """Insert every page of the PDF `src` (fitz.Document) before page
        `at` of the active document, and show the first of them. Markups
        on `src` are taken over as objects at this document's resolution;
        `src` loses them."""
        tab = self._active
        if tab is None or tab.pdf_doc is None or len(src) == 0:
            return
        self._cancel_transient_interactions()
        doc = tab.pdf_doc
        at = max(0, min(at, len(doc)))
        n = len(src)
        carried = page_labels.read(doc)
        src_carried = page_labels.read(src)
        imported = import_markups(src, tab.pdf_dpi)
        doc.insert_pdf(src, start_at=at if at < len(doc) else -1)
        page_labels.write(doc, carried[:at] + src_carried + carried[at:])

        def shifted(d: dict) -> dict:
            return {(i + n if i >= at else i): v for i, v in d.items()}
        tab.pages = shifted(tab.pages)
        tab.snap_content = shifted(tab.snap_content)
        for i, imp in imported.items():
            self._apply_import(tab.page(at + i), imp)
        clashes = self._unify_contour_styles(
            last=[o for i, imp in imported.items() for o in imp.objects])
        tab.pdf_page_index = at
        self._after_pages_changed()
        self._warn_style_clashes(clashes)

    def set_page_label(self, index: int, label: Optional[str]):
        """Label page `index` of the active document `label`; None to
        continue the numbering of the page before it. Pages after it that
        have no label of their own continue from it."""
        doc = self._pdf_doc
        if doc is None or not 0 <= index < len(doc):
            return
        carried = page_labels.read(doc)
        carried[index] = label
        page_labels.write(doc, carried)
        self._after_pages_changed(render=False)

    def reset_page_labels(self):
        """Number the active document's pages 1, 2, 3... by position."""
        doc = self._pdf_doc
        if doc is None:
            return
        page_labels.write(doc, [None] * len(doc))
        self._after_pages_changed(render=False)

    def _after_pages_changed(self, render: bool = True):
        tab = self._active
        tab.structure_changed = True
        if render:
            self._search_hit = None
            self._render_pdf_page()
        self.refresh_tab_label(self._active_idx)
        self.pages_changed.emit()
        self.state_restored.emit()
        self.update()

    def markup_summary(self) -> Tuple[int, int]:
        """The active document's (objects on all pages, pages with a scale
        set)."""
        tab = self._active
        if tab is None:
            return 0, 0
        objects = sum(len(ps.objects) for ps in tab.pages.values())
        scaled = sum(1 for ps in tab.pages.values() if ps.scale_info.unit != "px")
        return objects, scaled

    # ------------------------------------------------------------------
    # View helpers
    # ------------------------------------------------------------------

    def fit_to_window(self):
        if self._pixmap is None:
            return
        iw, ih = self._pixmap.width(), self._pixmap.height()
        if iw == 0 or ih == 0:
            return
        w = self._canvas_width() or 800
        h = self._canvas_height() or 600
        self._zoom = min(w / iw, h / ih) * 0.95
        self._pan  = QPointF(iw / 2, ih / 2)
        self.zoom_changed.emit(self._zoom)
        self.update()

    def set_zoom(self, zoom: float):
        self._zoom = max(0.05, min(20.0, zoom))
        self.zoom_changed.emit(self._zoom)
        self.update()

    def grab_canvas(self) -> QPixmap:
        """Render the current canvas (image + annotations + contours + legend,
        excluding the tab bar) to a pixmap — used for image export."""
        top = self._canvas_top()
        return self.grab(QRect(0, top, self.width(), self.height() - top))

    def _update_cursor_for_pos(self, screen_pos: Optional[QPointF] = None):
        """Set cursor based on tool and what is under screen_pos."""
        if self.current_tool == Tool.ZOOM_RECT:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if self.current_tool in (Tool.PAN, Tool.SELECT) and screen_pos is not None \
                and not (self._panning or self._vtx_drag_active or self._sel_drag_active):
            corner = self._hit_legend_handle(screen_pos)
            if corner >= 0:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor if corner in (0, 2)
                               else Qt.CursorShape.SizeBDiagCursor)
                return
            if self._hit_legend(screen_pos) is not None:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
                return
        if self.current_tool == Tool.SELECT:
            if self._panning or self._vtx_drag_active or self._sel_drag_active:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                return
            if self._box_sel_start is not None:
                self.setCursor(Qt.CursorShape.CrossCursor)
                return
            if screen_pos is not None:
                for i in self._selection:
                    obj = self.objects[i]
                    if obj.kind == "point":
                        continue
                    for vx, vy in obj.points:
                        sp = self._img_to_screen(QPointF(vx, vy))
                        if math.hypot(sp.x() - screen_pos.x(), sp.y() - screen_pos.y()) <= _HIT_R:
                            self.setCursor(Qt.CursorShape.PointingHandCursor)
                            return
                if self._hit_object(screen_pos) >= 0:
                    self.setCursor(Qt.CursorShape.PointingHandCursor)
                    return
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self.current_tool != Tool.PAN:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if self._panning or self._vtx_drag_active or self._sel_drag_active:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if screen_pos is not None:
            # Vertex handle on a selected object?
            for i in self._selection:
                obj = self.objects[i]
                if obj.kind == "point":
                    continue
                for vx, vy in obj.points:
                    sp = self._img_to_screen(QPointF(vx, vy))
                    if math.hypot(sp.x() - screen_pos.x(), sp.y() - screen_pos.y()) <= _HIT_R:
                        self.setCursor(Qt.CursorShape.PointingHandCursor)
                        return
            # Hovering over any object?
            if self._hit_object(screen_pos) >= 0:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                return
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    # ------------------------------------------------------------------
    # Paint
    # ------------------------------------------------------------------

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        top = self._canvas_top()
        canvas_rect = QRectF(0, top, self.width(), max(0, self.height() - top))
        # The document sits on a mat, so the edge of the page stays visible
        # even when the page itself is white.
        painter.fillRect(canvas_rect, QColor(T.mat()))

        if self._pixmap is None:
            # Not a blank rectangle: one tertiary line saying what appears
            # here and which action fills it.
            painter.setPen(QColor(T.ink_hex(T.INK_TERTIARY)))
            if self._active is None:
                msg = ("No document open\n"
                       "Open an image or PDF (Ctrl+O) to start measuring")
            else:
                msg = "Loading…"
            painter.drawText(canvas_rect, Qt.AlignmentFlag.AlignCenter, msg)
            return

        # Clip drawing to the canvas area so nothing bleeds under the tab bar.
        painter.save()
        painter.setClipRect(canvas_rect)

        iw, ih = self._pixmap.width(), self._pixmap.height()
        cx, cy = self._canvas_center()
        x0 = cx - self._pan.x() * self._zoom
        y0 = cy - self._pan.y() * self._zoom
        dest = QRectF(x0, y0, iw * self._zoom, ih * self._zoom)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(dest, self._pixmap, QRectF(self._pixmap.rect()))
        self._paint_sharp(painter)
        self._paint_grid(painter)

        self._paint_search_hit(painter)
        self._paint_origin(painter)
        if self._show_objects:
            self._paint_objects(painter)
        self._paint_temp(painter)
        self._paint_snap_marker(painter)
        self._paint_zoom_rect(painter)
        self._paint_box_select(painter)

        if self._show_objects:
            self._paint_legend(painter)

        painter.restore()

    def _paint_grid(self, painter: QPainter):
        """The snap grid across the page, under everything drawn on it."""
        if not self._grid_visible:
            return
        step, (ox, oy) = self._grid()
        step *= max(1, math.ceil(_GRID_MIN_GAP / (step * self._zoom)))
        top = self._canvas_top()
        visible = QRectF(self._screen_to_img(QPointF(0, top)),
                         self._screen_to_img(QPointF(self.width(), self.height())))
        visible = visible.intersected(QRectF(self._pixmap.rect()))
        if visible.isEmpty():
            return
        color = QColor(_SKELETON_COLOR)
        color.setAlphaF(_GRID_ALPHA)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(QPen(color, 1))
        for i in range(math.ceil((visible.left() - ox) / step),
                       math.floor((visible.right() - ox) / step) + 1):
            x = ox + i * step
            painter.drawLine(self._img_to_screen(QPointF(x, visible.top())),
                             self._img_to_screen(QPointF(x, visible.bottom())))
        for i in range(math.ceil((visible.top() - oy) / step),
                       math.floor((visible.bottom() - oy) / step) + 1):
            y = oy + i * step
            painter.drawLine(self._img_to_screen(QPointF(visible.left(), y)),
                             self._img_to_screen(QPointF(visible.right(), y)))
        painter.restore()

    def _paint_snap_marker(self, painter: QPainter):
        """Mark the point a click would land on, shaped by what it snapped to:
        square for a vertex, triangle for a midpoint, cross for a point on a
        line, plus for a grid intersection."""
        hit = self._snap_hit
        if hit is None or self._shift_locked() or not (
                self.current_tool not in _NON_PLACING_TOOLS or self._vtx_drag_active):
            return
        sp = self._img_to_screen(QPointF(hit[0], hit[1]))
        x, y, r = sp.x(), sp.y(), _SNAP_MARK_R
        painter.save()
        painter.setPen(QPen(QColor(T.MARK_SNAP), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        kind = hit[2]
        if kind == "vertex":
            painter.drawRect(QRectF(x - r, y - r, 2 * r, 2 * r))
        elif kind == "midpoint":
            painter.drawPolygon(QPolygonF([QPointF(x, y - r), QPointF(x + r, y + r),
                                           QPointF(x - r, y + r)]))
        elif kind == "edge":
            painter.drawLine(QPointF(x - r, y - r), QPointF(x + r, y + r))
            painter.drawLine(QPointF(x - r, y + r), QPointF(x + r, y - r))
        else:
            painter.drawLine(QPointF(x - r, y), QPointF(x + r, y))
            painter.drawLine(QPointF(x, y - r), QPointF(x, y + r))
        painter.restore()

    def _paint_search_hit(self, painter: QPainter):
        hit = self._search_hit
        if hit is None or hit[0] is not self._active or hit[1] != self._pdf_page_index:
            return
        x0, y0, x1, y1 = hit[2]
        # A little margin so the outline does not sit on the glyphs.
        pad = _SEARCH_PAD_PX
        rect = QRectF(self._img_to_screen(QPointF(x0, y0)),
                      self._img_to_screen(QPointF(x1, y1))).normalized()
        rect.adjust(-pad, -pad, pad, pad)
        fill = QColor(T.MARK_SELECTED)
        fill.setAlphaF(_SEARCH_FILL_ALPHA)
        painter.save()
        painter.setPen(QPen(QColor(T.MARK_SELECTED), 2))
        painter.setBrush(QBrush(fill))
        painter.drawRect(rect)
        painter.restore()

    def _paint_origin(self, painter: QPainter):
        sp = self._img_to_screen(QPointF(self.origin.x, self.origin.y))
        painter.setPen(QPen(_DATUM_COLOR, 2))
        x, y = int(sp.x()), int(sp.y())
        painter.drawLine(x - 12, y, x + 12, y)
        painter.drawLine(x, y - 12, x, y + 12)

    @staticmethod
    def _width_img(obj: DiagramObject) -> float:
        """An object's line width in image pixels (2 if unset)."""
        return obj.line_width if obj.line_width and obj.line_width > 0 else 2.0

    def _screen_width(self, width_img: float) -> float:
        """A line width on the page (image px) at the current zoom, as a PDF
        viewer draws it, but never under one screen pixel so a line stays
        visible zoomed right out."""
        return max(1.0, width_img * self._zoom)

    def _obj_pen(self, obj: DiagramObject, selected: bool,
                 width_img: Optional[float] = None) -> QPen:
        """Stroke pen for a line-based object, honoring its color, opacity,
        line width and line style (selection overrides the color)."""
        color = QColor(_SEL_COLOR if selected else (
            QColor(obj.color) if obj.color else _KIND_COLOR.get(obj.kind, _LABEL_COLOR)
        ))
        color.setAlphaF(max(0.0, min(1.0, obj.opacity)))
        pen = QPen(color, self._screen_width(
            width_img if width_img is not None else self._width_img(obj)))
        pen.setStyle(_PEN_STYLES.get(obj.line_style, Qt.PenStyle.SolidLine))
        # PDF's default caps and joins, which the exported markups use.
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        pen.setMiterLimit(_MITER_LIMIT)
        return pen

    @staticmethod
    def _fill_brush(obj: DiagramObject) -> QBrush:
        if not obj.fill_color:
            return QBrush(Qt.BrushStyle.NoBrush)
        color = QColor(obj.fill_color)
        color.setAlphaF(max(0.0, min(1.0, obj.fill_opacity)))
        return QBrush(color)

    def _screen_box(self, obj: DiagramObject) -> QRectF:
        """The box an object's first two points span, on screen."""
        return QRectF(self._img_to_screen(QPointF(*obj.points[0])),
                      self._img_to_screen(QPointF(*obj.points[1]))).normalized()

    def _paint_line_end(self, painter: QPainter, kind: str, tip, tail,
                        width_img: float, pen: QPen):
        """An open or closed arrowhead at `tip` (image px), as exported."""
        if kind not in ("OpenArrow", "ClosedArrow"):
            return
        left, right = arrowhead(tuple(tip), tuple(tail), width_img)
        pts = QPolygonF([self._img_to_screen(QPointF(*p)) for p in (left, tip, right)])
        solid = QPen(pen)
        solid.setStyle(Qt.PenStyle.SolidLine)
        painter.setPen(solid)
        if kind == "OpenArrow":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(pts)
        else:
            painter.setBrush(QBrush(pen.color()))
            painter.drawPolygon(pts)
            painter.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_objects(self, painter: QPainter):
        # Objects are drawn in list order, so later ones lie on top. A merged
        # contour boundary goes in at the layer of its topmost contour.
        contour_idx = [i for i, o in enumerate(self.objects) if o.is_contour and not o.hidden]
        rings_at: dict = {}
        for g, rings in zip(self._contour_groups(), self._contour_rings):
            rings_at.setdefault(contour_idx[g["top"]], []).append((g, rings))
        for i, obj in enumerate(self.objects):
            if obj.hidden:
                continue
            selected = i in self._selection
            if i in rings_at:
                self._paint_contours(painter, rings_at[i])

            if obj.kind == "point":
                self._paint_point(painter, obj, i, selected)
            elif obj.kind == "distance":
                self._paint_distance(painter, obj, selected)
            elif obj.kind == "angle":
                self._paint_angle(painter, obj, selected)
            elif obj.kind == "polygon":
                self._paint_polygon(painter, obj, selected)
            elif obj.kind == "polyline":
                self._paint_polyline(painter, obj, selected)
            elif obj.kind == "ellipse":
                self._paint_ellipse(painter, obj, selected)
            elif obj.kind == "textbox":
                self._paint_textbox(painter, obj, selected)
            elif obj.kind == "callout":
                self._paint_callout(painter, obj, selected)
            elif obj.kind == "arrow":
                self._paint_arrow(painter, obj, selected)
            elif obj.kind == "rectangle":
                self._paint_rectangle(painter, obj, selected)
            elif obj.kind == "arc":
                self._paint_arc(painter, obj, selected)
            elif obj.kind == "image":
                self._paint_image(painter, obj, selected)
            elif obj.kind in CONTOUR_KINDS:
                self._paint_contour_skeleton(painter, obj, selected)

            if selected and obj.kind not in ("point", *POINT_CONTOUR_KINDS) and not obj.locked:
                self._paint_vertex_handles(painter, obj.points)

    def _label_color(self, obj: DiagramObject, selected: bool) -> QColor:
        """Colour for an object's on-canvas text label: the selection colour when
        selected, otherwise the object's own colour (falling back to the kind
        default, then a neutral label colour)."""
        if selected:
            return _SEL_COLOR
        if obj.color:
            return QColor(obj.color)
        return _KIND_COLOR.get(obj.kind, _LABEL_COLOR)

    def _paint_point(self, painter, obj, idx, selected):
        if not obj.points:
            return
        sp = self._img_to_screen(QPointF(*obj.points[0]))
        base = QColor(obj.color) if obj.color else _KIND_COLOR["point"]
        fill_color = _SEL_COLOR if selected else base
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(fill_color))
        painter.drawEllipse(sp, 5.0, 5.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if not self._show_labels:
            return
        label = obj.name or f"P{idx + 1}"
        painter.setPen(self._label_color(obj, selected))
        painter.drawText(QPointF(sp.x() + 9, sp.y() - 7), label)
        wx, wy = self.img_to_world(QPointF(*obj.points[0]))
        painter.drawText(QPointF(sp.x() + 9, sp.y() + 6), f"({wx:.2f}, {wy:.2f})")

    def _paint_obj_label(self, painter, anchor: QPointF, obj, fallback: str,
                         selected: bool = False):
        """Draw an object's label (DiagramObject.label_lines) near `anchor`
        (baseline of the first line), in the object's own colour (red when
        selected)."""
        if not self._show_labels:
            return
        painter.setPen(self._label_color(obj, selected))
        line_h = painter.fontMetrics().height()
        for i, text in enumerate(obj.label_lines(fallback)):
            painter.drawText(QPointF(anchor.x(), anchor.y() + i * line_h), text)

    def _paint_distance(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        sp0 = self._img_to_screen(QPointF(*obj.points[0]))
        sp1 = self._img_to_screen(QPointF(*obj.points[1]))
        painter.setPen(self._obj_pen(obj, selected))
        painter.drawLine(sp0, sp1)
        mid = QPointF((sp0.x() + sp1.x()) / 2, (sp0.y() + sp1.y()) / 2)
        self._paint_obj_label(painter, QPointF(mid.x() + 5, mid.y() - 5), obj, "Line", selected)

    def _paint_angle(self, painter, obj, selected):
        if len(obj.points) < 3:
            return
        sp = [self._img_to_screen(QPointF(*p)) for p in obj.points]
        painter.setPen(self._obj_pen(obj, selected))
        painter.drawLine(sp[0], sp[1])
        painter.drawLine(sp[2], sp[1])
        self._paint_obj_label(painter, QPointF(sp[1].x() + 5, sp[1].y() - 5), obj, "Angle", selected)

    def _paint_polygon(self, painter, obj, selected):
        if len(obj.points) < 3:
            return
        pen = self._obj_pen(obj, selected)
        sps = [self._img_to_screen(QPointF(*p)) for p in obj.points]
        if obj.fill_color:
            painter.setBrush(self._fill_brush(obj))
        elif obj.is_measurement:
            # An area measurement is tinted with its own colour.
            fill = QColor(pen.color())
            fill.setAlpha(40)
            painter.setBrush(QBrush(fill))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen)
        painter.drawPolygon(QPolygonF(sps))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        cx = sum(s.x() for s in sps) / len(sps)
        cy = sum(s.y() for s in sps) / len(sps)
        self._paint_obj_label(painter, QPointF(cx + 5, cy), obj, "Polygon", selected)

    def _paint_polyline(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        sps = [self._img_to_screen(QPointF(*p)) for p in obj.points]
        painter.setPen(self._obj_pen(obj, selected))
        # One path, so a see-through line does not darken where it turns.
        painter.drawPolyline(QPolygonF(sps))
        mid = sps[len(sps) // 2]
        self._paint_obj_label(painter, QPointF(mid.x() + 5, mid.y() - 5), obj, "Polyline",
                              selected)

    def _paint_ellipse(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        sp0 = self._img_to_screen(QPointF(*obj.points[0]))
        sp1 = self._img_to_screen(QPointF(*obj.points[1]))
        rect = QRectF(sp0, sp1).normalized()
        if obj.is_measurement:
            # thin dashed bounding box
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(_SEL_COLOR if selected else _BBOX_COLOR, 1, Qt.PenStyle.DashLine))
            painter.drawRect(rect)
        # the ellipse itself
        painter.setBrush(self._fill_brush(obj))
        painter.setPen(self._obj_pen(obj, selected))
        painter.drawEllipse(rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        self._paint_obj_label(painter, QPointF(rect.center().x() + 5, rect.top() - 5),
                              obj, "Ellipse", selected)

    def _paint_arrow(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        p0, p1 = obj.points[:2]
        pen = self._obj_pen(obj, selected)
        painter.setPen(pen)
        painter.drawLine(self._img_to_screen(QPointF(*p0)), self._img_to_screen(QPointF(*p1)))
        ends = (list(obj.line_ends) + ["None", "None"])[:2]
        w = self._width_img(obj)
        self._paint_line_end(painter, ends[0], p0, p1, w, pen)
        self._paint_line_end(painter, ends[1], p1, p0, w, pen)

    def _paint_rectangle(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        painter.setBrush(self._fill_brush(obj))
        painter.setPen(self._obj_pen(obj, selected))
        painter.drawRect(self._screen_box(obj))
        painter.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_arc(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        (ax, ay), (bx, by) = obj.points[:2]
        pts = arc_points((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)),
                         obj.start_angle, obj.end_angle)
        painter.setPen(self._obj_pen(obj, selected))
        painter.drawPolyline(QPolygonF([self._img_to_screen(QPointF(x, y)) for x, y in pts]))

    def _paint_image(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        rect = self._screen_box(obj)
        pic = self._image_picture(obj)
        if pic is not None:
            painter.save()
            painter.setOpacity(max(0.0, min(1.0, obj.opacity)))
            if isinstance(pic, QSvgRenderer):
                # Drawn as vectors at the current zoom, never via a bitmap.
                pic.setAspectRatioMode(Qt.AspectRatioMode.IgnoreAspectRatio)
                pic.render(painter, rect)
            else:
                painter.drawPixmap(rect, pic, QRectF(pic.rect()))
            painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if obj.border:
            painter.setPen(self._obj_pen(obj, selected))
            painter.drawRect(rect)
        elif selected or pic is None:
            painter.setPen(QPen(_SEL_COLOR if selected else _BBOX_COLOR, 1, Qt.PenStyle.DashLine))
            painter.drawRect(rect)

    def _image_picture(self, obj: DiagramObject):
        """The decoded picture of an image markup (a QPixmap, or a
        QSvgRenderer for SVG), decoded once per change; None if unreadable."""
        key = hash(obj.image)
        cached = self._image_cache.get(obj.uid)
        if cached is not None and cached[0] == key:
            return cached[1]
        pic = _decode_picture(base64.b64decode(obj.image)) if obj.image else None
        self._image_cache[obj.uid] = (key, pic)
        return pic

    def _paint_callout(self, painter, obj, selected):
        if len(obj.points) < 4:
            return
        self._paint_text_box(painter, obj, self._screen_box(obj), selected)
        tip, knee, end = callout_leader(obj.points)
        leader = [tip, knee, end] if knee != end else [tip, end]
        # With no border the leader still shows, 1 pt wide, as Bluebeam draws it.
        w = self._width_img(obj) if obj.border else self._pdf_dpi / 72.0
        pen = self._obj_pen(obj, selected, w)
        pen.setStyle(Qt.PenStyle.SolidLine)
        painter.setPen(pen)
        painter.drawPolyline(QPolygonF([self._img_to_screen(QPointF(*p)) for p in leader]))
        self._paint_line_end(painter, (list(obj.line_ends) or ["OpenArrow"])[0],
                             tip, leader[1], w, pen)

    def _paint_textbox(self, painter, obj, selected):
        if len(obj.points) < 2:
            return
        self._paint_text_box(painter, obj, self._screen_box(obj), selected)

    def _paint_text_box(self, painter, obj, rect: QRectF, selected: bool):
        """The box and text of a text box or callout."""
        # fill (optional)
        painter.setBrush(self._fill_brush(obj))
        if obj.border:
            painter.setPen(self._obj_pen(obj, selected))
        elif selected:
            # No border of its own: outline the selection so the box shows.
            painter.setPen(QPen(_SEL_COLOR, 1, Qt.PenStyle.DashLine))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRect(rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # text (hidden while this box is being edited in place)
        editing = (
            self._inline_editor is not None
            and 0 <= self._inline_obj_idx < len(self.objects)
            and self.objects[self._inline_obj_idx] is obj
        )
        if obj.text and not editing:
            # save/restore: the zoom-scaled font must not leak into whatever is
            # painted next (later object labels, the legend).
            painter.save()
            painter.setFont(self._textbox_font(obj, painter.font()))
            painter.setPen(QColor(obj.font_color) if obj.font_color else QColor(T.MARK_TEXTBOX))
            align = (_H_ALIGN.get(obj.h_align, Qt.AlignmentFlag.AlignLeft)
                     | _V_ALIGN.get(obj.v_align, Qt.AlignmentFlag.AlignTop))
            painter.drawText(rect.adjusted(4, 2, -4, -2),
                             int(align | Qt.TextFlag.TextWordWrap),
                             obj.text)
            painter.restore()

    def _textbox_font(self, obj: DiagramObject, base: QFont) -> QFont:
        """The text box's font at the current zoom. Its size is in points on
        the page (as in a PDF editor), so it scales with the page: one page
        point is dpi / 72 image pixels."""
        font = QFont(base)
        if obj.font_family:
            font.setFamily(obj.font_family)
        size = obj.font_size if obj.font_size and obj.font_size > 0 else 12
        screen_px = size * self._pdf_dpi / 72.0 * self._zoom
        font.setPointSizeF(max(1.0, screen_px * 72.0 / max(1, self.logicalDpiY())))
        font.setBold(obj.bold)
        font.setItalic(obj.italic)
        font.setUnderline(obj.underline)
        return font

    def _paint_contour_skeleton(self, painter, obj, selected):
        """Thin dashed defining geometry (polyline or single point) of a contour
        object, so it is visible and selectable. The contour rings themselves are
        drawn merged, by _paint_contours. Hidden along with the labels
        unless the object is selected, so the selection stays visible."""
        if not obj.points:
            return
        if not self._show_labels and not selected:
            return
        sps = [self._img_to_screen(QPointF(*p)) for p in obj.points]
        color = _SEL_COLOR if selected else _SKELETON_COLOR
        if obj.kind in POINT_CONTOUR_KINDS:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawEllipse(sps[0], 4.0, 4.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
        else:
            painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
            for i in range(len(sps) - 1):
                painter.drawLine(sps[i], sps[i + 1])
        if self._show_labels and obj.show_label and obj.name:
            painter.setPen(color)
            painter.drawText(QPointF(sps[0].x() + 7, sps[0].y() - 6), obj.name)

    def _paint_vertex_handles(self, painter: QPainter, points: list):
        painter.setPen(QPen(_HANDLE_COLOR, 1))
        painter.setBrush(QBrush(_HANDLE_COLOR))
        for px, py in points:
            sp = self._img_to_screen(QPointF(px, py))
            painter.drawEllipse(sp, 6.0, 6.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_temp(self, painter: QPainter):
        if not self._temp:
            return
        pts_screen = [self._img_to_screen(QPointF(p.x, p.y)) for p in self._temp]

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(_PREVIEW_COLOR))
        for sp in pts_screen:
            painter.drawEllipse(sp, 5.0, 5.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        tool    = self.current_tool
        preview = self._preview_screen_pt()

        if tool in (Tool.ADD_LINE, Tool.ADD_ARROW):
            if len(pts_screen) == 1 and preview:
                painter.setPen(QPen(_PREVIEW_COLOR, 1, Qt.PenStyle.DashLine))
                painter.drawLine(pts_screen[0], preview)

        elif tool == Tool.ADD_ARC and preview:
            painter.setPen(QPen(_PREVIEW_COLOR, 1, Qt.PenStyle.DashLine))
            if len(pts_screen) == 1:
                painter.drawLine(pts_screen[0], preview)
            elif len(pts_screen) == 2:
                arc = _arc_through(*[(p.x(), p.y()) for p in (*pts_screen, preview)])
                if arc is None:
                    painter.drawPolyline(QPolygonF([*pts_screen, preview]))
                else:
                    (x0, y0), (x1, y1) = arc[0]
                    painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in
                                                    arc_points((x0, y0, x1, y1), arc[1], arc[2])]))

        elif tool == Tool.ADD_CALLOUT and preview:
            painter.setPen(QPen(_PREVIEW_COLOR, 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if len(pts_screen) == 1:
                painter.drawLine(pts_screen[0], preview)
            elif len(pts_screen) == 2:
                painter.drawRect(QRectF(pts_screen[1], preview).normalized())
                tip, knee, end = self._callout_knee(
                    pts_screen[0], pts_screen[1], preview, landing=_CALLOUT_LANDING_PT)
                painter.drawPolyline(QPolygonF([QPointF(*tip), QPointF(*knee), QPointF(*end)]))

        elif tool == Tool.ADD_ANGLE:
            painter.setPen(QPen(_KIND_COLOR["angle"], 2))
            for i in range(len(pts_screen) - 1):
                painter.drawLine(pts_screen[i], pts_screen[i + 1])
            if preview:
                painter.setPen(QPen(_KIND_COLOR["angle"], 1, Qt.PenStyle.DashLine))
                painter.drawLine(pts_screen[-1], preview)

        elif tool in (Tool.SET_SCALE_DISTANCE, Tool.SET_SCALE_COORDS):
            if len(pts_screen) == 2:
                painter.setPen(QPen(_DATUM_COLOR, 2, Qt.PenStyle.DashLine))
                painter.drawLine(pts_screen[0], pts_screen[1])
            elif len(pts_screen) == 1 and preview:
                painter.setPen(QPen(_DATUM_COLOR, 1, Qt.PenStyle.DashLine))
                painter.drawLine(pts_screen[0], preview)

        elif tool == Tool.ADD_POLYGON:
            all_pts = pts_screen + ([preview] if preview else [])
            painter.setPen(QPen(_KIND_COLOR["polygon"], 2))
            fill = QColor(_KIND_COLOR["polygon"])
            fill.setAlpha(30)
            painter.setBrush(QBrush(fill))
            if len(all_pts) >= 2:
                painter.drawPolygon(QPolygonF(all_pts))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(_KIND_COLOR["polygon"])
            for i, sp in enumerate(pts_screen):
                painter.drawText(QPointF(sp.x() + 7, sp.y() - 4), str(i + 1))

        elif tool == Tool.ADD_POLYLINE or tool in _POLYLINE_CONTOUR_TOOLS:
            painter.setPen(QPen(_KIND_COLOR["polyline"], 2))
            for i in range(len(pts_screen) - 1):
                painter.drawLine(pts_screen[i], pts_screen[i + 1])
            if preview and pts_screen:
                painter.setPen(QPen(_PREVIEW_COLOR, 1, Qt.PenStyle.DashLine))
                painter.drawLine(pts_screen[-1], preview)
            painter.setPen(_KIND_COLOR["polyline"])
            for i, sp in enumerate(pts_screen):
                painter.drawText(QPointF(sp.x() + 7, sp.y() - 4), str(i + 1))

        elif tool in (Tool.ADD_ELLIPSE, Tool.ADD_TEXTBOX, Tool.ADD_RECTANGLE, Tool.ADD_IMAGE):
            if len(pts_screen) == 1 and preview:
                rect = QRectF(pts_screen[0], preview).normalized()
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(_BBOX_COLOR, 1, Qt.PenStyle.DashLine))
                painter.drawRect(rect)
                if tool == Tool.ADD_ELLIPSE:
                    painter.setPen(QPen(_KIND_COLOR["ellipse"], 2))
                    painter.drawEllipse(rect)

    def _paint_zoom_rect(self, painter: QPainter):
        if self.current_tool != Tool.ZOOM_RECT or self._zoom_rect_start is None:
            return
        if self._mouse_img is None:
            return
        s0 = self._zoom_rect_start
        s1 = self._img_to_screen(self._mouse_img)
        rect = QRectF(s0, s1).normalized()
        painter.setPen(QPen(_PREVIEW_COLOR, 1, Qt.PenStyle.DashLine))
        fill = QColor(_PREVIEW_COLOR)
        fill.setAlpha(20)
        painter.setBrush(QBrush(fill))
        painter.drawRect(rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)

    def _paint_box_select(self, painter: QPainter):
        if self.current_tool != Tool.SELECT or self._box_sel_start is None:
            return
        if self._mouse_img is None:
            return
        s0 = self._box_sel_start
        s1 = self._img_to_screen(self._mouse_img)
        rect = QRectF(s0, s1).normalized()
        painter.setPen(QPen(_SEL_COLOR, 1, Qt.PenStyle.DashLine))
        fill = QColor(_SEL_COLOR)
        fill.setAlpha(35)
        painter.setBrush(QBrush(fill))
        painter.drawRect(rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)

    # ------------------------------------------------------------------
    # Contours (merged buffers) + legend
    # ------------------------------------------------------------------

    def _contour_signature(self):
        """Cheap signature of all contour geometry + levels + scale; used to
        avoid recomputing shapely unions on every repaint."""
        sig = [round(self.scale_info.scale_factor, 9), self.risk_line_width, self.risk_ramp]
        for obj in self.objects:
            if not obj.is_contour or obj.hidden:
                continue
            sig.append((
                obj.kind, obj.spread,
                tuple((round(x, 3), round(y, 3)) for x, y in obj.points),
                tuple((str(l.get("reference", "")),
                       round(float(l.get("distance", 0) or 0), 6),
                       round(float(l.get("width", 0) or 0), 3),
                       l.get("color", ""), l.get("risk")) for l in obj.levels),
            ))
        return tuple(sig)

    def _contour_groups(self) -> list:
        sig = self._contour_signature()
        if sig != self._contour_cache_sig:
            contour_objs = [o for o in self.objects if o.is_contour and not o.hidden]
            self._contour_cache = contours.build_contour_groups(
                contour_objs, self.scale_info.scale_factor,
                default_color=T.contour(0),
            ) + risk.build_risk_groups(
                contour_objs, self.scale_info.scale_factor,
                self.risk_ramp, self.risk_line_width,
            )
            # Every ring as polygons in image px, made once here: a repaint
            # maps them to the screen with the painter's transform, in C++,
            # rather than point by point in Python.
            self._contour_rings = [
                [piece for exterior, interiors in g["polygons"]
                 for ring in (exterior, *interiors) for piece in _polyline_pieces(ring)]
                for g in self._contour_cache]
            self._contour_cache_sig = sig
        return self._contour_cache

    def _paint_contours(self, painter: QPainter, groups: list):
        """Draw contour groups, each given as (group, its pieces from
        _contour_rings). Only the pieces on screen are stroked."""
        view = QRectF(self._screen_to_img(QPointF(0, self._canvas_top())),
                      self._screen_to_img(QPointF(self.width(), self.height())))
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)   # no fill, line only
        # Image px to screen, as _img_to_screen.
        cx, cy = self._canvas_center()
        painter.translate(cx - self._pan.x() * self._zoom, cy - self._pan.y() * self._zoom)
        painter.scale(self._zoom, self._zoom)
        for g, pieces in groups:
            width = self._screen_width(float(g.get("width", 2) or 2))
            # Cosmetic: the width is in screen px, unscaled by the transform.
            pen = QPen(QColor(g["color"]), width)
            pen.setCosmetic(True)
            painter.setPen(pen)
            # A piece just off screen can still reach onto it by its stroke.
            margin = width / self._zoom
            left, right = view.left() - margin, view.right() + margin
            top, bottom = view.top() - margin, view.bottom() + margin
            for box, poly in pieces:
                if (box.right() >= left and box.left() <= right
                        and box.bottom() >= top and box.top() <= bottom):
                    painter.drawPolyline(poly)
        painter.restore()

    def _label_px(self) -> float:
        return float(QFontInfo(self.font()).pixelSize())

    def _legend_font_px(self, settings: legend.LegendSettings) -> float:
        return settings.font_px or self._label_px()

    def _legend_fonts(self, px: float) -> Tuple[QFont, QFont]:
        """The legend's text and title fonts, `px` high. Set in points, which
        take fractions, so a legend resized by dragging grows smoothly."""
        font = QFont(self.font())
        font.setPointSizeF(px * 72.0 / self.logicalDpiY())
        title_font = QFont(font)
        title_font.setBold(True)
        return font, title_font

    def _legend_area(self) -> QRectF:
        """The part of the widget the legends are placed in: the canvas
        below the tab bar."""
        top = self._canvas_top()
        return QRectF(0, top, self.width(), self.height() - top)

    def _paint_legend(self, painter: QPainter):
        """The page's legends, over the canvas at a fixed size: where the
        user dragged them in the window, or stacked down the top right
        corner. They stay put as the drawing is zoomed and panned, and keep
        their place as the window is resized. The PDF export puts them at
        the same place on the page."""
        self._legend_rects = {}
        if self._active is None or not self.legend_visible:
            return
        all_entries = self.legend_entries()
        boxes = []
        for key in legend.LEGEND_KEYS:
            settings = self.legends[key]
            shown = legend.arrange(all_entries[key], settings)
            if not settings.visible or not shown:
                continue
            px = self._legend_font_px(settings)
            k = px / self._label_px()
            font, title_font = self._legend_fonts(px)
            fm, tfm = QFontMetricsF(font), QFontMetricsF(title_font)
            w, h = legend.box_size(tfm.horizontalAdvance(settings.title),
                                   [fm.horizontalAdvance(e["label"]) for e in shown],
                                   fm.height(), k)
            boxes.append((key, w, h, settings.pos, settings.title, shown, font, title_font, k))
        area = self._legend_area()
        corners = legend.place(area.width(), area.height(),
                               [(key, w, h, pos) for key, w, h, pos, *_ in boxes])
        painter.save()
        for key, w, h, _, title, shown, font, title_font, k in boxes:
            x, y = corners[key]
            rect = QRectF(area.x() + x, area.y() + y, w, h)
            self._legend_rects[key] = rect
            self._paint_legend_box(painter, rect, title, shown, font, title_font, k)
        rect = self._legend_rects.get(self._legend_selected)
        if rect is not None:
            painter.setPen(QPen(_SEL_COLOR, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)
            painter.setBrush(QBrush(_HANDLE_COLOR))
            half = _LEGEND_HANDLE / 2.0
            for c in self._legend_corners(rect):
                painter.drawRect(QRectF(c.x() - half, c.y() - half, _LEGEND_HANDLE, _LEGEND_HANDLE))
        painter.restore()

    @staticmethod
    def _legend_corners(rect: QRectF) -> List[QPointF]:
        """A legend box's corners: top left, then clockwise."""
        return [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]

    def _paint_legend_box(self, painter: QPainter, rect: QRectF, title: str, shown: list,
                          font: QFont, title_font: QFont, k: float) -> None:
        """One legend box at `rect`, screen px, its layout scaled by `k`
        (text size / label size)."""
        fm, tfm = QFontMetricsF(font), QFontMetricsF(title_font)
        fh = fm.height()
        pad, swatch_w = legend.PAD * k, legend.SWATCH_W * k
        line_h = fh + legend.ROW_EXTRA * k
        # The legend's box and text take the canvas and the ink ladder rather
        # than a colour of their own. Only the swatches carry colour - they
        # are the data.
        painter.setPen(QPen(QColor(T.ink_hex(T.SURFACE_BORDER_STRONG)), 1))
        painter.setBrush(QBrush(QColor(T.CANVAS)))
        painter.drawRect(rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = rect.x() + pad
        painter.setFont(title_font)
        painter.setPen(QColor(T.INK))
        painter.drawText(QPointF(cx, rect.y() + pad + tfm.ascent()), title)

        painter.setFont(font)
        for idx, e in enumerate(shown, start=1):
            top = rect.y() + pad + line_h * idx
            # The swatch takes the line's width, clamped so a thick line
            # stays inside its row. A note has none.
            sw = max(k, min(e["width"] * k, fh))
            sy = top + fh / 2.0
            pen = QPen(QColor(e["color"] or T.INK), sw)
            pen.setStyle(_PEN_STYLES.get(e["style"], Qt.PenStyle.SolidLine))
            if e["swatch"] == "line":
                painter.setPen(pen)
                painter.drawLine(QPointF(cx, sy), QPointF(cx + swatch_w, sy))
            elif e["swatch"] == "area":
                if e["fill"]:
                    fill = QColor(e["fill"])
                    fill.setAlphaF(max(0.0, min(1.0, e["fill_opacity"])))
                    painter.setBrush(QBrush(fill))
                painter.setPen(pen)
                painter.drawRect(QRectF(cx, top + fh * 0.15, swatch_w, fh * 0.7))
                painter.setBrush(Qt.BrushStyle.NoBrush)
            elif e["swatch"] == "marker":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(e["color"])))
                painter.drawEllipse(QPointF(cx + swatch_w / 2.0, sy), fh * 0.3, fh * 0.3)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QColor(T.INK))
            painter.drawText(QPointF(cx + swatch_w + legend.GAP * k, top + fm.ascent()),
                             e["label"])

    def _hit_legend_handle(self, screen_pos: QPointF) -> int:
        """The corner handle of the selected legend under `screen_pos` (0 top
        left, clockwise), or -1."""
        rect = self._legend_rects.get(self._legend_selected)
        if rect is None or not self._show_objects:
            return -1
        for i, c in enumerate(self._legend_corners(rect)):
            if abs(c.x() - screen_pos.x()) <= _HIT_R and abs(c.y() - screen_pos.y()) <= _HIT_R:
                return i
        return -1

    def _select_legend(self, key: Optional[str]) -> None:
        """Show legend `key` as selected (None for none). A legend and
        objects are not selected together, so Delete and the arrow keys
        never act on objects the user is not looking at."""
        if key is not None and self._selection:
            self._selection.clear()
            self.selection_changed.emit([])
        if key != self._legend_selected:
            self._legend_selected = key
            self.update()

    def _hit_legend(self, screen_pos: QPointF) -> Optional[str]:
        """The key of the legend under `screen_pos`, or None."""
        if not self._show_objects:
            return None
        # The risk legend is drawn last, so it is on top.
        for key in reversed(legend.LEGEND_KEYS):
            rect = self._legend_rects.get(key)
            if rect is not None and rect.contains(screen_pos):
                return key
        return None

    def _preview_screen_pt(self) -> Optional[QPointF]:
        if self._mouse_img is None or not self._temp:
            return None
        return self._img_to_screen(self._apply_snap(self._mouse_img))

    def _shift_pressed(self) -> bool:
        return bool(
            QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
        )

    def _shift_locked(self) -> bool:
        """True while Shift is locking the next point of the shape being drawn."""
        return (self._shift_pressed() and bool(self._temp)
                and self.current_tool in _LOCKABLE_TOOLS)

    def _placement(self, img_pos: QPointF) -> Tuple[QPointF, Optional[tuple]]:
        """Where a point clicked at `img_pos` lands, and the snap target it
        landed on (None if it did not snap). Shift's lock wins over snapping."""
        if self._shift_locked():
            base = QPointF(self._temp[-1].x, self._temp[-1].y)
            if self.current_tool in (Tool.ADD_ELLIPSE, Tool.ADD_RECTANGLE):
                return _square_box(base, img_pos), None
            return _snap_cardinal(base, img_pos), None
        hit = self._snap_target(img_pos)
        return (QPointF(hit[0], hit[1]) if hit else img_pos), hit

    def _apply_snap(self, img_pos: QPointF) -> QPointF:
        return self._placement(img_pos)[0]

    def _snap_target(self, img_pos: QPointF, exclude: int = -1) -> Optional[tuple]:
        """The snap target for `img_pos` as (x, y, kind), or None. A content
        or markup target within the snap radius wins over the grid; the grid
        always has one. `exclude` is an object being edited, which must not
        snap to itself."""
        if self._pixmap is None:
            return None
        x, y = img_pos.x(), img_pos.y()
        indexes = []
        if self._snap_to_content:
            content = self._content_snap_index()
            if content is not None:
                indexes.append(content)
        if self._snap_to_markup:
            indexes.append(self._markup_snap_index(exclude))
        hit = snap.find_snap(x, y, _SNAP_R / self._zoom, indexes) if indexes else None
        if hit is None and self._snap_to_grid:
            step, origin = self._grid()
            gx, gy = snap.nearest_grid(x, y, step, origin)
            hit = (gx, gy, "grid")
        return hit

    def _content_snap_index(self):
        """Snap targets from the current PDF page's drawing, built on first
        use (a large drawing takes a moment). None for an image."""
        tab = self._active
        if tab is None or tab.pdf_doc is None:
            return None
        index = tab.snap_content.get(tab.pdf_page_index)
        if index is None:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                index = snap.content_index(tab.pdf_doc[tab.pdf_page_index], tab.pdf_dpi)
            finally:
                QApplication.restoreOverrideCursor()
            tab.snap_content[tab.pdf_page_index] = index
        return index

    def _markup_snap_index(self, exclude: int):
        """Snap targets from the page's objects. Rebuilt only when an object's
        geometry has changed: building is far slower than this comparison."""
        sig = (exclude, tuple(
            (o.kind, o.hidden, o.start_angle, o.end_angle, tuple(map(tuple, o.points)))
            for o in self.objects))
        if self._markup_snap is None or self._markup_snap[0] != sig:
            self._markup_snap = (sig, snap.markup_index(self.objects, exclude))
        return self._markup_snap[1]

    # ------------------------------------------------------------------
    # Tool selection
    # ------------------------------------------------------------------

    def set_tool(self, tool: Tool):
        self._finish_inline_edit()
        self._vtx_drag_active = False
        self._vtx_drag_obj    = -1
        self._vtx_drag_vtx    = -1
        self._sel_drag_active = False
        self._sel_press_obj   = -1
        self._legend_selected = None
        self._legend_drag     = None
        self._zoom_rect_start = None
        self._box_sel_start   = None
        self._box_sel_base    = set()
        self.current_tool = tool
        self._check_pending = False
        self._temp.clear()
        self._snap_hit = None
        self._update_cursor_for_pos()
        self.update()

    # ------------------------------------------------------------------
    # Mouse events
    # ------------------------------------------------------------------

    def mousePressEvent(self, event):
        if self._active is None:
            return
        self._finish_inline_edit()
        self._nudge_burst_active = False
        pos = QPointF(event.position())
        btn = event.button()

        if btn == Qt.MouseButton.MiddleButton:
            self._start_pan(pos)
            return

        if btn == Qt.MouseButton.LeftButton:
            if self.current_tool == Tool.ZOOM_RECT:
                self._zoom_rect_start = pos
                return

            if self.current_tool in (Tool.PAN, Tool.SELECT):
                corner = self._hit_legend_handle(pos)
                key = self._legend_selected if corner >= 0 else self._hit_legend(pos)
                self._select_legend(key)
                if key is not None:
                    self._legend_drag = (key, corner, pos, QRectF(self._legend_rects[key]),
                                         self._legend_font_px(self.legends[key]),
                                         self._snapshot(), False)
                    return
                # Vertex drag on selected object?
                vtx_obj, vtx_idx = self._hit_selected_vertex(pos)
                if vtx_obj >= 0:
                    self._begin_vtx_drag(vtx_obj, vtx_idx, pos)
                    return
                hit = self._hit_object(pos)
                if hit >= 0:
                    self._sel_press_obj = hit
                    self._sel_press_pos = pos
                elif self.current_tool == Tool.SELECT:
                    # Empty space → start box selection (no left-drag pan in SELECT)
                    self._box_sel_start = pos
                    self._box_sel_additive = bool(
                        event.modifiers() & Qt.KeyboardModifier.ControlModifier
                    )
                    self._box_sel_base = (
                        set(self._selection) if self._box_sel_additive else set()
                    )
                else:
                    self._start_pan(pos)
            else:
                self._left_click(pos)

        elif btn == Qt.MouseButton.RightButton:
            self._right_click(pos)

    def mouseMoveEvent(self, event):
        pos = QPointF(event.position())

        snap_moved = False
        if self._pixmap is not None:
            self._mouse_img = self._screen_to_img(pos)
            shown, hit = self._mouse_img, None
            if self.current_tool not in _NON_PLACING_TOOLS:
                shown, hit = self._placement(self._mouse_img)
            snap_moved = hit != self._snap_hit
            self._snap_hit = hit
            wx, wy = self.img_to_world(shown)
            self.mouse_world_pos.emit(wx, wy)
            self._emit_live_measure()

        if self._panning:
            delta = pos - self._pan_start_screen
            if math.hypot(delta.x(), delta.y()) > _DRAG_THRESH:
                self._pan_moved = True
            self._pan = QPointF(
                self._pan_start_pan.x() - delta.x() / self._zoom,
                self._pan_start_pan.y() - delta.y() / self._zoom,
            )
            self.update()
            return

        if self._legend_drag is not None:
            key, corner, start, box, px0, snap_, moved = self._legend_drag
            if not moved and (pos - start).manhattanLength() <= _DRAG_THRESH:
                return
            self._legend_drag = (key, corner, start, box, px0, snap_, True)
            area = self._legend_area()
            settings = self.legends[key]
            if corner < 0:
                new = box.topLeft() + (pos - start)
                w, h = box.width(), box.height()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            else:
                # Everything in the legend is in proportion to its text, so
                # it is resized by scaling the text, about the opposite
                # corner; the box keeps its shape, following the pointer's
                # larger stretch. Distances count away from that corner, so
                # dragging past it shrinks the legend to its smallest.
                anchor = self._legend_corners(box)[(corner + 2) % 4]
                sx = -1.0 if corner in (0, 3) else 1.0
                sy = -1.0 if corner in (0, 1) else 1.0
                k = max((pos.x() - anchor.x()) * sx / box.width(),
                        (pos.y() - anchor.y()) * sy / box.height())
                px = round(min(legend.MAX_FONT_PX, max(legend.MIN_FONT_PX, px0 * k)), 1)
                k = px / px0
                w, h = box.width() * k, box.height() * k
                new = QPointF(anchor.x() - w if corner in (0, 3) else anchor.x(),
                              anchor.y() - h if corner in (0, 1) else anchor.y())
                settings.font_px = px
            new -= area.topLeft()
            settings.pos = legend.position((new.x(), new.y()), (w, h),
                                           (area.width(), area.height()))
            self.update()
            return

        if self._vtx_drag_active:
            img_pos = self._screen_to_img(pos)
            dx = img_pos.x() - self._vtx_drag_start_img.x()
            dy = img_pos.y() - self._vtx_drag_start_img.y()
            obj = self.objects[self._vtx_drag_obj]
            ox, oy = self._vtx_drag_start_pts[self._vtx_drag_vtx]
            new_pt = QPointF(ox + dx, oy + dy)
            # Shift while resizing constrains the dragged corner relative to
            # the (fixed) opposite corner: ellipses and rectangles go square,
            # an image keeps the proportions it had when the drag began.
            if (obj.kind in ("ellipse", "rectangle", "image") and self._shift_pressed()
                    and len(self._vtx_drag_start_pts) == 2):
                fx, fy = self._vtx_drag_start_pts[1 - self._vtx_drag_vtx]
                aspect = 1.0
                if obj.kind == "image":
                    w0, h0 = abs(ox - fx), abs(oy - fy)
                    if w0 > 0 and h0 > 0:
                        aspect = w0 / h0
                new_pt = _square_box(QPointF(fx, fy), new_pt, aspect)
                self._snap_hit = None
            else:
                self._snap_hit = self._snap_target(new_pt, exclude=self._vtx_drag_obj)
                if self._snap_hit is not None:
                    new_pt = QPointF(self._snap_hit[0], self._snap_hit[1])
            obj.points[self._vtx_drag_vtx] = [new_pt.x(), new_pt.y()]
            self._recalculate_object(obj)
            self.update()
            return

        if self._sel_press_obj >= 0 and self._sel_press_pos is not None:
            delta = pos - self._sel_press_pos
            if not self._sel_drag_active and math.hypot(delta.x(), delta.y()) > _DRAG_THRESH:
                if self._sel_press_obj not in self._selection:
                    self._selection = {self._sel_press_obj}
                    self.selection_changed.emit(sorted(self._selection))
                self._sel_drag_start_pts = {
                    i: [list(p) for p in self.objects[i].points]
                    for i in self._selection if not self.objects[i].locked
                }
                # With only locked objects to drag, the press stays a click.
                if self._sel_drag_start_pts:
                    self._sel_drag_snap = self._snapshot()
                    self._sel_drag_start = self._screen_to_img(self._sel_press_pos)
                    self._sel_drag_active = True
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)

            if self._sel_drag_active:
                img_pos = self._screen_to_img(pos)
                dx = img_pos.x() - self._sel_drag_start.x()
                dy = img_pos.y() - self._sel_drag_start.y()
                for i, orig in self._sel_drag_start_pts.items():
                    self.objects[i].points = [[x + dx, y + dy] for x, y in orig]
                    if self.objects[i].kind != "point":
                        self._recalculate_object(self.objects[i])
                self.update()
                return

        if self.current_tool == Tool.ZOOM_RECT and self._zoom_rect_start is not None:
            self.update()
            return

        if self.current_tool == Tool.SELECT and self._box_sel_start is not None:
            self.update()
            return

        # Update the hover cursor. Only repaint when there is a live drawing
        # preview to refresh — idle hover (no in-progress object) doesn't change
        # the canvas, so repainting the whole image every mouse move is wasteful.
        self._update_cursor_for_pos(pos)
        if self._temp or snap_moved:
            self.update()

    def mouseReleaseEvent(self, event):
        btn = event.button()

        if self._panning and btn in (Qt.MouseButton.MiddleButton, Qt.MouseButton.LeftButton):
            self._panning = False
            if not self._pan_moved:
                self._selection.clear()
                self.selection_changed.emit([])
            self._update_cursor_for_pos(QPointF(event.position()))
            return

        if self._legend_drag is not None and btn == Qt.MouseButton.LeftButton:
            *_, snap_, moved = self._legend_drag
            self._legend_drag = None
            if moved:
                self._record_undo(snap_)
                self.objects_changed.emit()
            self._update_cursor_for_pos(QPointF(event.position()))
            return

        if self._vtx_drag_active and btn == Qt.MouseButton.LeftButton:
            self._record_undo(self._vtx_drag_snap)
            self._recalculate_object(self.objects[self._vtx_drag_obj])
            self._vtx_drag_active = False
            self._vtx_drag_vtx    = -1
            self._vtx_drag_start_pts = []
            self._snap_hit = None
            self.objects_changed.emit()
            self._update_cursor_for_pos(QPointF(event.position()))
            self.update()
            return

        if btn == Qt.MouseButton.LeftButton and self.current_tool in (Tool.PAN, Tool.SELECT):
            if self._sel_drag_active:
                self._record_undo(self._sel_drag_snap)
                self._sel_drag_active = False
                self._sel_press_obj   = -1
                self._sel_press_pos   = None
                self.objects_changed.emit()
                self._update_cursor_for_pos(QPointF(event.position()))
                self.update()
            elif self._sel_press_obj >= 0:
                self._handle_selection_click(self._sel_press_obj, event.modifiers())
                self._sel_press_obj = -1
                self._sel_press_pos = None
            elif self.current_tool == Tool.SELECT and self._box_sel_start is not None:
                self._finish_box_select(QPointF(event.position()))

        if btn == Qt.MouseButton.LeftButton and self.current_tool == Tool.ZOOM_RECT:
            self._finish_zoom_rect(QPointF(event.position()))

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.fit_to_window()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        tool = self.current_tool
        if tool in (Tool.PAN, Tool.SELECT) and self._show_objects:
            pos = QPointF(event.position())
            # Double-click a legend to show its settings.
            key = self._hit_legend(pos)
            if key is not None:
                self.legend_requested.emit(key)
                return
            # Double-click a text box to edit its text in place, anything
            # else to show its properties.
            hit = self._hit_object(pos)
            if hit >= 0 and self.objects[hit].kind in ("textbox", "callout"):
                self._begin_inline_text_edit(hit)
                return
            if hit >= 0:
                if self._selection != {hit}:
                    self._selection = {hit}
                    self.selection_changed.emit([hit])
                    self.update()
                self.properties_requested.emit()
                return
        # The first click of the double-click already added a point via mousePressEvent.
        # Finish with that point included.
        if tool == Tool.ADD_POLYGON and len(self._temp) >= 3:
            self._finish_polygon()
        elif tool == Tool.ADD_POLYLINE and len(self._temp) >= 2:
            self._finish_polyline()
        elif tool in _POLYLINE_CONTOUR_TOOLS and len(self._temp) >= 2:
            self._finish_polyline_contour(_POLYLINE_CONTOUR_TOOLS[tool])

    def wheelEvent(self, event):
        if self._active is None:
            return
        self._finish_inline_edit()
        pos = QPointF(event.position())
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        mouse_img = self._screen_to_img(pos)
        self._zoom = max(0.05, min(20.0, self._zoom * factor))
        cx, cy = self._canvas_center()
        self._pan = QPointF(
            mouse_img.x() - (pos.x() - cx) / self._zoom,
            mouse_img.y() - (pos.y() - cy) / self._zoom,
        )
        self.zoom_changed.emit(self._zoom)
        self.update()

    def keyPressEvent(self, event):
        key  = event.key()
        mods = event.modifiers()

        if key == Qt.Key.Key_Escape:
            if self._vtx_drag_active:
                self._cancel_vtx_drag()
            elif self._legend_selected is not None:
                self._select_legend(None)
            elif self._box_sel_start is not None:
                self._box_sel_start = None
                self._box_sel_base = set()
                self.update()
            elif self._selection:
                self._selection.clear()
                self.selection_changed.emit([])
                self.update()
            elif self.current_tool != Tool.PAN:
                self._temp.clear()
                self.tool_change_requested.emit(Tool.PAN)
                self.set_tool(Tool.PAN)
            else:
                self._temp.clear()
                self.update()

        # Arrow-key nudge of the selection (no menu shortcut owns these). Delete,
        # cut/copy/paste and select-all are handled by the Edit-menu shortcuts,
        # which intercept those keys before they reach this widget.
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down) \
                and self.current_tool in (Tool.PAN, Tool.SELECT) and self._selection:
            step = 10.0 if (mods & Qt.KeyboardModifier.ShiftModifier) else 1.0
            dx = -step if key == Qt.Key.Key_Left else step if key == Qt.Key.Key_Right else 0.0
            dy = -step if key == Qt.Key.Key_Up   else step if key == Qt.Key.Key_Down  else 0.0
            self._nudge_selection(dx, dy, autorepeat=event.isAutoRepeat())

        elif key == Qt.Key.Key_Shift:
            self.update()

        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Shift:
            self.update()
        elif event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                              Qt.Key.Key_Up, Qt.Key.Key_Down):
            if not event.isAutoRepeat():
                self._nudge_burst_active = False
        else:
            super().keyReleaseEvent(event)

    # ------------------------------------------------------------------
    # Pan helper
    # ------------------------------------------------------------------

    def _start_pan(self, pos: QPointF):
        self._panning = True
        self._pan_moved = False
        self._pan_start_screen = pos
        self._pan_start_pan    = QPointF(self._pan)
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    # ------------------------------------------------------------------
    # Selection helpers
    # ------------------------------------------------------------------

    def _handle_selection_click(self, idx: int, mods):
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        if ctrl:
            if idx in self._selection:
                self._selection.discard(idx)
            else:
                self._selection.add(idx)
        else:
            self._selection = {idx}
        self.selection_changed.emit(sorted(self._selection))
        self.update()

    def set_selection(self, indices: list):
        self._selection = set(indices)
        if self._selection:
            self._legend_selected = None
        self.update()

    def select_all(self):
        """Select every object drawn; hidden ones are left out."""
        self._selection = {i for i, o in enumerate(self.objects) if not o.hidden}
        self._legend_selected = None
        self.selection_changed.emit(sorted(self._selection))
        self.update()

    # ------------------------------------------------------------------
    # Clipboard
    # ------------------------------------------------------------------

    def copy_selection(self):
        if not self._selection:
            return
        self._clipboard = [deepcopy(self.objects[i]) for i in sorted(self._selection)]

    def cut_selection(self):
        if not self._selection:
            return
        self.copy_selection()
        self._push_undo()
        for i in sorted(self._selection, reverse=True):
            del self.objects[i]
        self._selection.clear()
        self.selection_changed.emit([])
        self.objects_changed.emit()
        self.update()

    def paste(self, screen_pos: Optional[QPointF] = None):
        if not self._clipboard:
            return
        if any(o.is_contour for o in self._clipboard) and self._contours_blocked():
            return
        all_pts = [p for obj in self._clipboard for p in obj.points]
        if screen_pos is not None and all_pts:
            img_pos = self._screen_to_img(screen_pos)
            cx = sum(p[0] for p in all_pts) / len(all_pts)
            cy = sum(p[1] for p in all_pts) / len(all_pts)
            off_x = img_pos.x() - cx
            off_y = img_pos.y() - cy
        else:
            off_x = off_y = 0.0

        self._push_undo()
        base = len(self.objects)
        for obj in self._clipboard:
            new_obj = deepcopy(obj)
            new_obj.points = [[x + off_x, y + off_y] for x, y in new_obj.points]
            new_obj.name = self._copy_name(new_obj.name)
            new_obj.timestamp = now_stamp()
            new_obj.renew_uid()
            self.objects.append(new_obj)

        self._unify_contour_styles(last=self.objects[base:])
        self._selection = set(range(base, len(self.objects)))
        self.selection_changed.emit(sorted(self._selection))
        self.objects_changed.emit()
        self.update()

    @staticmethod
    def _copy_name(name: str) -> str:
        base = name if name else ""
        return f"{base} - Copy" if base else "Copy"

    def duplicate_selection(self):
        """Duplicate currently-selected objects at the same coordinates."""
        if not self._selection:
            return
        sel_sorted = sorted(self._selection)
        sources = [deepcopy(self.objects[i]) for i in sel_sorted]

        self._push_undo()
        base = len(self.objects)
        for obj in sources:
            new_obj = deepcopy(obj)
            new_obj.name = self._copy_name(new_obj.name)
            new_obj.timestamp = now_stamp()
            new_obj.renew_uid()
            self.objects.append(new_obj)

        self._selection = set(range(base, len(self.objects)))
        self.selection_changed.emit(sorted(self._selection))
        self.objects_changed.emit()
        self.update()

    def _nudge_selection(self, dx: float, dy: float, autorepeat: bool = False):
        """Shift selected objects by (dx, dy) image pixels. One undo per burst."""
        movable = [i for i in self._selection if not self.objects[i].locked]
        if not movable or (dx == 0.0 and dy == 0.0):
            return
        if not self._nudge_burst_active:
            self._push_undo()
            self._nudge_burst_active = True
        for i in movable:
            obj = self.objects[i]
            obj.points = [[x + dx, y + dy] for x, y in obj.points]
            if obj.kind != "point":
                self._recalculate_object(obj)
        self.objects_changed.emit()
        self.update()

    # ------------------------------------------------------------------
    # Reordering
    # ------------------------------------------------------------------

    def move_selected_up(self):
        """Move each selected object one slot earlier in the list."""
        if not self._selection:
            return
        sel_sorted = sorted(self._selection)
        if sel_sorted[0] == 0:
            return
        self._push_undo()
        new_sel = set()
        for i in sel_sorted:
            self.objects[i - 1], self.objects[i] = self.objects[i], self.objects[i - 1]
            new_sel.add(i - 1)
        self._selection = new_sel
        self.selection_changed.emit(sorted(self._selection))
        self.objects_changed.emit()
        self.update()

    def move_selected_down(self):
        """Move each selected object one slot later in the list."""
        if not self._selection:
            return
        sel_sorted = sorted(self._selection, reverse=True)
        if sel_sorted[0] == len(self.objects) - 1:
            return
        self._push_undo()
        new_sel = set()
        for i in sel_sorted:
            self.objects[i + 1], self.objects[i] = self.objects[i], self.objects[i + 1]
            new_sel.add(i + 1)
        self._selection = new_sel
        self.selection_changed.emit(sorted(self._selection))
        self.objects_changed.emit()
        self.update()

    # ------------------------------------------------------------------
    # Deletion
    # ------------------------------------------------------------------

    def delete_selected(self):
        if not self._selection:
            return
        self._push_undo()
        for i in sorted(self._selection, reverse=True):
            del self.objects[i]
        self._selection.clear()
        self.selection_changed.emit([])
        self.objects_changed.emit()
        self.update()

    def clear_all_objects(self):
        if not self.objects:
            return
        self._push_undo()
        self.objects.clear()
        self._selection.clear()
        self.selection_changed.emit([])
        self.objects_changed.emit()
        self.update()

    # ------------------------------------------------------------------
    # Click handlers
    # ------------------------------------------------------------------

    def _left_click(self, screen_pos: QPointF):
        img_pos = self._apply_snap(self._screen_to_img(screen_pos))
        tool    = self.current_tool

        img_pt = Point(img_pos.x(), img_pos.y())

        if (tool in _CONTOUR_TOOLS
                and not self._temp and self._contours_blocked()):
            return

        if tool == Tool.SET_ORIGIN:
            dlg = SetOriginDialog(self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                wx, wy = dlg.values()
                self._push_undo()
                self.origin = img_pt
                self._origin_world = (wx, wy)
                self.check_point = {}
                self.origin_set.emit(img_pt)
                self.update()

        elif tool == Tool.SET_SCALE_COORDS and self._check_pending:
            self._finish_check_point(img_pt)

        elif tool in (Tool.SET_SCALE_DISTANCE, Tool.SET_SCALE_COORDS):
            self._temp.append(img_pt)
            if len(self._temp) == 2:
                self._finish_scale()
            self.update()

        elif tool == Tool.ADD_POINT:
            result = self._ask_name_and_color("point")
            if result is None:
                return
            name, color, _lw, _ls, _opts = result
            self._push_undo()
            obj = DiagramObject(
                kind="point", name=name, color=color,
                points=[[img_pt.x, img_pt.y]],
            )
            self.objects.append(obj)
            self.objects_changed.emit()
            self.update()

        elif tool in _POINT_CONTOUR_TOOLS:
            self._finish_point_contour(_POINT_CONTOUR_TOOLS[tool], img_pt)

        elif tool == Tool.ADD_LINE:
            self._temp.append(img_pt)
            if len(self._temp) == 2:
                self._finish_distance()
            self.update()

        elif tool == Tool.ADD_ANGLE:
            self._temp.append(img_pt)
            if len(self._temp) == 3:
                self._finish_angle()
            self.update()

        elif tool == Tool.ADD_ELLIPSE:
            self._temp.append(img_pt)
            if len(self._temp) == 2:
                self._finish_ellipse()
            self.update()

        elif tool == Tool.ADD_TEXTBOX:
            self._temp.append(img_pt)
            if len(self._temp) == 2:
                self._finish_textbox()
            self.update()

        elif tool in (Tool.ADD_ARROW, Tool.ADD_RECTANGLE, Tool.ADD_IMAGE):
            self._temp.append(img_pt)
            if len(self._temp) == 2:
                {Tool.ADD_ARROW: self._finish_arrow,
                 Tool.ADD_RECTANGLE: self._finish_rectangle,
                 Tool.ADD_IMAGE: self._finish_image}[tool]()
            self.update()

        elif tool in (Tool.ADD_ARC, Tool.ADD_CALLOUT):
            self._temp.append(img_pt)
            if len(self._temp) == 3:
                (self._finish_arc if tool == Tool.ADD_ARC else self._finish_callout)()
            self.update()

        elif tool in (Tool.ADD_POLYGON, Tool.ADD_POLYLINE) or tool in _POLYLINE_CONTOUR_TOOLS:
            self._temp.append(img_pt)
            self.update()

    def _right_click(self, screen_pos: QPointF):
        tool = self.current_tool

        if tool == Tool.PAN:
            self._show_pan_context_menu(screen_pos)
            return

        # Close polygon / finish polyline, or pop last temp point
        if tool == Tool.ADD_POLYGON and len(self._temp) >= 3:
            self._finish_polygon()
            return
        if tool == Tool.ADD_POLYLINE and len(self._temp) >= 2:
            self._finish_polyline()
            return
        if tool in _POLYLINE_CONTOUR_TOOLS and len(self._temp) >= 2:
            self._finish_polyline_contour(_POLYLINE_CONTOUR_TOOLS[tool])
            return
        if self._temp:
            self._temp.pop()
            self.update()

    # ------------------------------------------------------------------
    # Zoom rect
    # ------------------------------------------------------------------

    def _finish_zoom_rect(self, end_screen: QPointF):
        if self._zoom_rect_start is None:
            return
        start = self._zoom_rect_start
        self._zoom_rect_start = None

        rect = QRectF(start, end_screen).normalized()
        if rect.width() < 4 or rect.height() < 4:
            self.update()
            return

        # Convert rect corners to image coords
        img_tl = self._screen_to_img(rect.topLeft())
        img_br = self._screen_to_img(rect.bottomRight())
        img_w  = abs(img_br.x() - img_tl.x())
        img_h  = abs(img_br.y() - img_tl.y())
        if img_w < 1 or img_h < 1:
            self.update()
            return

        # Zoom so the rect fills 95% of the canvas (the area below the tab bar)
        vw = self._canvas_width() or 800
        vh = self._canvas_height() or 600
        new_zoom = min(vw / img_w, vh / img_h) * 0.95
        new_zoom = max(0.05, min(20.0, new_zoom))

        # Pan so rect centre is at viewport centre
        cx_img = (img_tl.x() + img_br.x()) / 2
        cy_img = (img_tl.y() + img_br.y()) / 2
        self._zoom = new_zoom
        self._pan  = QPointF(cx_img, cy_img)
        self.zoom_changed.emit(self._zoom)
        self.update()

    # ------------------------------------------------------------------
    # Box select (SELECT tool)
    # ------------------------------------------------------------------

    def _finish_box_select(self, end_screen: QPointF):
        if self._box_sel_start is None:
            return
        start = self._box_sel_start
        self._box_sel_start = None

        rect_screen = QRectF(start, end_screen).normalized()
        # If the user merely clicked (no real drag), clear selection
        if rect_screen.width() < _DRAG_THRESH and rect_screen.height() < _DRAG_THRESH:
            if not self._box_sel_additive:
                self._selection = set()
                self.selection_changed.emit([])
            self._box_sel_base = set()
            self.update()
            return

        # Build the image-space rect for vertex containment test
        img_tl = self._screen_to_img(rect_screen.topLeft())
        img_br = self._screen_to_img(rect_screen.bottomRight())
        x_min, x_max = sorted((img_tl.x(), img_br.x()))
        y_min, y_max = sorted((img_tl.y(), img_br.y()))

        picked: set = set()
        for i, obj in enumerate(self.objects):
            if obj.hidden:
                continue
            for px, py in obj.points:
                if x_min <= px <= x_max and y_min <= py <= y_max:
                    picked.add(i)
                    break

        if self._box_sel_additive:
            new_sel = set(self._box_sel_base) | picked
        else:
            new_sel = picked

        self._selection = new_sel
        self._box_sel_base = set()
        self.selection_changed.emit(sorted(self._selection))
        self.update()

    # ------------------------------------------------------------------
    # PAN-mode context menu
    # ------------------------------------------------------------------

    def _show_pan_context_menu(self, screen_pos: QPointF):
        # --- vertex hit on a selected object? → delete-vertex or insert-vertex menu
        vtx_obj, vtx_idx = self._hit_selected_vertex(screen_pos)
        if vtx_obj >= 0:
            obj = self.objects[vtx_obj]
            min_verts = 3 if obj.kind == "polygon" else 2
            # Only a vertex list can lose a point; a box's corners or a
            # callout's leader cannot.
            if obj.kind in ("polygon", "polyline", *POLYLINE_CONTOUR_KINDS) \
                    and len(obj.points) > min_verts:
                menu = QMenu(self)
                menu.addAction(icons.action_icon("delete-vertex"), "Delete Vertex", lambda: self._delete_vertex(vtx_obj, vtx_idx))
                menu.exec(self.mapToGlobal(screen_pos.toPoint()))
            return

        # --- edge hit on a selected area or polyline? → insert vertex
        edge_obj, edge_idx, insert_pt = self._hit_selected_edge(screen_pos)
        if edge_obj >= 0:
            menu = QMenu(self)
            menu.addAction(icons.action_icon("insert-vertex"), "Insert Vertex Here",
                           lambda: self._insert_vertex(edge_obj, edge_idx, insert_pt))
            menu.exec(self.mapToGlobal(screen_pos.toPoint()))
            return

        # --- regular object / empty context menu
        hit = self._hit_object(screen_pos)
        if hit >= 0 and hit not in self._selection:
            self._selection = {hit}
            self.selection_changed.emit(sorted(self._selection))
            self.update()

        menu = QMenu(self)
        sel  = sorted(self._selection)

        if len(sel) == 1:
            menu.addAction(icons.action_icon("properties"), "Properties", self.properties_requested.emit)
            menu.addAction(icons.action_icon("copy-coordinates"), "Copy Coordinates", lambda: self._copy_coordinates(sel[0]))
            menu.addSeparator()

        cut_a   = menu.addAction(icons.action_icon("cut"), "Cut", self.cut_selection)
        copy_a  = menu.addAction(icons.action_icon("copy"), "Copy", self.copy_selection)
        paste_a = menu.addAction(icons.action_icon("paste"), "Paste", lambda: self.paste(screen_pos))
        dup_a   = menu.addAction(icons.action_icon("duplicate"), "Duplicate", lambda: self.duplicate_selection())
        cut_a.setEnabled(bool(sel))
        copy_a.setEnabled(bool(sel))
        paste_a.setEnabled(bool(self._clipboard))
        dup_a.setEnabled(bool(sel))

        if sel:
            menu.addSeparator()
            self.add_format_actions(menu, sel)
            menu.addSeparator()
            self.add_lock_actions(menu, sel)
            self.add_legend_actions(menu, sel)
            menu.addAction(icons.action_icon("hide"), "Hide", lambda: self.set_hidden(sel, True))
            menu.addAction(icons.action_icon("delete"), "Delete", self.delete_requested.emit)

        img_pt = self._screen_to_img(screen_pos)
        wx, wy = self.img_to_world(img_pt)
        menu.addSeparator()
        menu.addAction(
            icons.action_icon("copy-cursor"),
            f"Copy Cursor Coordinates  ({wx:.6g}, {wy:.6g})",
            lambda: QApplication.clipboard().setText(f"{wx:.6g}\t{wy:.6g}"),
        )

        menu.exec(self.mapToGlobal(screen_pos.toPoint()))

    def _copy_coordinates(self, idx: int):
        obj = self.objects[idx]
        lines = ["x\ty"] + [
            "{:.6g}\t{:.6g}".format(*self.img_to_world(QPointF(x, y)))
            for x, y in obj.points
        ]
        QApplication.clipboard().setText("\n".join(lines))

    # ------------------------------------------------------------------
    # Vertex operations (delete / insert)
    # ------------------------------------------------------------------

    def _delete_vertex(self, obj_idx: int, vtx_idx: int):
        obj = self.objects[obj_idx]
        min_verts = 3 if obj.kind == "polygon" else 2
        if len(obj.points) <= min_verts:
            return
        self._push_undo()
        del obj.points[vtx_idx]
        self._recalculate_object(obj)
        self.objects_changed.emit()
        self.update()

    def _insert_vertex(self, obj_idx: int, edge_idx: int, img_pt: QPointF):
        obj = self.objects[obj_idx]
        self._push_undo()
        obj.points.insert(edge_idx + 1, [img_pt.x(), img_pt.y()])
        self._recalculate_object(obj)
        self.objects_changed.emit()
        self.update()

    # ------------------------------------------------------------------
    # Editing from the properties panel, and hiding
    # ------------------------------------------------------------------

    def world_points(self, idx: int) -> List[Tuple[float, float]]:
        """Object `idx`'s points in world coordinates."""
        return [self.img_to_world(QPointF(*p)) for p in self.objects[idx].points]

    def update_object(self, idx: int, fields: dict) -> bool:
        """Set DiagramObject `fields` on object `idx` as one undoable step;
        "world_points" sets its points from world coordinates. Fields that
        already hold the given value are skipped. True if anything changed."""
        obj = self.objects[idx]
        fields = dict(fields)
        if "world_points" in fields:
            fields["points"] = [list(self._world_to_img(wx, wy).toTuple())
                                for wx, wy in fields.pop("world_points")]
        changed = {k: v for k, v in fields.items() if getattr(obj, k) != v}
        if not changed:
            return False
        self._push_undo()
        for key, value in changed.items():
            setattr(obj, key, value)
        if "levels" in changed:
            self._unify_contour_styles(first=[obj])
        if obj.kind != "point" and not obj.is_contour:
            self._recalculate_object(obj)
        self.objects_changed.emit()
        self.update()
        return True

    def set_hidden(self, indices, hidden: bool) -> None:
        """Hide or show objects `indices` as one undoable step. A hidden
        object stays in the list but is not drawn, hit or snapped to."""
        targets = [i for i in indices if self.objects[i].hidden != hidden]
        if not targets:
            return
        self._push_undo()
        for i in targets:
            self.objects[i].hidden = hidden
        self.objects_changed.emit()
        self.update()

    def set_locked(self, indices, locked: bool) -> None:
        """Lock or unlock objects `indices` as one undoable step. A locked
        object cannot be moved or resized."""
        targets = [i for i in indices if self.objects[i].locked != locked]
        if not targets:
            return
        self._push_undo()
        for i in targets:
            self.objects[i].locked = locked
        self.objects_changed.emit()
        self.update()

    def set_in_legend(self, indices, on: bool) -> None:
        """Show objects `indices` in the page's legend, or take them out, as
        one undoable step."""
        targets = [i for i in indices if self.objects[i].kind in legend.SWATCH
                   and self.objects[i].in_legend != on]
        if not targets:
            return
        self._push_undo()
        for i in targets:
            self.objects[i].in_legend = on
        self.objects_changed.emit()
        self.update()

    def add_legend_actions(self, menu: QMenu, sel: list) -> None:
        """Show in legend and Remove from legend entries for objects `sel`,
        as they apply."""
        able = [i for i in sel if self.objects[i].kind in legend.SWATCH]
        if any(not self.objects[i].in_legend for i in able):
            menu.addAction(icons.action_icon("legend"), "Show in legend",
                           lambda: self.set_in_legend(able, True))
        if any(self.objects[i].in_legend for i in able):
            menu.addAction(icons.action_icon("legend"), "Remove from legend",
                           lambda: self.set_in_legend(able, False))

    def add_lock_actions(self, menu: QMenu, sel: list) -> None:
        """Lock and Unlock entries for objects `sel`, as they apply."""
        if any(not self.objects[i].locked for i in sel):
            menu.addAction(icons.action_icon("lock"), "Lock", lambda: self.set_locked(sel, True))
        if any(self.objects[i].locked for i in sel):
            menu.addAction(icons.action_icon("unlock"), "Unlock", lambda: self.set_locked(sel, False))

    # ------------------------------------------------------------------
    # Format painter
    # ------------------------------------------------------------------

    def copy_format(self, idx: int) -> None:
        """Remember object `idx`'s format for paste_format."""
        self._format_source = deepcopy(self.objects[idx])

    def paste_format(self, indices) -> None:
        """Give objects `indices` the copied format, as one undoable step.
        Contours keep their own: their colours belong to their levels."""
        src = self._format_source
        if src is None:
            return
        changes = []
        for i in indices:
            obj = self.objects[i]
            if obj.is_contour:
                continue
            fmt = {k: v for k, v in src.format_for(obj.kind).items() if getattr(obj, k) != v}
            if fmt:
                changes.append((obj, fmt))
        if not changes:
            return
        self._push_undo()
        for obj, fmt in changes:
            for key, value in fmt.items():
                setattr(obj, key, deepcopy(value))
        self.objects_changed.emit()
        self.update()

    def add_format_actions(self, menu: QMenu, sel: list) -> None:
        """Copy format and Paste format entries for objects `sel`."""
        menu.addAction(icons.action_icon("copy-format"), "Copy format", lambda: self.copy_format(sel[0])).setEnabled(
            len(sel) == 1 and not self.objects[sel[0]].is_contour)
        menu.addAction(icons.action_icon("paste-format"), "Paste format", lambda: self.paste_format(sel)).setEnabled(
            self._format_source is not None)

    # ------------------------------------------------------------------
    # Inline text-box editing (double-click)
    # ------------------------------------------------------------------

    def _begin_inline_text_edit(self, idx: int):
        obj = self.objects[idx]
        if obj.kind not in ("textbox", "callout") or len(obj.points) < 2:
            return
        self._finish_inline_edit()   # close any prior editor first

        sp0 = self._img_to_screen(QPointF(*obj.points[0]))
        sp1 = self._img_to_screen(QPointF(*obj.points[1]))
        rect = QRectF(sp0, sp1).normalized().toRect()
        canvas = QRect(0, self._canvas_top(), self.width(), self._canvas_height())
        rect = rect.intersected(canvas)
        if rect.width() < 60:
            rect.setWidth(60)
        if rect.height() < 28:
            rect.setHeight(28)

        ed = _InlineTextEditor(self)
        ed.setPlainText(obj.text)
        ed.setFont(self._textbox_font(obj, ed.font()))
        # The editor shows the box's own colours, so what is typed looks like
        # what will be drawn. Set through the palette rather than a stylesheet:
        # theme.py is the only place in the app that calls setStyleSheet.
        palette = ed.palette()
        palette.setColor(QPalette.ColorRole.Text,
                         QColor(obj.font_color or T.MARK_TEXTBOX))
        palette.setColor(QPalette.ColorRole.Base,
                         QColor(obj.fill_color or T.CANVAS))
        ed.setPalette(palette)
        ed.setGeometry(rect)
        ed.committed.connect(self._apply_inline_text)
        ed.cancelled.connect(self._close_inline_editor)

        self._inline_editor = ed
        self._inline_obj_idx = idx
        ed.show()
        ed.setFocus(Qt.FocusReason.MouseFocusReason)
        ed.selectAll()
        self.update()

    def _apply_inline_text(self, text: str):
        idx = self._inline_obj_idx
        if 0 <= idx < len(self.objects) and self.objects[idx].kind in ("textbox", "callout"):
            obj = self.objects[idx]
            if text != obj.text:
                self._push_undo()
                obj.text = text
                self.objects_changed.emit()
        self._close_inline_editor()

    def _close_inline_editor(self):
        ed = self._inline_editor
        self._inline_editor = None
        self._inline_obj_idx = -1
        if ed is not None:
            try:
                ed.blockSignals(True)
            except RuntimeError:
                pass
            ed.deleteLater()
        self.update()

    def _finish_inline_edit(self):
        """Force-commit any active inline editor (before pan/zoom/tab switch)."""
        ed = self._inline_editor
        if ed is None:
            return
        if not ed._done:
            ed._done = True
            self._apply_inline_text(ed.toPlainText())
        else:
            self._close_inline_editor()

    # ------------------------------------------------------------------
    # Hit testing
    # ------------------------------------------------------------------

    def _hit_object(self, screen_pos: QPointF) -> int:
        if not self._show_objects:
            return -1
        for i in range(len(self.objects) - 1, -1, -1):
            if not self.objects[i].hidden and self._obj_hit(self.objects[i], screen_pos):
                return i
        return -1

    def _obj_hit(self, obj: DiagramObject, sp: QPointF) -> bool:
        if not obj.points:
            return False
        img = self._screen_to_img(sp)
        px, py = img.x(), img.y()

        if obj.kind in ("point", *POINT_CONTOUR_KINDS):
            spt = self._img_to_screen(QPointF(*obj.points[0]))
            return math.hypot(spt.x() - sp.x(), spt.y() - sp.y()) <= _HIT_R

        # Within reach of the line itself, however thick it is drawn.
        tol = _HIT_R + self._screen_width(self._width_img(obj)) / 2

        if obj.kind in ("distance", "arrow") and len(obj.points) == 2:
            s0 = self._img_to_screen(QPointF(*obj.points[0]))
            s1 = self._img_to_screen(QPointF(*obj.points[1]))
            return _dist_pt_to_seg(sp.x(), sp.y(), s0.x(), s0.y(), s1.x(), s1.y()) <= tol

        if obj.kind in ("rectangle", "image") and len(obj.points) >= 2:
            rect = self._screen_box(obj)
            if obj.kind == "image" or obj.fill_color:
                return rect.adjusted(-tol, -tol, tol, tol).contains(sp)
            outer = rect.adjusted(-tol, -tol, tol, tol)
            inner = rect.adjusted(tol, tol, -tol, -tol)
            return outer.contains(sp) and not inner.contains(sp)

        if obj.kind == "arc" and len(obj.points) >= 2:
            (ax, ay), (bx, by) = obj.points[:2]
            pts = [self._img_to_screen(QPointF(x, y)) for x, y in
                   arc_points((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)),
                              obj.start_angle, obj.end_angle, 90)]
            return any(_dist_pt_to_seg(sp.x(), sp.y(), a.x(), a.y(), b.x(), b.y()) <= tol
                       for a, b in zip(pts, pts[1:]))

        if obj.kind == "callout" and len(obj.points) >= 4:
            if self._screen_box(obj).adjusted(-_HIT_R, -_HIT_R, _HIT_R, _HIT_R).contains(sp):
                return True
            leader = [self._img_to_screen(QPointF(*p)) for p in callout_leader(obj.points)]
            return any(_dist_pt_to_seg(sp.x(), sp.y(), a.x(), a.y(), b.x(), b.y()) <= tol
                       for a, b in zip(leader, leader[1:]))

        if obj.kind == "angle" and len(obj.points) == 3:
            s = [self._img_to_screen(QPointF(*p)) for p in obj.points]
            d1 = _dist_pt_to_seg(sp.x(), sp.y(), s[0].x(), s[0].y(), s[1].x(), s[1].y())
            d2 = _dist_pt_to_seg(sp.x(), sp.y(), s[2].x(), s[2].y(), s[1].x(), s[1].y())
            return min(d1, d2) <= _HIT_R

        if obj.kind == "polygon" and len(obj.points) >= 3:
            if _point_in_polygon(px, py, obj.points):
                return True
            n = len(obj.points)
            for j in range(n):
                sa = self._img_to_screen(QPointF(*obj.points[j]))
                sb = self._img_to_screen(QPointF(*obj.points[(j + 1) % n]))
                if _dist_pt_to_seg(sp.x(), sp.y(), sa.x(), sa.y(), sb.x(), sb.y()) <= tol:
                    return True

        if obj.kind in ("polyline", *POLYLINE_CONTOUR_KINDS) and len(obj.points) >= 2:
            n = len(obj.points)
            for j in range(n - 1):
                sa = self._img_to_screen(QPointF(*obj.points[j]))
                sb = self._img_to_screen(QPointF(*obj.points[j + 1]))
                if _dist_pt_to_seg(sp.x(), sp.y(), sa.x(), sa.y(), sb.x(), sb.y()) <= tol:
                    return True

        if obj.kind in ("ellipse", "textbox") and len(obj.points) >= 2:
            s0 = self._img_to_screen(QPointF(*obj.points[0]))
            s1 = self._img_to_screen(QPointF(*obj.points[1]))
            rect = QRectF(s0, s1).normalized()
            if obj.kind == "textbox":
                return rect.adjusted(-_HIT_R, -_HIT_R, _HIT_R, _HIT_R).contains(sp)
            # ellipse: inside the ellipse, or near its bounding-box outline
            cx, cy = rect.center().x(), rect.center().y()
            rx = max(rect.width() / 2.0, 1e-6)
            ry = max(rect.height() / 2.0, 1e-6)
            if ((sp.x() - cx) / rx) ** 2 + ((sp.y() - cy) / ry) ** 2 <= 1.0:
                return True
            margin = rect.adjusted(-_HIT_R, -_HIT_R, _HIT_R, _HIT_R)
            inner = rect.adjusted(_HIT_R, _HIT_R, -_HIT_R, -_HIT_R)
            if margin.contains(sp) and not inner.contains(sp):
                return True

        return False

    def _hit_selected_vertex(self, screen_pos: QPointF) -> Tuple[int, int]:
        """Return (obj_idx, vtx_idx) for the first vertex handle hit among selected non-point objects."""
        if not self._show_objects:
            return -1, -1
        for i in self._selection:
            obj = self.objects[i]
            if obj.kind in ("point", *POINT_CONTOUR_KINDS) or obj.hidden or obj.locked:
                continue
            for vi, (vx, vy) in enumerate(obj.points):
                sp = self._img_to_screen(QPointF(vx, vy))
                if math.hypot(sp.x() - screen_pos.x(), sp.y() - screen_pos.y()) <= _HIT_R:
                    return i, vi
        return -1, -1

    def _hit_selected_edge(self, screen_pos: QPointF) -> Tuple[int, int, QPointF]:
        """Return (obj_idx, edge_start_idx, img_insert_pt) for first edge hit among selected polygon/polyline objects."""
        for i in self._selection:
            obj = self.objects[i]
            if (obj.kind not in ("polygon", "polyline", *POLYLINE_CONTOUR_KINDS) or obj.hidden
                    or obj.locked):
                continue
            n = len(obj.points)
            segs = range(n) if obj.kind == "polygon" else range(n - 1)
            for j in segs:
                sa = self._img_to_screen(QPointF(*obj.points[j]))
                sb = self._img_to_screen(QPointF(*obj.points[(j + 1) % n]))
                d = _dist_pt_to_seg(screen_pos.x(), screen_pos.y(),
                                    sa.x(), sa.y(), sb.x(), sb.y())
                if d <= _HIT_R:
                    img_sp = _seg_insert_point(screen_pos, sa, sb)
                    return i, j, self._screen_to_img(img_sp)
        return -1, -1, QPointF()

    # ------------------------------------------------------------------
    # Vertex drag (PAN mode, on selected objects)
    # ------------------------------------------------------------------

    def _begin_vtx_drag(self, obj_idx: int, vtx_idx: int, screen_pos: QPointF):
        obj = self.objects[obj_idx]
        self._vtx_drag_snap      = self._snapshot()
        self._vtx_drag_start_pts = [list(p) for p in obj.points]
        self._vtx_drag_obj       = obj_idx
        self._vtx_drag_vtx       = vtx_idx
        self._vtx_drag_active    = True
        self._vtx_drag_start_img = self._screen_to_img(screen_pos)
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _cancel_vtx_drag(self):
        if self._vtx_drag_active and self._vtx_drag_start_pts and self._vtx_drag_obj >= 0:
            obj = self.objects[self._vtx_drag_obj]
            obj.points = [list(p) for p in self._vtx_drag_start_pts]
            self._recalculate_object(obj)
        self._vtx_drag_active = False
        self._vtx_drag_obj    = -1
        self._vtx_drag_vtx    = -1
        self._vtx_drag_start_pts = []
        self._update_cursor_for_pos()
        self.update()

    # ------------------------------------------------------------------
    # Measurement recalculation
    # ------------------------------------------------------------------

    def _recalculate_object(self, obj: DiagramObject, scale_info: Optional[ScaleInfo] = None):
        si = scale_info if scale_info is not None else self.scale_info
        pts = obj.points
        sf  = si.scale_factor
        unit = si.unit
        if ((obj.kind == "distance" and len(pts) == 2)
                or (obj.kind == "polyline" and len(pts) >= 2)):
            length = measure.polyline_length(pts, sf)
            obj.value = length
            obj.unit = unit
            obj.measures = {"length": length}
        elif obj.kind == "angle" and len(pts) == 3:
            angle = measure.angle_deg(*pts)
            obj.value = angle
            obj.unit = "°"
            obj.measures = {"angle": angle}
        elif obj.kind == "polygon" and len(pts) >= 3:
            area, perimeter = measure.polygon_area_perimeter(pts, sf)
            obj.value = area
            obj.unit = unit
            obj.measures = {"area": area, "perimeter": perimeter}
        elif obj.kind == "ellipse" and len(pts) == 2:
            obj.measures = measure.ellipse_measures(pts[0], pts[1], sf)
            obj.value = obj.measures["circumference"]
            obj.unit = unit

    def _recalculate_all(self):
        for obj in self.objects:
            if obj.kind != "point":
                self._recalculate_object(obj)

    # ------------------------------------------------------------------
    # Live measure status
    # ------------------------------------------------------------------

    def _emit_live_measure(self):
        measure_tools = {
            Tool.ADD_LINE, Tool.ADD_ANGLE, Tool.ADD_POLYGON, Tool.ADD_POLYLINE,
            Tool.ADD_ELLIPSE, Tool.SET_SCALE_DISTANCE, Tool.SET_SCALE_COORDS,
        }
        if not self._temp or self.current_tool not in measure_tools or self._mouse_img is None:
            self.live_measure.emit("")
            return

        tool = self.current_tool
        cur  = self._apply_snap(self._mouse_img)
        sf   = self.scale_info.scale_factor
        unit = self.scale_info.unit
        # The placed points plus the one under the cursor.
        pts = [(p.x, p.y) for p in self._temp] + [(cur.x(), cur.y())]
        last_seg = pts[-2:]

        if tool in (Tool.SET_SCALE_DISTANCE, Tool.SET_SCALE_COORDS):
            self.live_measure.emit(f"Dist: {measure.polyline_length(last_seg, 1.0):.1f} px")

        elif tool == Tool.ADD_LINE:
            self.live_measure.emit(f"Dist: {measure.format_sig(measure.polyline_length(last_seg, sf))} {unit}")

        elif tool == Tool.ADD_ANGLE:
            if len(self._temp) == 2:
                self.live_measure.emit(f"Angle: {measure.angle_deg(*pts):.2f}°")
            else:
                self.live_measure.emit(f"Dist: {measure.format_sig(measure.polyline_length(last_seg, sf))} {unit}")

        elif tool == Tool.ADD_POLYGON:
            if len(self._temp) >= 2:
                area, perim = measure.polygon_area_perimeter(pts, sf)
                self.live_measure.emit(
                    f"Area: {measure.format_sig(area)} {unit}²  ·  "
                    f"Perimeter: {measure.format_sig(perim)} {unit}"
                )
            else:
                self.live_measure.emit(f"Dist: {measure.format_sig(measure.polyline_length(last_seg, sf))} {unit}")

        elif tool == Tool.ADD_POLYLINE:
            self.live_measure.emit(f"Length: {measure.format_sig(measure.polyline_length(pts, sf))} {unit}")

        elif tool == Tool.ADD_ELLIPSE:
            m = measure.ellipse_measures(pts[-2], pts[-1], sf)
            self.live_measure.emit(
                f"Circumference: {measure.format_sig(m['circumference'])} {unit}  ·  "
                f"Area: {measure.format_sig(m['area'])} {unit}²"
            )

    # ------------------------------------------------------------------
    # Finish helpers
    # ------------------------------------------------------------------

    def _finish_scale(self):
        pixel_dist = self._temp[0].distance_to(self._temp[1])
        tool = self.current_tool

        if tool == Tool.SET_SCALE_DISTANCE:
            dlg = ScaleDistanceDialog(self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                real_dist, unit = dlg.values()
                self._push_undo()
                self.scale_info = ScaleInfo(pixel_dist, real_dist, unit)
                self.check_point = {}
                self._recalculate_all()
                self.scale_set.emit(self.scale_info)
                self.objects_changed.emit()

        elif tool == Tool.SET_SCALE_COORDS:
            dlg = ScaleCoordsDialog(self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                (x1, y1, x2, y2), unit = dlg.values()
                p1, p2 = self._temp[0], self._temp[1]
                try:
                    pixel_dist, real_dist, rotation = calibration.from_two_points(
                        (p1.x, p1.y), (p2.x, p2.y), (x1, y1), (x2, y2))
                except ValueError as e:
                    QMessageBox.warning(self, "Calibrate", str(e))
                    self._temp.clear()
                    self.update()
                    return
                self._push_undo()
                self.scale_info = ScaleInfo(pixel_dist, real_dist, unit)
                self.origin = Point(p1.x, p1.y)
                self._origin_world = (x1, y1)
                self.rotation_deg = rotation
                self.check_point = {}
                self._recalculate_all()
                self.scale_set.emit(self.scale_info)
                self.origin_set.emit(self.origin)
                self.objects_changed.emit()
                if dlg.wants_check():
                    self._check_pending = True
                    self.window().set_status(
                        "Calibrated. Click a third point of known coordinates to check it.")

        self._temp.clear()
        self.update()

    def _finish_check_point(self, img_pt: Point):
        """Record a check point against the page's calibration and report
        how far its known coordinates are from where the calibration puts it."""
        self._check_pending = False
        dlg = SetOriginDialog(self, "Check point coordinates", "Check")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._push_undo()
        self.check_point = {"image": [img_pt.x, img_pt.y], "world": list(dlg.values())}
        err, pct = self.check_point_error()
        unit = self.scale_info.unit
        self.scale_set.emit(self.scale_info)
        QMessageBox.information(
            self, "Calibration check",
            f"The check point is {measure.format_sig(err)} {unit} from its known "
            f"coordinates: {measure.format_sig(pct, 2)} % of the "
            f"{measure.format_sig(self.scale_info.real_distance)} {unit} "
            "between the calibration points.")
        self.update()

    def _default_object_name(self, kind: str) -> str:
        prefix = {
            "point": "P", "distance": "L", "angle": "A",
            "polygon": "Poly", "polyline": "PL", "ellipse": "E", "textbox": "Text",
            "polyline_contour": "PLC", "point_contour": "PtC",
            "polyline_risk_contour": "PLRC", "point_risk_contour": "PtRC", "arrow": "Arrow",
            "rectangle": "Rect", "arc": "Arc", "callout": "Callout", "image": "Image",
        }.get(kind, kind.capitalize())
        count = sum(1 for o in self.objects if o.kind == kind) + 1
        return f"{prefix}{count}"

    def _ask_name_and_color(self, kind: str) -> Optional[Tuple[str, str, float, str, dict]]:
        """(name, colour, line width, line style, markup options) for a new
        object, or None if cancelled."""
        default_color = _KIND_COLOR.get(kind, _LABEL_COLOR).name()
        dlg = NameDialog(kind, self._default_object_name(kind), default_color, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self._temp.clear()
            self.update()
            return None
        return dlg.label(), dlg.color(), dlg.line_width(), dlg.line_style(), dlg.options()

    @staticmethod
    def _apply_options(obj: DiagramObject, options: dict):
        """Set the markup options a dialog returned (DiagramObject fields)."""
        for key, value in options.items():
            setattr(obj, key, value)

    def _finish_shape(self, kind: str, points: list, **fields):
        """Ask for the new object's label and style, then add it."""
        result = self._ask_name_and_color(kind)
        if result is None:
            return
        name, color, lw, ls, options = result
        obj = DiagramObject(
            kind=kind, name=name, color=color, line_width=lw, line_style=ls,
            points=points, unit=self.scale_info.unit, **fields,
        )
        self._apply_options(obj, options)
        self._recalculate_object(obj)
        self._push_undo()
        self.objects.append(obj)
        self.objects_changed.emit()
        self._temp.clear()
        self.update()

    def _ask_contour_levels(self, kind: str):
        """Open the levels dialog (the criteria dialog, for a risk contour)
        for a freshly-placed contour, whose points are in self._temp.
        Returns (name, levels, other DiagramObject fields) or None if
        cancelled."""
        kind_label = {
            "polyline_contour": "Polyline Contour", "point_contour": "Point Contour",
            "polyline_risk_contour": "Polyline Risk Contour",
            "point_risk_contour": "Point Risk Contour",
        }[kind]
        if kind in risk.RISK_KINDS:
            length = None
            if kind == "polyline_risk_contour":
                length = risk.line_length([(p.x, p.y) for p in self._temp])                     * self.scale_info.scale_factor
            dlg = RiskLevelsDialog(
                kind_label, self.scale_info.unit, self._default_object_name(kind),
                length, self)
        else:
            dlg = ContourLevelsDialog(
                kind_label, self.scale_info.unit, self._default_object_name(kind),
                None, self,
            )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self._temp.clear()
            self.update()
            return None
        name, levels = dlg.values()
        fields = {"spread": dlg.spread()} if kind == "polyline_risk_contour" else {}
        return name, levels, fields

    def _temp_points(self) -> list:
        return [[p.x, p.y] for p in self._temp]

    def _finish_distance(self):
        self._finish_shape("distance", self._temp_points())

    def _finish_angle(self):
        self._finish_shape("angle", self._temp_points())

    def _finish_polygon(self):
        self._finish_shape("polygon", self._temp_points())

    def _finish_polyline(self):
        self._finish_shape("polyline", self._temp_points())

    def _finish_ellipse(self):
        self._finish_shape("ellipse", self._temp_points())

    def _finish_arrow(self):
        self._finish_shape("arrow", self._temp_points(), line_ends=["None", "ClosedArrow"])

    def _finish_rectangle(self):
        self._finish_shape("rectangle", self._temp_points())

    def _finish_arc(self):
        arc = _arc_through(*self._temp_points())
        if arc is None:
            self.window().set_status("No arc passes through three points in a line")
            self._temp.clear()
            self.update()
            return
        box, start, end = arc
        self._finish_shape("arc", box, start_angle=start, end_angle=end)

    def _add_object(self, obj: DiagramObject):
        self._push_undo()
        self.objects.append(obj)
        self.objects_changed.emit()
        self._temp.clear()
        self.update()

    def _finish_textbox(self):
        p0, p1 = self._temp[0], self._temp[1]
        dlg = TextBoxDialog(name=self._default_object_name("textbox"), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self._temp.clear()
            self.update()
            return
        self._add_object(DiagramObject(kind="textbox", points=[[p0.x, p0.y], [p1.x, p1.y]],
                                       **textbox_fields(dlg.values())))

    def _callout_knee(self, tip, corner, other, landing: float) -> tuple:
        """(tip, knee, end) for a callout whose box spans `corner`-`other`:
        the leader leaves the side nearest the tip, straight out for
        `landing` (in the units of the points given, here or in image px),
        then turns to the tip."""
        pts = [[corner.x(), corner.y()], [other.x(), other.y()],
               [tip.x(), tip.y()], [tip.x(), tip.y()]]
        _, _, end = callout_leader(pts)
        x0, x1 = sorted((corner.x(), other.x()))
        y0, y1 = sorted((corner.y(), other.y()))
        normal = {x0: (-1, 0), x1: (1, 0)}.get(end[0]) if end[0] in (x0, x1) else None
        if normal is None or end[1] in (y0, y1) and abs(tip.y() - end[1]) > abs(tip.x() - end[0]):
            normal = (0, -1) if end[1] == y0 else (0, 1)
        reach = math.hypot(tip.x() - end[0], tip.y() - end[1])
        step = min(landing, reach / 2)
        knee = [end[0] + normal[0] * step, end[1] + normal[1] * step]
        return [tip.x(), tip.y()], knee, end

    def _finish_callout(self):
        tip, c0, c1 = (QPointF(p.x, p.y) for p in self._temp)
        _, knee, _ = self._callout_knee(tip, c0, c1, _CALLOUT_LANDING_PT * self._pdf_dpi / 72.0)
        dlg = TextBoxDialog(name=self._default_object_name("callout"),
                            line_color=T.MARK_MARKUP, font_color=T.MARK_MARKUP,
                            callout_end="OpenArrow", parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self._temp.clear()
            self.update()
            return
        v = dlg.values()
        self._add_object(DiagramObject(
            kind="callout",
            points=[[c0.x(), c0.y()], [c1.x(), c1.y()], [tip.x(), tip.y()], knee],
            **textbox_fields(v)))

    def _finish_image(self):
        p0, p1 = self._temp[0], self._temp[1]
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose an image", "",
            "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.svg)")
        if not path:
            self._temp.clear()
            self.update()
            return
        data = Path(path).read_bytes()
        pic = _decode_picture(data)
        size = _picture_size(pic) if pic is not None else None
        if size is None:
            QMessageBox.warning(self, "Add image", f"Could not read an image from:\n{path}")
            self._temp.clear()
            self.update()
            return
        # Keep the picture's proportions, inside the box drawn from the first click.
        dx, dy = p1.x - p0.x, p1.y - p0.y
        img_w, img_h = size
        aspect = img_w / img_h
        w, h = abs(dx), abs(dy)
        if h == 0 or (w and w / h < aspect):
            h = w / aspect
        else:
            w = h * aspect
        if w == 0 or h == 0:
            w, h = img_w, img_h
        corner = [p0.x + math.copysign(w, dx or 1), p0.y + math.copysign(h, dy or 1)]
        self._add_object(DiagramObject(
            kind="image", name=self._default_object_name("image"),
            points=[[p0.x, p0.y], corner], border=False,
            image=base64.b64encode(data).decode("ascii")))

    def _contours_blocked(self) -> bool:
        """True, after telling the user why, if this page has no scale.
        Contour distances are real-world sizes: on a page in pixels a 50 m
        level would be drawn as a 50 px ring that looks like a real result."""
        if self.scale_info.is_calibrated:
            return False
        QMessageBox.information(
            self, "Contours need a scale",
            "This page has no scale, so contour distances cannot be drawn to size.\n\n"
            "Set the scale first with Scale – distance (S) or Scale – coordinates (C).")
        return True

    def _finish_polyline_contour(self, kind: str):
        pts = [[p.x, p.y] for p in self._temp]
        result = self._ask_contour_levels(kind)
        if result is None:
            return
        name, levels, fields = result
        obj = DiagramObject(
            kind=kind, name=name, points=pts,
            unit=self.scale_info.unit, levels=levels, **fields,
        )
        self._push_undo()
        self.objects.append(obj)
        self._unify_contour_styles(last=[obj])
        self.objects_changed.emit()
        self._temp.clear()
        self.update()

    def _finish_point_contour(self, kind: str, img_pt: Point):
        result = self._ask_contour_levels(kind)
        if result is None:
            return
        name, levels, fields = result
        obj = DiagramObject(
            kind=kind, name=name, points=[[img_pt.x, img_pt.y]],
            unit=self.scale_info.unit, levels=levels, **fields,
        )
        self._push_undo()
        self.objects.append(obj)
        self._unify_contour_styles(last=[obj])
        self.objects_changed.emit()
        self._temp.clear()
        self.update()

    # ------------------------------------------------------------------
    # Undo / Redo
    # ------------------------------------------------------------------

    def _snapshot(self) -> dict:
        return {
            "origin":       (self.origin.x, self.origin.y),
            "origin_world": self._origin_world,
            "rotation_deg": self.rotation_deg,
            "check_point":  deepcopy(self.check_point),
            "scale_info":   (self.scale_info.pixel_distance,
                             self.scale_info.real_distance,
                             self.scale_info.unit),
            "objects":      [deepcopy(o.to_dict()) for o in self.objects],
            "legends":      legend.legends_to_dict(self.legends),
        }

    def _record_undo(self, snap: dict):
        """Push `snap` onto the undo stack (capped at _MAX_UNDO) and clear redo."""
        stack = self._undo_stack
        stack.append(snap)
        if len(stack) > _MAX_UNDO:
            del stack[:len(stack) - _MAX_UNDO]
        self._redo_stack.clear()

    def _push_undo(self):
        self._record_undo(self._snapshot())

    def _restore(self, snap: dict):
        self.origin        = Point(*snap["origin"])
        self._origin_world = snap.get("origin_world", (0.0, 0.0))
        self.rotation_deg  = snap.get("rotation_deg", 0.0)
        self.check_point   = snap.get("check_point", {})
        self.scale_info    = ScaleInfo(*snap["scale_info"])
        self.objects       = [DiagramObject.from_dict(d) for d in snap["objects"]]
        if self._page is not None:
            self._page.legends = legend.legends_from_dict(snap.get("legends"))
        self._unify_contour_styles(first=self.objects)
        self._temp.clear()
        self._selection.clear()
        self.state_restored.emit()
        self.update()

    def undo(self):
        if not self._undo_stack:
            return
        self._redo_stack.append(self._snapshot())
        self._restore(self._undo_stack.pop())

    def redo(self):
        if not self._redo_stack:
            return
        self._undo_stack.append(self._snapshot())
        self._restore(self._redo_stack.pop())

    # ------------------------------------------------------------------
    # Saving
    # ------------------------------------------------------------------

    @staticmethod
    def _page_state_has_data(ps: PageState) -> bool:
        """True if a page carries any annotation / scale / origin / legend state
        worth preserving (i.e. it differs from a pristine page)."""
        if ps.objects:
            return True
        if ps.origin_world != (0.0, 0.0) or ps.rotation_deg != 0.0 or ps.check_point:
            return True
        if ps.origin.x != 0.0 or ps.origin.y != 0.0:
            return True
        si = ps.scale_info
        if si.unit != "px" or si.pixel_distance != 1.0 or si.real_distance != 1.0:
            return True
        if ps.legends != legend.default_legends() or not ps.legend_visible:
            return True
        return False

    @classmethod
    def _pages_dict(cls, tab: DocumentTab) -> dict:
        """Every page of `tab` that holds state, and the document's risk line
        width, for telling whether it has changed since it was opened or
        saved."""
        out = {
            str(idx): cls._page_state_to_dict(ps)
            for idx, ps in sorted(tab.pages.items())
            if cls._page_state_has_data(ps)
        }
        out["risk_line_width"] = tab.risk_line_width
        out["risk_ramp"] = list(tab.risk_ramp)
        return out

    @classmethod
    def _tab_modified(cls, tab: DocumentTab) -> bool:
        """True if the tab holds changes not yet saved into its PDF."""
        return tab.structure_changed or cls._pages_dict(tab) != tab.baseline

    def tab_is_modified(self, idx: int) -> bool:
        if 0 <= idx < len(self._tabs):
            return self._tab_modified(self._tabs[idx])
        return False

    def mark_current_tab_saved(self, path: str):
        """Record that the active document was just saved to the PDF `path`:
        it saves there from now on, and has no unsaved changes."""
        tab = self._active
        if tab is None:
            return
        tab.file_path = path
        tab.suggested_path = ""
        tab.baseline = self._pages_dict(tab)
        tab.structure_changed = False
        self.refresh_tab_label(self._active_idx)

    @staticmethod
    def _page_state_to_dict(ps: PageState) -> dict:
        return {
            "scale_info":     ps.scale_info.to_dict(),
            "origin":         ps.origin.to_dict(),
            "origin_world":   list(ps.origin_world),
            "rotation_deg":   ps.rotation_deg,
            "check_point":    ps.check_point,
            "objects":        [o.to_dict() for o in ps.objects],
            "legends":        legend.legends_to_dict(ps.legends),
            "legend_visible": ps.legend_visible,
        }

    def export_pages(self) -> List[PageMarkup]:
        """The active document's markup, one entry per page that holds any,
        for writing into a PDF. An open inline text edit is committed first."""
        self._finish_inline_edit()
        tab = self._active
        if tab is None:
            return []
        return [
            PageMarkup(idx, list(ps.objects), ps.scale_info, ps.origin,
                       tuple(ps.origin_world), deepcopy(ps.legends), ps.legend_visible,
                       ps.rotation_deg, ps.check_point, tab.risk_line_width,
                       tab.risk_ramp)
            for idx, ps in sorted(tab.pages.items())
            if self._page_state_has_data(ps)
        ]

    def current_tab_dpi(self) -> int:
        """Image pixels per inch of the active page: the PDF render resolution,
        and the resolution an image is laid onto a PDF page at."""
        return self._pdf_dpi

    def current_document(self):
        """The active document's PDF (fitz.Document), or None."""
        return self._pdf_doc if self._active is not None else None

    def show_search_hit(self, page: int, rect: tuple) -> None:
        """Mark the text found at `rect` (image px) on `page`, and bring it
        to the middle of the view at the current zoom."""
        if self._active is None:
            return
        self.go_to_page(page)
        x0, y0, x1, y1 = rect
        self._search_hit = (self._active, page, rect)
        self._pan = QPointF((x0 + x1) / 2, (y0 + y1) / 2)
        self.update()

    def clear_search_hit(self) -> None:
        if self._search_hit is not None:
            self._search_hit = None
            self.update()

    def export_style(self) -> ExportStyle:
        """The theme colours and label font the canvas draws with."""
        return ExportStyle(
            kind_colors={k: c.name() for k, c in _KIND_COLOR.items()},
            contour_color=T.contour(0),
            guide_color=_SKELETON_COLOR.name(),
            text_color=T.MARK_TEXTBOX,
            label_family=self.font().family(),
            label_px=float(QFontInfo(self.font()).pixelSize()),
            legend_ink=T.INK,
            legend_bg=T.CANVAS,
            legend_border=T.ink_hex(T.SURFACE_BORDER_STRONG),
            risk_ramp=T.RISK_RAMP,
        )
