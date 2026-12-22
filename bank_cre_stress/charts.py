
"""Render the buyer-grade US regional bank CRE tail chart from the local snapshot."""
import argparse
from datetime import date
import json
from pathlib import Path
import textwrap

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.ticker as mticker
import matplotlib.text
import matplotlib.transforms
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.ticker import StrMethodFormatter

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
CHART = ASSETS / "us_regional_bank_cre_tail.png"
BG, INK, RED, BLUE = "#FBF6EE", "#171614", "#9B2C2C", "#234E70"
BORDER, GRAY = "#DDD4C6", "#60594F"
BUILD_FIGURE_SIZE = (11.8, 10.4)  # inches; saved at 200 dpi for a 2x PNG
DPI = 200
PNG_SIZE = (int(BUILD_FIGURE_SIZE[0] * DPI), int(BUILD_FIGURE_SIZE[1] * DPI))
FOOTER_WIDTH = 150  # characters per footer line at 8.2 pt inside the 11.8 inch canvas
matplotlib.rcParams.update({
    "font.family": "DejaVu Sans", "text.color": INK, "axes.labelcolor": INK,
    "axes.facecolor": BG, "axes.edgecolor": BORDER, "axes.spines.top": False, "axes.spines.right": False,
    "xtick.color": GRAY, "ytick.color": GRAY, "grid.color": BORDER, "grid.linewidth": .6,
})


def series(snapshot, indicator_id, variant=None):
    data = (snapshot["variants"].get(indicator_id, {}).get(variant) if variant else
            snapshot["indicators"].get(indicator_id))
    if data is None:
        return []
    return [(date.fromisoformat(row["date"]), row["value"]) for row in data["history"]]


def full_axis(ax, values, title, fmt, pad=.06, zero=False, floor=None):
    """Set y-limits to the true data range (padded, and never above ``floor``) so nothing is clipped."""
    ax.set_title(title, loc="left", fontsize=10.5, weight="bold", pad=8)
    ax.grid(axis="y")
    ax.set_axisbelow(True)
    low = min(min(values), 0 if zero else min(values), floor if floor is not None else min(values))
    high = max(values)
    span = high - low or 1
    ax.set_ylim(low - span * pad, high + span * pad)
    ax.yaxis.set_major_formatter(StrMethodFormatter(fmt))
    ax.yaxis.set_major_locator(mticker.MaxNLocator(nbins=5))
    for label in ax.get_xticklabels() + ax.get_yticklabels():
        label.set_family("DejaVu Sans Mono")
        label.set_fontsize(8.5)


def end_label(ax, x, y, text, color, dy_points):
    ax.annotate(text, (x, y), xytext=(6, dy_points), textcoords="offset points", color=color,
                family="DejaVu Sans Mono", fontsize=8.5, va="center", ha="left", weight="bold")


# Safe margin in pixels at the export resolution that every text box must keep from the canvas edge.
EDGE_MARGIN_PX = 24


def layout_report(fig, dpi=DPI):
    """Detect text that leaves the canvas (within EDGE_MARGIN_PX) or overlaps other text, measured at export dpi."""
    original_dpi = fig.dpi
    fig.set_dpi(dpi)
    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        width, height = fig.canvas.get_width_height()
        boxes = []
        for text in fig.findobj(matplotlib.text.Text):
            if not text.get_visible() or not text.get_text().strip():
                continue
            box = text.get_window_extent(renderer=renderer)
            boxes.append((text.get_text(), box))
    finally:
        fig.set_dpi(original_dpi)
    margin = EDGE_MARGIN_PX
    outside = [label for label, box in boxes
               if box.x0 < margin or box.y0 < margin or box.x1 > width - margin or box.y1 > height - margin]
    overlaps = []
    for i, (label_a, box_a) in enumerate(boxes):
        for label_b, box_b in boxes[i + 1:]:
            if box_a.overlaps(box_b) and label_a != label_b:
                insets = matplotlib.transforms.Bbox.from_extents(
                    box_b.x0 + 1, box_b.y0 + 1, box_b.x1 - 1, box_b.y1 - 1)
                if box_a.overlaps(insets):
                    overlaps.append((label_a[:40], label_b[:40]))
    return {"canvas": (width, height), "dpi": dpi, "texts": len(boxes), "outside": outside, "overlaps": overlaps}


