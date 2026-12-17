"""
The application's single icon family.

One set, one stroke weight, one size. The glyphs are Lucide geometry drawn on
Lucide's native 24 px grid and rendered down to the 16 px icon token, with the
stroke widened to 2.25 so it lands at exactly 1.5 px once scaled.

Icons are tinted from the ink ladder rather than shipped as coloured assets,
so a new rung in ``theme.py`` reaches them without touching artwork. A toolbar
icon is neutral: the measurement colours belong to the marks on the canvas,
not to the buttons that place them. No icon here is the sole carrier of its
meaning - every one has a tooltip naming the tool and its shortcut, and a
labelled twin in the Tools menu.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from ..core.constants import Tool
from .theme import Tokens

# Lucide paths on a 24x24 grid. Keep new entries in the same idiom: round
# caps and joins, geometric construction, no fills.
_GLYPHS = {
    # -- Navigation / view --------------------------------------------------
    "move": (
        '<path d="M12 2v20"/><path d="M2 12h20"/>'
        '<path d="m15 19-3 3-3-3"/><path d="m9 5 3-3 3 3"/>'
        '<path d="m19 9 3 3-3 3"/><path d="m5 9-3 3 3 3"/>'
    ),
    "pointer": (
        '<path d="M4.04 4.69a.5.5 0 0 1 .65-.65l16 6.5a.5.5 0 0 1-.06.95'
        'l-6.12 1.58a2 2 0 0 0-1.44 1.43l-1.58 6.13a.5.5 0 0 1-.95.06z"/>'
    ),
    "scan-search": (
        '<path d="M3 7V5a2 2 0 0 1 2-2h2"/>'
        '<path d="M17 3h2a2 2 0 0 1 2 2v2"/>'
        '<path d="M21 17v2a2 2 0 0 1-2 2h-2"/>'
        '<path d="M7 21H5a2 2 0 0 1-2-2v-2"/>'
        '<circle cx="11" cy="11" r="3"/><path d="m16 16-2.8-2.8"/>'
    ),

    # -- Setup --------------------------------------------------------------
    "crosshair": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M21 12h-4"/><path d="M7 12H3"/>'
        '<path d="M12 7V3"/><path d="M12 21v-4"/>'
    ),
    "ruler": (
        '<path d="M21.3 8.7 8.7 21.3a1 1 0 0 1-1.4 0l-4.6-4.6a1 1 0 0 1 0-1.4'
        'L15.3 2.7a1 1 0 0 1 1.4 0l4.6 4.6a1 1 0 0 1 0 1.4Z"/>'
        '<path d="m7.5 10.5 2 2"/><path d="m10.5 7.5 2 2"/>'
        '<path d="m13.5 4.5 2 2"/><path d="m4.5 13.5 2 2"/>'
    ),
    "axes": (
        '<path d="M4 21V3"/><path d="m1.5 5.5 2.5-3 2.5 3"/>'
        '<path d="M3 20h18"/><path d="m18.5 17.5 3 2.5-3 2.5"/>'
        '<circle cx="14" cy="10" r="2"/>'
    ),

    # -- Measurement objects ------------------------------------------------
    "circle-dot": (
        '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="1.5"/>'
    ),
    "segment": (
        '<circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="5" r="2.5"/>'
        '<path d="M7 17 17 7"/>'
    ),
    "angle": (
        '<path d="M3 20h18"/><path d="M3 20 17 6"/>'
        '<path d="M10 20a7 7 0 0 0-2.05-4.95"/>'
    ),
    "pentagon": (
        '<path d="M10.83 2.38a2 2 0 0 1 2.34 0l8 5.74a2 2 0 0 1 .73 2.25'
        'l-3.04 9.26a2 2 0 0 1-1.9 1.37H7.04a2 2 0 0 1-1.9-1.37L2.1 10.37'
        'a2 2 0 0 1 .73-2.25z"/>'
    ),
    "waypoints": (
        '<path d="m4 17 5-7 5 5 6-9"/>'
        '<circle cx="4" cy="17" r="1.75"/><circle cx="20" cy="6" r="1.75"/>'
    ),
    "ellipse": '<ellipse cx="12" cy="12" rx="9.5" ry="6.5"/>',
    "type": (
        '<path d="M12 4v16"/><path d="M4 7V5h16v2"/><path d="M9 20h6"/>'
    ),
    "message-square": (
        '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>'
    ),
    "arrow-up-right": '<path d="M7 7h10v10"/><path d="M7 17 17 7"/>',
    "square": '<rect x="3" y="5" width="18" height="14"/>',
    "arc": '<path d="M4 20A16 16 0 0 1 20 4"/>',
    "image": (
        '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/>'
        '<circle cx="9" cy="9" r="2"/>'
        '<path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>'
    ),
    "target": (
        '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/>'
        '<circle cx="12" cy="12" r="1.5"/>'
    ),
    "path-offset": (
        '<path d="m3 12 5-6 4 4 6.5-7"/><path d="m3 20 5-6 4 4 6.5-7"/>'
    ),
    # Risk contours: two sources whose reach overlaps, for risks that add.
    "targets-overlap": (
        '<circle cx="9" cy="12" r="6"/><circle cx="15" cy="12" r="6"/>'
        '<circle cx="9" cy="12" r="1"/><circle cx="15" cy="12" r="1"/>'
    ),
    "path-overlap": (
        '<path d="m2 17 4-5 3.5 3.5L14 10"/><circle cx="16" cy="9" r="6"/>'
        '<circle cx="16" cy="9" r="1"/>'
    ),

    # -- Grid and snapping ---------------------------------------------------
    # The snap glyphs share one motif: the square marker the canvas draws on
    # a snap target, sitting on what it snaps to.
    "grid": (
        '<rect width="18" height="18" x="3" y="3" rx="2"/>'
        '<path d="M3 9h18"/><path d="M3 15h18"/><path d="M9 3v18"/><path d="M15 3v18"/>'
    ),
    "snap-grid": (
        '<path d="M3 9h18"/><path d="M9 3v18"/><path d="M3 15h9"/><path d="M15 3v9"/>'
        '<rect x="12" y="12" width="6" height="6"/>'
    ),
    "snap-content": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<path d="M8 17h3.5"/><rect x="11.5" y="14.5" width="5" height="5"/>'
    ),
    "snap-markup": (
        '<path d="M4 20 13 11"/><rect x="13" y="5" width="6" height="6"/>'
    ),

    # -- File / document ----------------------------------------------------
    "file-plus": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<path d="M9 15h6"/><path d="M12 18v-6"/>'
    ),
    "folder-open": (
        '<path d="m6 14 1.45-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5'
        'l-1.55 6a2 2 0 0 1-1.94 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.93'
        'a2 2 0 0 1 1.66.9l.82 1.2a2 2 0 0 0 1.66.9H18a2 2 0 0 1 2 2v2"/>'
    ),
    "save": (
        '<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19'
        'a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/>'
        '<path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/>'
        '<path d="M7 3v4a1 1 0 0 0 1 1h7"/>'
    ),
    "download": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
        '<path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>'
    ),
    "help": (
        '<circle cx="12" cy="12" r="10"/>'
        '<path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>'
    ),
    "close": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',

    # -- Side panels ---------------------------------------------------------
    # Short swatches beside long labels: a legend, set apart from the
    # objects list's bullets.
    "legend": (
        '<path d="M3 6h4"/><path d="M3 12h4"/><path d="M3 18h4"/>'
        '<path d="M11 6h10"/><path d="M11 12h10"/><path d="M11 18h10"/>'
    ),
    "list": (
        '<path d="M3 6h.01"/><path d="M3 12h.01"/><path d="M3 18h.01"/>'
        '<path d="M8 6h13"/><path d="M8 12h13"/><path d="M8 18h13"/>'
    ),
    "settings-2": (
        '<path d="M20 7h-9"/><path d="M14 17H5"/>'
        '<circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/>'
    ),
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    "files": (
        '<path d="M20 7h-3a2 2 0 0 1-2-2V2"/>'
        '<path d="M9 18a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h7l4 4v10a2 2 0 0 1-2 2Z"/>'
        '<path d="M3 7.6v12.8A1.6 1.6 0 0 0 4.6 22h9.8"/>'
    ),
    "filter": '<path d="M22 3H2l8 9.46V19l4 2v-8.54L22 3z"/>',
    "eye-off": (
        '<path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/>'
        '<path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/>'
        '<path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/>'
        '<path d="m2 2 20 20"/>'
    ),
    "lock": (
        '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/>'
        '<path d="M7 11V7a5 5 0 0 1 10 0v4"/>'
    ),
    "lock-open": (
        '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/>'
        '<path d="M7 11V7a5 5 0 0 1 9.9-1"/>'
    ),
    "eye": (
        '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0'
        ' 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/>'
        '<circle cx="12" cy="12" r="3"/>'
    ),
    "chevron-down": '<path d="m6 9 6 6 6-6"/>',
    "chevron-up": '<path d="m18 15-6-6-6 6"/>',
    "chevron-left": '<path d="m15 18-6-6 6-6"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',

    # -- Context menus -------------------------------------------------------
    "scissors": (
        '<circle cx="6" cy="6" r="3"/><path d="M8.12 8.12 12 12"/>'
        '<path d="M20 4 8.12 15.88"/><circle cx="6" cy="18" r="3"/>'
        '<path d="M14.8 14.8 20 20"/>'
    ),
    "copy": (
        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
    ),
    "copy-plus": (
        '<path d="M15 12v6"/><path d="M12 15h6"/>'
        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
    ),
    "copy-x": (
        '<path d="m12 12 6 6"/><path d="m12 18 6-6"/>'
        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
    ),
    "square-x": (
        '<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/>'
        '<path d="m15 9-6 6"/><path d="m9 9 6 6"/>'
    ),
    "clipboard": (
        '<rect width="8" height="4" x="8" y="2" rx="1" ry="1"/>'
        '<path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6'
        'a2 2 0 0 1 2-2h2"/>'
    ),
    "trash": (
        '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/>'
        '<path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>'
        '<path d="M10 11v6"/><path d="M14 11v6"/>'
    ),
    "map-pin": (
        '<path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0'
        'C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"/>'
        '<circle cx="12" cy="10" r="3"/>'
    ),
    "pipette": (
        '<path d="m2 22 1-1h3l9-9"/><path d="M3 21v-3l9-9"/>'
        '<path d="m15 6 3.4-3.4a2.1 2.1 0 1 1 3 3L18 9l.4.4a2.1 2.1 0 1 1-3 3'
        'l-3.8-3.8a2.1 2.1 0 1 1 3-3l.4.4Z"/>'
    ),
    "brush": (
        '<path d="m9.06 11.9 8.07-8.06a2.85 2.85 0 1 1 4.03 4.03l-8.06 8.08"/>'
        '<path d="M7.07 14.94c-1.66 0-3 1.35-3 3.02 0 1.33-2.5 1.52-2 2.02'
        ' 1.08 1.1 2.49 2.02 4 2.02 2.2 0 4-1.8 4-4.04a3.01 3.01 0 0 0-3-3.02z"/>'
    ),
    "circle-plus": (
        '<circle cx="12" cy="12" r="9"/><path d="M8 12h8"/><path d="M12 8v8"/>'
    ),
    "circle-minus": '<circle cx="12" cy="12" r="9"/><path d="M8 12h8"/>',
    "file": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
    ),
    "file-pen": (
        '<path d="M12.5 22H18a2 2 0 0 0 2-2V7l-5-5H6a2 2 0 0 0-2 2v9.5"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<path d="M13.378 15.626a1 1 0 1 0-3.004-3.004l-5.01 5.012a2 2 0 0 0-.506.854'
        'l-.837 2.87a.5.5 0 0 0 .62.62l2.87-.837a2 2 0 0 0 .854-.506z"/>'
    ),
    "external-link": (
        '<path d="M15 3h6v6"/><path d="M10 14 21 3"/>'
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'
    ),
    "pencil": (
        '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83'
        'l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/>'
        '<path d="m15 5 4 4"/>'
    ),
    "rotate-ccw": (
        '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>'
        '<path d="M3 3v5h5"/>'
    ),

    # -- Menu bar ------------------------------------------------------------
    "history": (
        '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>'
        '<path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>'
    ),
    "camera": (
        '<path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9'
        'a2 2 0 0 0-2-2h-3l-2.5-3z"/>'
        '<circle cx="12" cy="13" r="3"/>'
    ),
    "log-out": (
        '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>'
        '<path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>'
    ),
    "undo": (
        '<path d="M9 14 4 9l5-5"/>'
        '<path d="M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11"/>'
    ),
    "redo": (
        '<path d="m15 14 5-5-5-5"/>'
        '<path d="M20 9H9.5A5.5 5.5 0 0 0 4 14.5A5.5 5.5 0 0 0 9.5 20H13"/>'
    ),
    "square-dashed": (
        '<path d="M5 3a2 2 0 0 0-2 2"/><path d="M19 3a2 2 0 0 1 2 2"/>'
        '<path d="M21 19a2 2 0 0 1-2 2"/><path d="M5 21a2 2 0 0 1-2-2"/>'
        '<path d="M9 3h1"/><path d="M9 21h1"/><path d="M14 3h1"/><path d="M14 21h1"/>'
        '<path d="M3 9v1"/><path d="M21 9v1"/><path d="M3 14v1"/><path d="M21 14v1"/>'
    ),
    "eraser": (
        '<path d="m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6'
        'c1 1 1 2.5 0 3.4L13 21"/>'
        '<path d="M22 21H7"/><path d="m5 11 9 9"/>'
    ),
    "maximize": (
        '<path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/>'
        '<path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/>'
    ),
    "zoom-in": (
        '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>'
        '<path d="M11 8v6"/><path d="M8 11h6"/>'
    ),
    "zoom-out": (
        '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>'
        '<path d="M8 11h6"/>'
    ),
}

_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
    'fill="none" stroke="{colour}" stroke-width="2.25" '
    'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
)

# Which glyph stands for which tool. One entry per Tool member, so a tool with
# no glyph raises at import rather than showing a blank button at runtime.
_TOOL_GLYPH = {
    Tool.PAN: "move",
    Tool.SELECT: "pointer",
    Tool.ZOOM_RECT: "scan-search",
    Tool.SET_ORIGIN: "crosshair",
    Tool.SET_SCALE_DISTANCE: "ruler",
    Tool.SET_SCALE_COORDS: "axes",
    Tool.ADD_POINT: "circle-dot",
    Tool.ADD_LINE: "segment",
    Tool.ADD_ANGLE: "angle",
    Tool.ADD_POLYGON: "pentagon",
    Tool.ADD_POLYLINE: "waypoints",
    Tool.ADD_ELLIPSE: "ellipse",
    Tool.ADD_TEXTBOX: "type",
    Tool.ADD_CALLOUT: "message-square",
    Tool.ADD_ARROW: "arrow-up-right",
    Tool.ADD_RECTANGLE: "square",
    Tool.ADD_ARC: "arc",
    Tool.ADD_IMAGE: "image",
    Tool.ADD_POINT_CONTOUR: "target",
    Tool.ADD_POLYLINE_CONTOUR: "path-offset",
    Tool.ADD_POINT_RISK_CONTOUR: "targets-overlap",
    Tool.ADD_POLYLINE_RISK_CONTOUR: "path-overlap",
}

_ACTION_GLYPH = {
    "new": "file-plus",
    "open": "folder-open",
    "save": "save",
    "export": "download",
    "prev": "chevron-left",
    "next": "chevron-right",
    "grid": "grid",
    "snap-grid": "snap-grid",
    "snap-content": "snap-content",
    "snap-markup": "snap-markup",
    "objects": "list",
    "document": "info",
    "pages": "files",
    "properties": "settings-2",
    "legend": "legend",
    "search": "search",
    "filter": "filter",
    "hidden": "eye-off",
    "locked": "lock",
    # Context menu entries
    "cut": "scissors",
    "copy": "copy",
    "paste": "clipboard",
    "duplicate": "copy-plus",
    "delete": "trash",
    "copy-coordinates": "map-pin",
    "copy-cursor": "crosshair",
    "copy-format": "pipette",
    "paste-format": "brush",
    "lock": "lock",
    "unlock": "lock-open",
    "hide": "eye-off",
    "show": "eye",
    "insert-vertex": "circle-plus",
    "delete-vertex": "circle-minus",
    "close": "close",
    "close-all": "copy-x",
    "close-others": "square-x",
    "save-as": "file-pen",
    "reveal": "folder-open",
    "insert-page": "file-plus",
    "blank-page": "file",
    "from-file": "folder-open",
    "extract": "external-link",
    "rename": "pencil",
    "reset": "rotate-ccw",
    # Menu bar entries
    "recent": "history",
    "recent-file": "file",
    "export-image": "image",
    "snapshot": "camera",
    "quit": "log-out",
    "undo": "undo",
    "redo": "redo",
    "select-all": "square-dashed",
    "clear-all": "eraser",
    "find": "search",
    "fit": "maximize",
    "zoom-in": "zoom-in",
    "zoom-out": "zoom-out",
    "edit-legend": "pencil",
    "grid-spacing": "grid",
    "commands": "help",
    "about": "info",
}


def _pixmap(name: str, colour: str, size: int, ratio: float) -> QPixmap:
    """Render one glyph at the given device pixel ratio."""
    svg = _SVG.format(colour=colour, body=_GLYPHS[name])
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))

    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    # Render into an explicit logical rect: with no target given, the SVG is
    # laid out against the pixmap's device rect and the glyph overflows its
    # box by the device pixel ratio.
    renderer.setAspectRatioMode(Qt.KeepAspectRatio)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def pixmap(name: str, colour: str, *, size: int = 0,
           ratio: float = 2.0) -> QPixmap:
    """One glyph, at one ink rung, for callers that need a bare pixmap."""
    if name not in _GLYPHS:
        raise KeyError(
            f"No '{name}' in the icon set. Add it to _GLYPHS in Lucide's "
            f"idiom, or use a text label - never reach for a second family."
        )
    return _pixmap(name, colour, size or Tokens.ICON_SIZE, ratio)


def icon(name: str, *, size: int = 0, ratio: float = 2.0) -> QIcon:
    """An icon that sits at glyph alpha and promotes when active.

    Qt picks the ``On`` pixmap for a checked button and the ``Active`` one
    under the mouse, so the selected tool's icon darkens with its fill
    instead of staying flat while the button around it changes.
    """
    if name not in _GLYPHS:
        raise KeyError(
            f"No '{name}' in the icon set. Add it to _GLYPHS in Lucide's "
            f"idiom, or use a text label - never reach for a second family."
        )
    size = size or Tokens.ICON_SIZE
    rest = Tokens.ink_hex(Tokens.INK_GLYPH)
    active = Tokens.ink_hex(Tokens.INK_SECONDARY)
    selected = Tokens.ink_hex(Tokens.INK_PRIMARY)

    # Rendered once and shared by the four slots that use it.
    selected_pixmap = _pixmap(name, selected, size, ratio)

    result = QIcon()
    result.addPixmap(_pixmap(name, rest, size, ratio), QIcon.Normal, QIcon.Off)
    result.addPixmap(_pixmap(name, active, size, ratio), QIcon.Active, QIcon.Off)
    result.addPixmap(selected_pixmap, QIcon.Normal, QIcon.On)
    result.addPixmap(selected_pixmap, QIcon.Active, QIcon.On)
    # A selected row gets its own pixmap: left to itself Qt generates one by
    # blending the icon with the highlight colour, which puts a blue-tinted
    # glyph in a set that is otherwise entirely ink.
    result.addPixmap(selected_pixmap, QIcon.Selected, QIcon.Off)
    result.addPixmap(selected_pixmap, QIcon.Selected, QIcon.On)
    result.addPixmap(_pixmap(name, Tokens.ink_hex(Tokens.INK_DISABLED), size, ratio),
                     QIcon.Disabled, QIcon.Off)
    return result


# Which glyph stands for which kind of placed object, so a list row shows
# its kind in the same family as everything else.
_KIND_GLYPH = {
    "point": "circle-dot",
    "distance": "segment",
    "angle": "angle",
    "polygon": "pentagon",
    "polyline": "waypoints",
    "ellipse": "ellipse",
    "textbox": "type",
    "callout": "message-square",
    "arrow": "arrow-up-right",
    "rectangle": "square",
    "arc": "arc",
    "image": "image",
    "polyline_contour": "path-offset",
    "point_contour": "target",
    "polyline_risk_contour": "path-overlap",
    "point_risk_contour": "targets-overlap",
}


def _app_icon_path() -> Path:
    beside_module = Path(__file__).parent / "vellum.svg"
    if beside_module.is_file():
        return beside_module
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root) / "vellum" / "gui" / "vellum.svg"
    return beside_module


def app_icon() -> QIcon:
    """The application icon, the one asset that keeps its own colours.

    Rendered to a pixmap per size rather than handed to QIcon as a file, so
    it does not depend on Qt's SVG icon-engine plugin being in the bundle.
    """
    result = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        result.addPixmap(app_pixmap(size, ratio=1.0))
    return result


def app_pixmap(size: int, ratio: float = 2.0) -> QPixmap:
    """The application icon drawn from its vector at exactly `size`."""
    renderer = QSvgRenderer(str(_app_icon_path()))
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def kind_icon(kind: str) -> QIcon:
    """The icon for a placed object of `kind`, for the objects list."""
    return icon(_KIND_GLYPH[kind])


def tool_icon(tool: Tool) -> QIcon:
    """The icon for a measurement tool."""
    return icon(_TOOL_GLYPH[tool])


def action_icon(name: str) -> QIcon:
    """The icon for a file or navigation action."""
    return icon(_ACTION_GLYPH[name])
