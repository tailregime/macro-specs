
"""Render the dealer plumbing evidence chart from the local snapshot (no network)."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.legend import Legend
from matplotlib.lines import Line2D
from matplotlib.text import Text
from matplotlib.transforms import Bbox
from matplotlib.ticker import StrMethodFormatter

from refresh import ROOT, SNAPSHOT

PAPER = {"bg": "#FBF6EE", "ink": "#171614", "primary": "#9B2C2C", "secondary": "#234E70", "border": "#DDD4C6"}
BG, INK, BURGUNDY, STEEL, BORDER = (PAPER[key] for key in ("bg", "ink", "primary", "secondary", "border"))
GRAY = "#60594F"
SERIF = ["Georgia", "DejaVu Serif"]
DEFAULT_OUT = ROOT.parent / "docs" / "assets" / "dealer-plumbing-positioning-vs-auction-dealer-share.png"

matplotlib.rcParams.update({
    "font.family": "DejaVu Sans", "text.color": INK, "axes.labelcolor": INK,
    "axes.facecolor": BG, "axes.edgecolor": BORDER, "axes.spines.top": False, "axes.spines.right": False,
    "xtick.color": GRAY, "ytick.color": GRAY, "grid.color": BORDER, "grid.linewidth": .6,
    "axes.titlepad": 10, "axes.titlesize": 11.5, "axes.titleweight": "bold",
})


def points(history):
    return [date.fromisoformat(row["date"]) for row in history], [row["value"] for row in history]


def full_range(ax, series, zero, pad=.08):
    """Set the y-limits to the true data minimum and maximum with a small margin, never clipping."""
    values = [value for _, (_, ys) in series.items() for value in ys]
    if zero:
        values.append(0)
    low, high = min(values), max(values)
    span = (high - low) or 1
    ax.set_ylim(low - span * pad, high + span * pad)


def axis(ax, title, yformat):
    ax.set_title(title, loc="left", family="DejaVu Sans")
    ax.grid(axis="y")
    ax.set_axisbelow(True)
    ax.yaxis.set_major_formatter(StrMethodFormatter(yformat))
    ax.xaxis.set_major_locator(mdates.YearLocator(1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    for label in ax.get_xticklabels() + ax.get_yticklabels():
        label.set_family("DejaVu Sans Mono")
        label.set_fontsize(8.5)


def panel(fig, grid, index, title, series, yformat, zero, *, fill=None, annotate_breaks=False):
    ax = fig.add_subplot(grid[index])
    for label, (xs, ys) in series.items():
        color = BURGUNDY if "Dealer share" in label or "coupon position" in label else STEEL
        ax.plot(xs, ys, label=label, color=color, lw=1.9 if len(xs) > 300 else 1.6, solid_capstyle="round")
        if fill and label in fill:
            ax.fill_between(xs, ys, 0, color=color, alpha=.13, lw=0)
    if zero:
        ax.axhline(0, color=GRAY, lw=.9, ls=":")
    full_range(ax, series, zero)
    if annotate_breaks:
        for year, month, text in ((2013, 4, "FR 2004 form\nApr 2013"), (2015, 1, "Jan 2015"),
                                  (2022, 1, "Jan 2022"), (2024, 7, "Jul 2024")):
            ax.axvline(date(year, month, 1), color=GRAY, lw=.8, ls=(0, (2, 3)), alpha=.7)
            ax.text(date(year, month, 8), .985, text, transform=ax.get_xaxis_transform(), fontsize=7.6,
                    color=GRAY, ha="center", va="top", linespacing=1.15,
                    bbox=dict(facecolor=BG, edgecolor="none", alpha=.8, pad=1.5))
    axis(ax, title, yformat)
    ax.tick_params(axis="x", labelbottom=index == 2)
    return ax


def layout_report(fig):
    """Return overlapping or clipped text boxes so a test can prove the layout is clean."""
    fig.set_dpi(200)
    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    renderer = canvas.get_renderer()
    width, height = fig.get_size_inches() * fig.dpi
    boxes = []
    seen = set()
    figure_texts = {id(text) for text in fig.texts}
    drawn = []
    for axis in fig.axes:
        for axis_object in (axis.xaxis, axis.yaxis):
            if axis_object.get_visible():
                drawn.extend(label for tick in axis_object._update_ticks() for label in (tick.label1, tick.label2))
    for text in fig.findobj(Text):
        if not text.get_visible() or not text.get_text().strip() or id(text) in seen:
            continue
        seen.add(id(text))
        on_axis = text.axes is not None and text in text.axes.texts
        legends = [child for child in fig.findobj(Legend)]
        in_legend = any(text in legend.get_texts() for legend in legends)
        drawn_tick = any(text is candidate for candidate in drawn)
        if id(text) in figure_texts or on_axis or in_legend or drawn_tick:
            box = text.get_window_extent(renderer)
            clipped = box.x0 < 0 or box.y0 < 0 or box.x1 > width or box.y1 > height
            boxes.append((text.get_text(), box, clipped))
    overlaps, clipped = [], [label for label, box, is_clipped in boxes if is_clipped]
    for index, (first, box_a, _) in enumerate(boxes):
        for second, box_b, _ in boxes[index + 1:]:
            inset = Bbox.from_extents(box_b.x0 + 1, box_b.y0 + 1, box_b.x1 - 1, box_b.y1 - 1)
            if box_a.overlaps(inset):
                overlaps.append((first, second))
    # Data lines must stay clear of every text box that sits inside their own axes.
    collisions = []
    for index, axes in enumerate(fig.axes):
        if not axes.get_visible():
            continue
        inside = [(label, box) for label, box, _ in boxes if box.overlaps(axes.get_window_extent(renderer))]
        legend = axes.get_legend()
        lines = list(axes.lines) + (list(legend.get_lines()) if legend is not None else [])
        for line in lines:
            if not line.get_visible() or len(line.get_xydata()) == 0:
                continue
            xy = line.get_xydata()
            display = axes.transData.transform(xy)
            for label, box in inside:
                padded = Bbox.from_extents(box.x0 - 2, box.y0 - 2, box.x1 + 2, box.y1 + 2)
                if any(padded.contains(*point) for point in display[:: max(1, len(display) // 400)]):
                    collisions.append((index, line.get_label(), label))
    return {"overlaps": overlaps, "clipped": clipped, "line_text_collisions": collisions, "text_boxes": len(boxes)}


def build(snapshot):
    indicators = snapshot["indicators"]
    coupon_x, coupon_y = points(indicators["nyfed_pd_net_treasury_coupons"]["history"])
    repo_x, repo_y = points(indicators["nyfed_pd_treasury_repo_net"]["history"])
    share_x, share_y = points(indicators["treasury_auction_dealer_share"]["history"])
    btc_x, btc_y = points(indicators["treasury_auction_bid_to_cover"]["history"])
    fig = Figure(figsize=(11.8, 8.4), facecolor=BG)
    fig.add_artist(Line2D([.064, .957], [.962, .962], transform=fig.transFigure, color=INK, linewidth=1.44))
    fig.text(.064, .93, "Dealers are absorbing a shrinking share of Treasury coupon auctions", family=SERIF, fontsize=21,
             weight="bold", va="top")
    latest_share = indicators["treasury_auction_dealer_share"]["latest"]["value"]
    fig.text(.065, .878,
             f"Primary dealer positioning and repo financing  /  Dealer share of coupon auction allotments, "
             f"{latest_share:.1f}% in {date.fromisoformat(indicators['treasury_auction_dealer_share']['latest']['date']):%b %Y}",
             fontsize=10, color=GRAY)
    grid = fig.add_gridspec(3, 1, left=.085, right=.955, top=.80, bottom=.15, hspace=.36, height_ratios=[1, .8, 1])
    first = panel(fig, grid, 0, "Primary dealer net outright position in Treasury coupons, USD billions",
                  {"Net Treasury coupon position (long − short)": (coupon_x, coupon_y)}, "{x:,.0f}", True,
                  annotate_breaks=True)
    second = panel(fig, grid, 1, "Primary dealer net Treasury repo financing (repo − reverse repo), USD billions",
                   {"Net Treasury repo": (repo_x, repo_y)}, "{x:,.0f}", True, fill={"Net Treasury repo"})
    ax = panel(fig, grid, 2, "Dealer and broker share of coupon auction allotments, %",
               {"Dealer share of coupon allotments": (share_x, share_y)}, "{x:.0f}%", False)
    handles = [Line2D([], [], color=BURGUNDY, lw=1.9), Line2D([], [], color=STEEL, lw=1.9, ls="--")]
    ax.legend(handles, ["Dealer share of coupon allotments (monthly, left scale)",
                        "Coupon auction bid-to-cover (monthly, x, right scale)"],
              frameon=False, loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=1, handlelength=1.6, fontsize=8.3,
              borderaxespad=.2, labelspacing=.15)
    right = ax.twinx()
    right.plot(btc_x, btc_y, color=STEEL, lw=1.3, ls="--")
    # One shared calendar for all three panels: the dealer panels simply start in April 2013.
    calendar = share_x + btc_x + coupon_x + repo_x
    span = (max(calendar) - min(calendar)).days
    pad = timedelta(days=span * .015)
    for shared in (first, second, ax, right):
        shared.set_xlim(min(calendar) - pad, max(calendar) + pad)
    values = btc_y
    low, high = min(values), max(values)
    span = (high - low) or 1
    right.set_ylim(low - span * .08, high + span * .08)
    right.spines["top"].set_visible(False)
    right.spines["left"].set_visible(False)
    right.yaxis.set_major_formatter(StrMethodFormatter("{x:.1f}x"))
    for label in right.get_yticklabels():
        label.set_family("DejaVu Sans Mono")
        label.set_fontsize(8.5)
        label.set_color(GRAY)
    fig.text(.065, .022,
             "Sources  Federal Reserve Bank of New York Primary Dealer Statistics (FR 2004 weekly, as of Wednesday, "
             "released the following Thursday 4:15 PM ET (+8 days)), U.S. Department of the Treasury\n"
             "Investor Class Auction Allotments (released twice monthly, after the issue date) and Treasury Fiscal Data "
             "auction results. Shares are value-weighted by month; repo weeks with unpublished\n"
             "legs are omitted. Dotted verticals mark FR 2004 form breaks; positioning history begins with the April 2013 form.",
             fontsize=8.0, color=GRAY, va="bottom", linespacing=1.4)
    return fig


def render(snapshot, out):
    """Write the 2x PNG and return it with a layout report."""
    fig = build(snapshot)
    report = layout_report(fig)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=200, format="png", facecolor=BG)
    return out, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    path, report = render(json.loads(args.snapshot.read_text(encoding="utf-8")), args.out)
    print(path)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
