"""A page's two legends: what each lists, in what order, under what labels,
and where it sits.

The standard legend lists the merged contour references and every object
marked "Show in legend" (DiagramObject.in_legend); the risk legend lists the
summed risk contour decades (core.risk). Each legend's LegendSettings let the
user retitle, hide, move and resize it, and reorder, hide and relabel its
entries without changing the objects behind them.

An entry is a dict:

    {"key": str, "label": str, "swatch": "line" | "area" | "marker" | "note",
     "color": "#rrggbb", "width": float, "style": "solid" | ...,
     "fill": "#rrggbb" or "", "fill_opacity": float}

Its key is stable while the thing it stands for exists, so settings that
refer to it survive edits: "ref:<reference>" for a contour reference,
"decade:<exponent>" for a risk decade, "note:skipped" for the note on risk
sources left out, and "obj:<name>" for objects shown in the legend. Objects
are matched by name (case and runs of whitespace ignored, as contour
references are): a route drawn as several polylines is one entry, drawn as
the first of them in drawing order.

A legend is placed against an area: the canvas window on screen, the page
in the PDF. Its position is kept as fractions of the room the area leaves
around it, so a legend in a corner of the window is in that corner of the
exported page, and stays there as the window is resized. Sizes are in the
area's pixels: screen pixels on the canvas, image pixels in the PDF.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .contours import DEFAULT_CONTOUR_WIDTH
from .risk import RISK_LEGEND_TITLE

STANDARD, RISK = "standard", "risk"
LEGEND_KEYS = (STANDARD, RISK)

# The kinds an object can be shown in the legend as, and the swatch drawn
# for each: a line for what is stroked, a box for what encloses an area, a
# dot for a point. An image shows its border, unfilled, or with no border
# only its name (object_entries). Text and contours (whose levels are listed
# by reference already) have none.
SWATCH = {
    "point": "marker",
    "distance": "line", "angle": "line", "polyline": "line", "arrow": "line", "arc": "line",
    "polygon": "area", "rectangle": "area", "ellipse": "area", "image": "area",
}

# Layout of a legend whose text is the label size, px: the swatch's length,
# the gap after it, the padding inside the box, extra spacing between rows.
# A legend with larger or smaller text scales all of it, and its swatches'
# line widths, by the same factor (text size / label size), so resizing a
# legend scales everything in it.
SWATCH_W, GAP, PAD, ROW_EXTRA = 26.0, 6.0, 8.0, 4.0
# From the area's edge to a legend, and between legends, placed by default.
MARGIN = 12.0
# Smallest and largest legend text, px: still readable on screen, and far
# past any page's labels without letting a slip of the mouse fill the page.
MIN_FONT_PX, MAX_FONT_PX = 4.0, 200.0


def _unit(v) -> float:
    return min(1.0, max(0.0, float(v)))


def _name_key(name: str) -> str:
    return " ".join(str(name).split()).casefold()


@dataclass
class LegendSettings:
    """How one legend on a page is shown. Order, hidden entries and labels
    are kept by entry key, and keys with no entry are kept too: an entry
    that comes back (an object shown again) keeps its place and label."""
    title: str
    visible: bool = True
    # Where the legend sits, as fractions of the room left around it in its
    # area: (0, 0) top left, (1, 1) bottom right. None stacks it down the
    # top right corner (place()).
    pos: Optional[Tuple[float, float]] = None
    # Text size, px of the area drawn on; 0 uses the label size.
    font_px: float = 0.0
    order: List[str] = field(default_factory=list)
    hidden: List[str] = field(default_factory=list)
    labels: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"title": self.title, "visible": self.visible,
                "pos": list(self.pos) if self.pos is not None else None,
                "font_px": self.font_px, "order": list(self.order),
                "hidden": list(self.hidden), "labels": dict(self.labels)}

    @classmethod
    def from_dict(cls, d: dict, title: str) -> "LegendSettings":
        pos = d.get("pos")
        return cls(
            title=str(d.get("title", title)),
            visible=bool(d.get("visible", True)),
            pos=(_unit(pos[0]), _unit(pos[1])) if pos else None,
            font_px=float(d.get("font_px", 0.0) or 0.0),
            order=[str(k) for k in d.get("order", [])],
            hidden=[str(k) for k in d.get("hidden", [])],
            labels={str(k): str(v) for k, v in (d.get("labels") or {}).items()},
        )

    def scaled(self, factor: float) -> "LegendSettings":
        """A copy with the text size multiplied by `factor`, for a page
        rendered at another resolution. The position is a fraction, and
        holds at any."""
        return LegendSettings(self.title, self.visible, self.pos, self.font_px * factor,
                              list(self.order), list(self.hidden), dict(self.labels))


def default_legends(title: str = "Legend") -> Dict[str, LegendSettings]:
    return {STANDARD: LegendSettings(title), RISK: LegendSettings(RISK_LEGEND_TITLE)}


def legends_from_dict(d: Optional[dict], title: str = "Legend") -> Dict[str, LegendSettings]:
    """Settings saved by legends_to_dict; missing legends take defaults, and
    `title` is the standard legend's when none is saved (older files kept
    only a title)."""
    out = default_legends(title)
    for key in LEGEND_KEYS:
        if d and isinstance(d.get(key), dict):
            out[key] = LegendSettings.from_dict(d[key], out[key].title)
    return out


def legends_to_dict(legends: Dict[str, LegendSettings]) -> dict:
    return {key: legends[key].to_dict() for key in LEGEND_KEYS}


def _group_entry(g: dict) -> dict:
    return {"key": g["key"], "label": g["reference"],
            "swatch": "line" if g["color"] else "note",
            "color": g["color"], "width": float(g.get("width", 0.0) or DEFAULT_CONTOUR_WIDTH),
            "style": "solid", "fill": "", "fill_opacity": 1.0}


def object_entries(objects: list, kind_colors: Dict[str, str]) -> List[dict]:
    """Entries for the objects marked to show in the legend, one per name,
    in drawing order. Hidden objects are left out, as their contours are.
    `kind_colors` gives the colour of an object with none of its own."""
    out: Dict[str, dict] = {}
    for obj in objects:
        if not obj.in_legend or obj.hidden or obj.kind not in SWATCH:
            continue
        name = obj.name or obj.default_name()
        key = "obj:" + _name_key(name)
        if key in out:
            continue
        image = obj.kind == "image"
        out[key] = {
            "key": key, "label": name,
            "swatch": "note" if image and not obj.border else SWATCH[obj.kind],
            "color": obj.color or kind_colors.get(obj.kind, "#000000"),
            "width": obj.line_width if obj.line_width > 0 else DEFAULT_CONTOUR_WIDTH,
            "style": obj.line_style,
            # A picture is not a fill: its swatch is the border alone.
            "fill": "" if image else obj.fill_color,
            "fill_opacity": obj.fill_opacity,
        }
    return list(out.values())


def entries(groups: list, objects: list, kind_colors: Dict[str, str]) -> Dict[str, List[dict]]:
    """Every entry each legend could show, in their natural order: contour
    references then objects; risk decades from the highest, then notes.
    `groups` are the page's contour groups (contours.build_contour_groups
    followed by risk.build_risk_groups)."""
    return {
        STANDARD: [_group_entry(g) for g in groups if not g.get("risk")]
                  + object_entries(objects, kind_colors),
        RISK: [_group_entry(g) for g in groups if g.get("risk")],
    }


def arrange(all_entries: List[dict], settings: LegendSettings) -> List[dict]:
    """The entries a legend shows: in the settings' order (entries it does
    not name yet follow in their natural order), without hidden ones, with
    the user's labels."""
    by_key = {e["key"]: e for e in all_entries}
    keys = [k for k in settings.order if k in by_key]
    keys += [e["key"] for e in all_entries if e["key"] not in keys]
    return [{**by_key[k], "label": settings.labels.get(k) or by_key[k]["label"]}
            for k in keys if k not in settings.hidden]


