"""Buyer-grade editorial chart for the BDC fair-value and PIK regime series."""

from datetime import date, timedelta
import json

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.ticker import StrMethodFormatter

from private_credit.edgar import HERE

PAPER = {"bg": "#FBF6EE", "ink": "#171614", "primary": "#9B2C2C", "secondary": "#234E70", "border": "#DDD4C6"}
BG, INK, RED, BLUE, BORDER = (PAPER[key] for key in ("bg", "ink", "primary", "secondary", "border"))
GRAY = "#60594F"
EPISODES = (
    ("2022-23 rate-hike markdowns", date(2022, 3, 1), date(2023, 7, 31)),
    ("2025-26 private credit stress", date(2025, 4, 1), date(2026, 9, 30)),
)
MIN_ISSUERS = 4  # Quarters with fewer reporting issuers are left out of the plotted aggregate.

matplotlib.rcParams.update({
    "font.family": "DejaVu Sans", "text.color": INK, "axes.labelcolor": INK,
    "axes.facecolor": BG, "axes.edgecolor": BORDER, "axes.spines.top": False, "axes.spines.right": False,
    "xtick.color": GRAY, "ytick.color": GRAY, "grid.color": BORDER, "grid.linewidth": .6,
    "axes.titlepad": 22, "axes.titlesize": 12, "axes.titleweight": "bold",
})


def axis(ax, title, yformat):
    ax.set_title(title, loc="left")
    ax.grid(axis="y")
    ax.set_axisbelow(True)
    ax.yaxis.set_major_formatter(StrMethodFormatter(yformat))
    for label in ax.get_xticklabels() + ax.get_yticklabels():
        label.set_family("DejaVu Sans Mono")
        label.set_fontsize(9)


def full_ylim(ax, values, pad_fraction=.14, floor=None, ceiling=None):
    """Set the y-axis to the true data minimum and maximum plus headroom, never clipping.

    Ticks that would sit on the bottom or top edge are dropped so that the lowest y label
    never collides with the first year label.
    """
    low, high = min(values), max(values)
    if floor is not None:
        low = min(low, floor)
    if ceiling is not None:
        high = max(high, ceiling)
    if floor is None:
        low = min(low, 0)
    span = high - low or abs(high) or 1
    ax.set_ylim(low - pad_fraction * span, high + pad_fraction * span)
    bottom, top = ax.get_ylim()
    edge = .045 * (top - bottom)
    ax.set_yticks([tick for tick in ax.get_yticks() if bottom + edge < tick < top - edge])


def trace(ax, rows, key, color, width, style, label):
    xs = [date.fromisoformat(row["date"]) for row in rows]
    ys = [row[key] for row in rows]
    ax.plot(xs, ys, color=color, lw=width, ls=style, label=label, solid_capstyle="round")


def band(ax, rows, color):
    xs = [date.fromisoformat(row["date"]) for row in rows]
    ax.fill_between(xs, [row["issuer_min"] for row in rows], [row["issuer_max"] for row in rows],
                    color=color, alpha=.16, lw=0, label="Issuer min-max", zorder=0)


def episodes(ax, start, end):
    for i, (name, open_, close) in enumerate(EPISODES):
        close = min(close, end)
        if open_ > end:
            continue
        ax.axvspan(open_, close + timedelta(days=1), color=(BLUE, RED)[i], alpha=.10, lw=0, zorder=0)
        mid = open_ + (close - open_) / 2
        ax.text(mid, .975, name, transform=ax.get_xaxis_transform(), ha="center", va="top", fontsize=8.6,
                color=INK, bbox=dict(facecolor=BG, edgecolor="none", alpha=.9, pad=1.8))


