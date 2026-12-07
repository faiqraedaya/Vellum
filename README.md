<img src="src/vellum/gui/vellum.svg" alt="Vellum icon" width="64">

# Vellum

## Overview
*Vellum is a desktop application for marking up images and PDF drawings. Set a real-world scale, then annotate the drawing with measurements, shapes, text and risk contours, and export the markups as native, editable PDF annotations.*

## Features
- Opens PNG, JPEG, BMP and TIFF images and multi-page PDFs, each in its own tab
- Blank pages from paper presets (A5–A0, Letter, Legal, Tabloid), screen presets, or a custom size, resolution and aspect ratio
- Calibration by a known distance, or by two points of known coordinates (origin, scale and grid rotation), with an optional check point that reports how far off a third point lands
- Labelled points, lines, angles, polygons (area and perimeter), polylines, ellipses and text boxes
- Risk contours around a polyline or point, with up to 20 levels of reference and distance, on scaled pages only
- Contours with the same reference merge into one outer boundary and share one colour and width across the document
- Undo and redo, cut, copy and paste, and keyboard shortcuts for every tool
- Markups saved into the PDF itself, and read back from it
- Measurement export to CSV, JSON or the clipboard, with the page, its calibration and every measurement at full precision, and view export to PNG or JPEG
- PDF export with every markup as a native, editable PDF annotation (Bluebeam Revu, Acrobat)

## Install
```bash
git clone https://github.com/faiqraedaya/Vellum
cd Vellum
uv sync
```

## Usage
```bash
uv run main.py
```
Open a drawing with Ctrl+O, or start a blank page with Ctrl+N. Press F1 to list every command. Press S and click two points of known length to set the scale, then press L to measure a line, or A to draw a polygon and read its area. Press Ctrl+E to export the measurements, or Ctrl+S to save the markups into the PDF.

## Technical details
Inputs are raster images or PDFs. PDF pages are rendered with PyMuPDF at 150 dpi by default. Measurements are taken in image pixels and converted to world units through the page's calibration: a uniform scale (pixel distance to real distance, with a unit), an origin and a rotation. Calibrating from two points of known coordinates puts the origin at the first point and sets the scale and rotation from the pair. One scale serves both axes, so a check point is the way to find out whether a scan is stretched. A page without a scale shows its measurements in pixels, marked "uncalibrated", and takes no contours.

Labels show 4 significant figures in plain notation. The data export keeps full precision. Ellipse circumference uses Ramanujan's second approximation (1914). It is exact for a circle, and at worst 0.04 % short for a very flat ellipse.

Risk contours are built with Shapely. Each level buffers the polyline or point by its distance in pixels, with round caps and joins and 16 segments per quarter circle. The segments are chords, so a curved boundary lies inside the true one by at most 0.12 % of the contour distance (6 cm at 50 m). Levels that share a reference (ignoring case and spacing) are merged with unary_union, so overlapping contours from different objects form a single boundary. A reference has one colour and width across the document. A new contour takes the existing style, and editing one contour's style changes every contour with that reference. A file whose contours disagree opens with the first style found, and a warning lists the references affected.

Saving writes the markups into the document's PDF. Each object's full definition is also stored, as JSON under the private key `/Vellum`, along with each page's scale, origin, rotation, check point and legend. This is data format 2. Format 1 files, from Vellum 2.x, open with no rotation and no check point, and their timestamps hold the time only. Vellum refuses a file in a format newer than it knows, rather than read it in part. Each object records its kind, name, image points, measurements, unit, ISO 8601 timestamp and style. Text boxes also store text and font settings, and contours store their levels.

The PDF export (Ctrl+Shift+P) writes each object as a standard PDF annotation: lines, polylines and angles as Line and PolyLine, polygons as Polygon, ellipses and points as Circle, text boxes as FreeText with rich text, merged contour levels as Ink, and the legend as a Stamp. Measurements carry the PDF measurement dictionary (`/Measure`, with `/IT` set to `LineDimension`, `PolyLineDimension` or `PolygonDimension`), and each calibrated page carries its scale as a viewport (`/VP`). The viewport holds the scale and origin but no rotation, so other editors show the same lengths and areas as Vellum, but their coordinates ignore a grid rotation. Every annotation has an appearance stream drawn as the canvas draws it at 100 % zoom, labels included, with the fonts embedded and subset. Each annotation's `/NM` is its object's id and its full definition is stored as JSON under the private key `/Vellum`. An image is first placed on a PDF page at the render resolution. Text box sizes are in page points.

## License
MIT — see [LICENSE](LICENSE).
