"""Layout guard for the editorial chart: no clipped data and no overlapping text."""

from datetime import date, datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
from matplotlib.text import Text


def text_extents(fig, renderer):
    boxes = []
    for artist in fig.findobj(Text):
        if not artist.get_visible() or not artist.get_text().strip():
            continue
        bbox = artist.get_window_extent(renderer)
        if bbox.width == 0 or bbox.height == 0:
            continue
        boxes.append((artist, bbox))
    return boxes


def overlaps(boxes, tolerance=0.5):
    found = []
    for i, (first, a) in enumerate(boxes):
        for second, b in boxes[i + 1:]:
            if a.x0 < b.x1 - tolerance and b.x0 < a.x1 - tolerance and a.y0 < b.y1 - tolerance and b.y0 < a.y1 - tolerance:
                found.append((first.get_text().strip()[:30], second.get_text().strip()[:30]))
    return found


def inspect(fig):
    """Return clipping, overlap and out-of-figure findings for a rendered figure."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    width, height = fig.canvas.get_width_height()
    findings = {"clipped": [], "overlaps": [], "outside": []}
    for ax in fig.axes:
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        for line in ax.get_lines():
            if line.get_transform() is not ax.transData:
                continue  # reference lines span the axes by construction
            xs, ys = line.get_xdata(), line.get_ydata()
            for x, y in zip(xs, ys):
                if y != y:  # NaN gaps carry no data
                    continue
                x = mdates.date2num(x) if isinstance(x, (datetime, date)) else float(x)
                if not (x0 <= x <= x1 and y0 <= y <= y1):
                    findings["clipped"].append((line.get_label(), date.fromordinal(int(x)).isoformat(), float(y)))
        for collection in ax.collections:
            if type(collection).__name__ != "PolyCollection":
                continue
            for path in collection.get_paths():
                for x, y in path.vertices:
                    x = mdates.date2num(x) if isinstance(x, (datetime, date)) else float(x)
                    if not (x0 <= x <= x1 and y0 <= y <= y1):
                        findings["clipped"].append((type(collection).__name__, float(x), float(y)))
    boxes = text_extents(fig, renderer)
    findings["overlaps"] = overlaps(boxes)
    for artist, bbox in boxes:
        if bbox.x0 < -1 or bbox.y0 < -1 or bbox.x1 > width + 1 or bbox.y1 > height + 1:
            findings["outside"].append(artist.get_text().strip()[:40])
    return findings