def box_size(title_w: float, text_ws: List[float], font_h: float,
             k: float = 1.0) -> Tuple[float, float]:
    """(width, height) of a legend box with a title `title_w` wide and rows
    whose text is `text_ws` wide, for a font `font_h` high (ascent plus
    descent), its layout scaled by `k` (text size / label size)."""
    max_text = max([title_w] + [(SWATCH_W + GAP) * k + w for w in text_ws])
    return PAD * k * 2 + max_text, PAD * k * 2 + (font_h + ROW_EXTRA * k) * (len(text_ws) + 1)


def place(area_w: float, area_h: float,
          boxes: List[Tuple[str, float, float, Optional[Tuple[float, float]]]]
          ) -> Dict[str, Tuple[float, float]]:
    """Top-left corners, from the area's top left, for legend boxes [(key,
    width, height, saved position or None)] in an area `area_w` by
    `area_h`. A box with a saved position goes there; the others stack down
    the top right corner, in the order given."""
    out = {}
    y = MARGIN
    for key, w, h, pos in boxes:
        if pos is not None:
            out[key] = (pos[0] * max(0.0, area_w - w), pos[1] * max(0.0, area_h - h))
        else:
            out[key] = (area_w - w - MARGIN, y)
            y += h + MARGIN
    return out


def position(corner: Tuple[float, float], size: Tuple[float, float],
             area: Tuple[float, float]) -> Tuple[float, float]:
    """The saved position (LegendSettings.pos) that puts a box of `size`
    with its top-left corner at `corner` in an area of `area`, kept inside
    the area."""
    return tuple(_unit(c / (a - s)) if a > s else 0.0
                 for c, s, a in zip(corner, size, area))
