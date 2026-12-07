<p align="center">
  <img src="src/vellum/gui/vellum.svg" alt="Vellum icon" width="128">
</p>

# Vellum

## Overview
*Vellum is a desktop application for marking up PDF drawings and images. Set a real-world scale, then annotate the drawing with measurements, shapes, text and risk contours. Markups are saved into the PDF itself as native, editable PDF annotations.*

## Features
- Opens multi-page PDFs, each in its own tab; PNG, JPEG, BMP and TIFF images open as new one-page PDFs
- Blank pages from paper presets (A5–A0, Letter, Legal, Tabloid), screen presets, or a custom size, resolution and aspect ratio
- Coordinate origin and scale set by a known distance or known point coordinates
- Labelled points, lines, angles, polygons (area and perimeter), polylines and ellipses, each also usable as a plain unlabelled shape
- Markups: text boxes, callouts, arrows, rectangles, arcs and images, with line and fill opacity
- Risk contours around a polyline or point, with up to 20 levels of reference, distance and colour
- Contours with the same reference merge into one outer boundary
- Undo and redo, cut, copy and paste, and keyboard shortcuts for every tool
- Saves into the PDF: every markup is a native, editable PDF annotation (Bluebeam Revu, PDF-XChange, Acrobat), and markups in an opened PDF are taken over as editable objects
- Measurement export to CSV, JSON or the clipboard, and view export to PNG or JPEG

## Install
```bash
git clone https://github.com/faiqraedaya/Vellum
cd Vellum
uv sync
```

## Usage
```bash
uv run vellum
```
Open a drawing with Ctrl+O, or start a blank page with Ctrl+N. Press F1 to list every command. Press S and click two points of known length to set the scale, then press L to measure a line, or A to draw a polygon and read its area. Press Ctrl+S to save the markups into the PDF, or Ctrl+E to export the measurements.

## Technical details
Inputs are raster images or PDFs. PDF pages are rendered with PyMuPDF at 150 dpi by default; once the view settles, the visible part is redrawn from the page's vectors at screen resolution, so drawings stay sharp at any zoom. Line widths scale with zoom, as in a PDF viewer, but never drop below one screen pixel. Measurements are taken in image pixels and converted to world units through the scale (pixel distance to real distance, with a unit) and origin.

Risk contours are built with Shapely. Each level buffers the polyline or point by its distance in pixels with round caps and joins. Levels that share a reference are merged with unary_union, so overlapping contours from different objects form a single boundary.

Everything is saved in the PDF; there is no second file. An image is converted on opening to a one-page PDF that renders at 150 dpi to the image's own pixels, and is saved as a PDF beside it on the first save. Save (Ctrl+S) writes into the open PDF: the new file is written under a temporary name in the same folder and then moved over the old one, so a save that fails leaves the previous file intact. Save as (Ctrl+Shift+S) writes a new PDF, which the tab then saves to. A tab marked * has changes not yet saved, and closing it or quitting offers to save them. The data export writes one row per object with type, name, value, unit, measurements, timestamp, levels, world points and image points.

Saving writes each object as a standard PDF annotation: lines, polylines and angles as Line and PolyLine, polygons as Polygon, ellipses and points as Circle, arcs as Circle with `/IT /CircleArc`, arrows as Line with line endings, rectangles as Square, images as Square with `/IT /SquareImage`, text boxes as FreeText with rich text, callouts as FreeText with `/IT /FreeTextCallout` and a leader (`/CL`), merged contour levels as Ink, and the legend as a Stamp. Measurements carry the PDF measurement dictionary (`/Measure`, with `/IT` set to `LineDimension`, `PolyLineDimension` or `PolygonDimension`), and each calibrated page carries its scale as a viewport (`/VP`). Every annotation has an appearance stream drawn as the canvas draws it at 100 % zoom, labels included, with the fonts embedded and subset. Each annotation's `/NM` is its object's id and its full definition is stored as JSON under the private key `/Vellum`. Each page also stores its scale, origin and legend settings under `/Vellum`. Opening a PDF reads its markups back: Vellum's own from `/Vellum` (updated from the standard keys if another editor changed the markup), others from the standard keys and Bluebeam's extensions (`/FillOpacity`, the callout and arc conventions). Markups Vellum cannot draw, such as clouds and stamps, stay part of the page. Text box sizes are in page points.

## License
MIT — see [LICENSE](LICENSE).