def build_figure(snapshot):
    """Compose the two-panel chart from a snapshot; rendering to PNG happens in render()."""
    as_of = snapshot["as_of"]
    fv = snapshot["indicators"]["private_credit_bdc_fv_to_cost"]
    pik = snapshot["indicators"]["private_credit_bdc_pik_share"]
    fig = Figure(figsize=(11.8, 9.0), facecolor=BG)
    FigureCanvasAgg(fig)
    fig.add_artist(Line2D([.064, .957], [.958, .958], transform=fig.transFigure, color=INK, linewidth=1.44))
    fig.text(.064, .922, "Private credit marks and PIK income across eight BDCs",
             family="DejaVu Serif", fontsize=24, weight="bold", va="top")
    fig.text(.065, .868, "Fair value / cost and PIK share  /  XBRL vintages through "
             f"{as_of}", fontsize=10, color=GRAY)
    grid = fig.add_gridspec(2, 1, left=.085, right=.957, top=.80, bottom=.19, hspace=.42, height_ratios=[1, 1])
    start, end = date(2021, 10, 1), date(max(2026, int(as_of[:4])) + 1, 1, 1)
    panels = (
        (fig.add_subplot(grid[0]), fv, "Portfolio fair value / amortized cost, %  (below 100% = broad loan markdowns)", RED, 100.),
        (fig.add_subplot(grid[1]), pik, "PIK income / total investment income, %  (interest paid with more debt, not cash)", BLUE, None),
    )
    trough_note = ""
    notes = []
    legend_ax = None
    for ax, all_rows, title, color, reference in panels:
        rows = [row for row in all_rows if row.get("sufficient_coverage", row["n_issuers"] >= MIN_ISSUERS)]
        ax.set_xlim(start, end)
        if rows:
            episodes(ax, start, end)
            band(ax, rows, color)
            trace(ax, rows, "equal_weight_mean", color, 1.1, "--", "Equal-weight mean")
            trace(ax, rows, "value", color, 2.4, "-", "Aggregate, dollar-weighted")
            if reference is not None:
                ax.axhline(reference, color=GRAY, ls=":", lw=1)
            lows = [row["issuer_min"] for row in rows] + [row["value"] for row in rows] + [row["equal_weight_mean"] for row in rows]
            highs = [row["issuer_max"] for row in rows] + [row["value"] for row in rows] + [row["equal_weight_mean"] for row in rows]
            full_ylim(ax, lows + highs, floor=reference, ceiling=reference, pad_fraction=.18)
            if reference is not None:
                trough = min(rows, key=lambda row: row["value"])
                ax.scatter(date.fromisoformat(trough["date"]), trough["value"], s=46, facecolor=BG, edgecolor=INK,
                           linewidth=1.3, zorder=5)
                trough_note = f"Trough: {trough['value']:.1f}% in {trough['quarter']} (circled)."
            last = rows[-1]
            notes.append(f"{last['quarter']}: {last['value']:.1f}% aggregate, {last['n_issuers']} issuers, filed {last['filed']}")
        else:
            full_ylim(ax, [0, 1])
            notes.append("no observations")
        ax.xaxis.set_major_locator(mdates.YearLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        ax.set_xticks([date(year, 1, 1) for year in range(start.year + 1, end.year + 1)])
        axis(ax, title, "{x:.0f}%")
        legend_ax = legend_ax or ax
    handles, labels = legend_ax.get_legend_handles_labels()
    fig.legend(handles, labels, frameon=False, loc="upper right", bbox_to_anchor=(.957, .886), ncol=3,
               handlelength=1.7, columnspacing=1.1, fontsize=8.3)
    lag = snapshot["filing_lag_days"]
    fig.text(.065, .132, "Latest plotted point  /  fair value to cost: " + notes[0] + "  /  PIK share: " + notes[1],
             fontsize=8.8, color=INK)
    fig.text(.065, .022,
             "Source  SEC EDGAR Company Facts, 10-Q and 10-K XBRL at the filing date that first reports each quarter, for ARCC, OBDC, BXSL, FSK,\n"
             f"GBDC, MAIN, HTGC and PSEC. Cutoff {as_of}. {trough_note} Structured XBRL for BDC financial statements (17 CFR 229.601) reaches\n"
             "Company Facts with the FY2021 and FY2022 filings, so the series starts with the December 2021 balance sheets; earlier quarters are absent\n"
             f"from the source and never interpolated (the 2020 COVID shock therefore lies before coverage). Publication lag: 10-Q {lag['10-Q']['min']}-"
             f"{lag['10-Q']['max']} days (median {lag['10-Q']['median']:.0f}),\n"
             f"10-K {lag['10-K']['min']}-{lag['10-K']['max']} days (median {lag['10-K']['median']:.0f}); staggered year-ends (PSEC June, GBDC September) "
             f"complete in November and February. Quarters with fewer than {MIN_ISSUERS} issuers are\n"
             "omitted. PIK covers issuers that tag a PIK line (MAIN and most BXSL periods do not). Shaded: 2022 rate-hike markdowns and 2025-26 private credit stress.",
             fontsize=8, color=GRAY, va="bottom", linespacing=1.42)
    return fig


def render(snapshot, out):
    """Save the chart at 2x resolution (11.8 by 7.9 inches at 200 dpi) and return its path."""
    fig = build_figure(snapshot)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "private-credit-bdc-fair-value-and-pik.png"
    fig.savefig(path, dpi=200, format="png", facecolor=BG)
    return path