def build_figure(snapshot):
    p90 = series(snapshot, "us_banks_cre_to_capital_p90", "regional")
    share = series(snapshot, "us_banks_cre_concentration_breach_share")
    noncurrent = series(snapshot, "us_banks_noncurrent_cre_rate")
    if not (p90 and share and noncurrent):
        raise ValueError("Snapshot lacks the regional p90, breach share or noncurrent CRE series; run refresh.py")
    first, last = p90[0][0], p90[-1][0]
    fig = Figure(figsize=BUILD_FIGURE_SIZE, facecolor=BG)
    FigureCanvasAgg(fig)
    fig.add_artist(Line2D([.064, .957], [.958, .958], transform=fig.transFigure, color=INK, linewidth=1.2))
    fig.text(.064, .925, "US regional bank tail CRE concentration", family="DejaVu Serif", fontsize=24,
             weight="bold", va="top")
    fig.text(.064, .876, "90th percentile and >300% threshold share versus noncurrent CRE delinquency  /  "
             "Banks USD 1bn-100bn assets  /  Quarterly Call Reports 2019-2026", fontsize=10, color=GRAY)
    grid = fig.add_gridspec(3, 1, left=.085, right=.9, top=.815, bottom=.2, hspace=.52, height_ratios=[1, 1, 1])
    axes = [fig.add_subplot(grid[i]) for i in range(3)]
    xlim = (date(first.year, 1, 1), date(last.year, 12, 31))
    panels = (
        (axes[0], p90, "Non-owner-occupied CRE / regulatory capital, 90th percentile, regional banks, %", RED, "{x:.0f}%", False, 300),
        (axes[1], share, "Regional banks above the 300% CRE concentration threshold, % of banks", BLUE, "{x:.1f}%", True, None),
        (axes[2], noncurrent, "Noncurrent CRE loans (90+ days past due or nonaccrual) / total CRE loans, all banks, %", RED, "{x:.2f}%", True, None),
    )
    for ax, rows, title, color, fmt, zero, floor in panels:
        xs, ys = zip(*rows)
        ax.plot(xs, ys, color=color, lw=2.3 if zero else 2.6, marker="o", ms=3.4, mec=BG, mew=.8)
        full_axis(ax, ys, title, fmt, zero=zero, floor=floor)
        ax.set_xlim(*xlim)
        ax.xaxis.set_major_locator(mdates.YearLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        for label in ax.get_xticklabels():  # keep year labels inside the plot, clear of the y tick column
            label.set_horizontalalignment("left")
        end_label(ax, xs[-1], ys[-1], fmt.format(x=ys[-1]), color, 0)
    axes[0].axhline(300, color=GRAY, lw=1, ls=(0, (4, 3)))
    axes[0].annotate("Interagency supervisory threshold 300%", (xlim[0], 300), xytext=(4, 3),
                     textcoords="offset points", va="bottom", ha="left", fontsize=8.5, color=GRAY,
                     family="DejaVu Sans Mono")
    peak = max(share, key=lambda row: row[1])
    axes[1].annotate(f"peak {peak[1]:.1f}%  {peak[0]:%Y Q{(peak[0].month - 1) // 3 + 1}}", (peak[0], peak[1]),
                     xytext=(0, -14), textcoords="offset points", ha="center", va="top", fontsize=8.5, color=BLUE,
                     family="DejaVu Sans Mono")
    source = snapshot["source"]
    index = snapshot.get("risview_index") or {"name": source.get("index_name"), "created": source.get("index_created")}
    latest = snapshot["indicators"]["us_banks_noncurrent_cre_rate"]["history"][-1]
    # Wrap every footer line to a safe width so the right edge stays inside the canvas at export dpi.
    footer = "\n".join(textwrap.fill(line, FOOTER_WIDTH) for line in (
        f"Source  FDIC BankFind Suite API, quarterly RISVIEW panel ({index['name']}, created {str(index['created'])[:10]}); "
        f"{snapshot['crossfoot']['rows']:,} institution-quarters cross-footed, row-level failures excluded.",
        f"REPDTE quarter ends are report dates: Call Reports are filed about 30 days and published about 45-55 days "
        f"after quarter-end, so the latest quarter ({latest['date']}) became usable on {latest['available_from']}.",
        "Capital = total risk-based capital, or Tier 1 plus allowance for Community Bank Leverage Ratio reporters; "
        "non-owner-occupied CRE = construction & land development + multifamily + nonfarm nonresidential - owner-occupied.",
    ))
    fig.text(.064, .028, footer, fontsize=8.2, color=GRAY, va="bottom", linespacing=1.5, wrap=True)
    return fig


def render(snapshot, out=CHART, strict=True):
    """Build the figure, enforce the no-clipping/no-overlap rule, and save a 2x PNG."""
    fig = build_figure(snapshot)
    if strict:
        report = layout_report(fig)
        if report["outside"] or report["overlaps"]:
            raise ValueError(f"Chart layout violates the no-clipping/no-overlap rule: {report}")
    out = Path(out)
    out.parent.mkdir(exist_ok=True)
    fig.savefig(out, dpi=DPI, facecolor=BG)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=ROOT / "local" / "snapshot.json")
    parser.add_argument("--out", type=Path, default=CHART)
    args = parser.parse_args()
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    print(render(snapshot, args.out))


if __name__ == "__main__":
    main()
