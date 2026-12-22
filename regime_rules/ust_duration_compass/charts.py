"""Static 1440 x 900 layouts at two device pixels per layout pixel."""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter
import numpy as np
import pandas as pd
from .research import ROOT, run, metrics
from .model import GEARS, TIMING_FLOOR, ATTACK_SUM, LONG_SUM

BLUE, GRAY, INK, GRID = "#1D4ED8", "#64748B", "#0F172A", "#E2E8F0"
plt.rcParams.update(
    {
        "font.family": "DejaVu Sans Mono",
        "font.size": 10,
        "axes.edgecolor": GRID,
        "xtick.color": GRAY,
        "ytick.color": GRAY,
        "axes.labelcolor": GRAY,
        "text.color": INK,
    }
)


def note(fig, x, y, s, size=11, color=INK, bold=False):
    fig.text(
        x,
        y,
        s,
        fontsize=size,
        color=color,
        weight="bold" if bold else "normal",
        va="center",
    )


def page(number, title, subtitle):
    fig = plt.figure(figsize=(14.4, 9), facecolor="#F8FAFC")
    note(
        fig,
        0.05,
        0.95,
        "TAILREGIME     /     U.S. TREASURIES                                      RULE  01      /      "
        + number,
        11,
        BLUE,
        True,
    )
    note(fig, 0.05, 0.89, title, 21, INK, True)
    note(fig, 0.05, 0.836, subtitle, 11, GRAY)
    note(
        fig,
        0.05,
        0.036,
        "Federal Reserve H.15   /   BLS via ALFRED     |     Synthetic par curves     |     Historical research only",
        10,
        GRAY,
    )
    return fig


def save(fig, name):
    fig.savefig(ROOT / f"ust_compass_{name}_2x.png", dpi=200)
    plt.close(fig)


def performance(frame):
    end = str(frame.index[-1].date())
    fig = page(
        "01",
        "Treasury duration  /  net wealth and drawdown",
        f"2016-01 to {end}    Monthly decisions    First close execution    10 bp per change    {frame.switch.sum()} changes",
    )
    for col, part in enumerate([frame, frame.loc["2021":]]):
        x = 0.06 + col * 0.47
        note(
            fig,
            x,
            0.773,
            ["FULL SAMPLE   /   2016 onward", "OUT OF SAMPLE   /   2021 onward"][col],
            12,
            BLUE,
            True,
        )
        nav = (1 + part[["net", 4]]).cumprod()
        dd = nav / nav.cummax().clip(lower=1) - 1
        for j, (y, height, data) in enumerate(
            [(0.55, 0.19, nav), (0.36, 0.16, dd), (0.245, 0.085, part[["gear"]])]
        ):
            ax = fig.add_axes([x, y, 0.335, height])
            ax.grid(axis="y", color=GRID, lw=0.65)
            years = pd.date_range(
                f"{part.index[0].year}-01-01", part.index[-1], freq="YS"
            )
            ax.set_xticks(
                years,
                [str(t.year) for t in years] if j == 2 else [""] * len(years),
                fontsize=8,
            )
            ax.set_xlim(years[0], part.index[-1])
            ax.tick_params(length=0, pad=5, labelsize=8)
            if j == 2:
                ax.step(part.index, part.gear, color=BLUE, lw=1, where="post")
                ax.set(ylim=(0.5, 5.5), yticks=[1, 3, 5])
                ax.text(
                    1.025, 0.5, "GEAR", transform=ax.transAxes, color=GRAY, fontsize=9
                )
                continue
            if j == 1:
                ax.yaxis.set_major_formatter(PercentFormatter(1, 0))
            for k, c in [(4, GRAY), ("net", BLUE)]:
                ax.plot(data.index, data[k], color=c, lw=1.25 if k == 4 else 1.65)
            levels = (data.iloc[-1] - ax.get_ylim()[0]) / np.ptp(ax.get_ylim())
            for pos, k in enumerate(levels.sort_values().index):
                level = float(np.clip(levels[k], 0.16, 0.84))
                if abs(levels.iloc[0] - levels.iloc[1]) < 0.32:
                    level = np.clip(levels.mean(), 0.32, 0.68) + (
                        -0.16 if pos == 0 else 0.16
                    )
                c = BLUE if k == "net" else GRAY
                label = "Compass" if k == "net" else "7-10Y"
                val = data[k].iloc[-1]
                ax.text(
                    1.027,
                    level,
                    label + "\n" + (f"{val:.1%}" if j else f"{val:.3f}"),
                    transform=ax.transAxes,
                    va="center",
                    color=c,
                    fontsize=9,
                )
    for x, part, label in zip(
        [0.06, 0.375, 0.69],
        [frame.loc[:"2020"], frame.loc["2021":], frame],
        ["IS 2016-20", "OOS 2021+", "FULL"],
    ):
        stats = metrics(part)
        note(fig, x, 0.18, f"{label:<12}    CAGR      MAX DD", 10, GRAY, True)
        for i, (k, name) in enumerate([("net", "Compass"), (4, "7-10Y"), (5, "10Y+")]):
            note(
                fig,
                x,
                0.149 - 0.03 * i,
                f"{name:<12} {stats.loc[k, 'cagr']:8.2%}   {stats.loc[k, 'mdd']:8.2%}",
                10,
                BLUE if i == 0 else INK,
            )
    save(fig, "nav_drawdown")


def quadrant(history):
    r = history[-1]
    fig = page(
        "02",
        "Five duration gears  /  valuation and timing",
        f"Decision {r['date']}    Valuation {r['valuation']:.2f}    Timing {r['timing']:.2f}    Sum {r['valuation'] + r['timing']:.2f}    G{r['value']}  {r['label']}",
    )
    ax = fig.add_axes([0.085, 0.166, 0.41, 0.59])
    # Exact half-planes avoid interpolated contours crossing the timing floor.
    ax.set(xlim=(0, 100), ylim=(0, 100))
    for threshold, floor, color in (
        (70, 0, "#F1F5F9"),
        (100, 0, "#E2E8F0"),
        (ATTACK_SUM, TIMING_FLOOR, "#DBEAFE"),
        (LONG_SUM, TIMING_FLOOR, "#BFDBFE"),
    ):
        y = np.array([max(floor, threshold - 100), 100])
        ax.fill_betweenx(
            y, threshold - y, 100, color=color, linewidth=0, antialiased=False
        )
        ax.plot(threshold - y, y, color="#94A3B8", lw=0.8)
    ax.axvline(50, ls=":", color=GRAY, lw=0.9)
    ax.axhline(TIMING_FLOOR, ls="--", color=BLUE, lw=1.25)
    ax.scatter(
        [v["valuation"] for v in history],
        [v["timing"] for v in history],
        color=GRAY,
        s=15,
        alpha=0.48,
    )
    ax.scatter(
        r["valuation"], r["timing"], s=140, edgecolor="white", color=BLUE, zorder=5
    )
    for i, (x, y) in enumerate([(12, 11), (21, 64), (34, 82), (57, 87), (84, 89)], 1):
        ax.text(
            x,
            y,
            f"G{i}",
            fontsize=12,
            weight="bold",
            bbox=dict(fc="white", ec="none", alpha=0.9, pad=2),
        )
    ax.set(
        xlabel="Valuation / carry odds",
        ylabel="Macro / momentum timing",
        xticks=range(0, 101, 10),
        yticks=range(0, 101, 10),
    )
    note(fig, 0.085, 0.783, "MONTHLY OBSERVATIONS   /   latest in blue", 11, GRAY, True)
    note(fig, 0.55, 0.758, "TIMING < 50   /   Maximum gear 3", 13, BLUE, True)
    note(
        fig,
        0.55,
        0.707,
        "Gear   Maturity               Sum         Months",
        10,
        GRAY,
        True,
    )
    for i, name in enumerate(GEARS, 1):
        count = sum(v["value"] == i for v in history)
        bound = ["<70", "70 to <100", "100+ *", "130 to <155", "155+"][i - 1]
        note(
            fig,
            0.55,
            0.66 - 0.047 * (i - 1),
            f"G{i}     {name:<23}{bound:<13}{count:>4}",
            10,
            BLUE if r["value"] == i else INK,
            r["value"] == i,
        )
    note(fig, 0.55, 0.422, "* G4 and G5 take priority when timing >= 50.", 10, GRAY)
    note(fig, 0.55, 0.358, "LATEST INPUTS   /   percentage points", 11, BLUE, True)
    for i, ((k, v), name) in enumerate(
        zip(
            r["inputs"].items(),
            [
                "10Y nominal",
                "10Y real",
                "10Y minus 2Y",
                "Unemployment gap",
                "Core CPI YoY change, 3M",
                "10Y change, 3M",
            ],
        )
    ):
        note(
            fig,
            0.55,
            0.31 - i * 0.037,
            f"{name:<26}{v:>7.2f}    {r['contributions'][k]:>6.2f} pts",
            10,
        )
    note(
        fig,
        0.085,
        0.086,
        f"ALFRED  {r['vintage']}    Unemployment  {r['unemployment_period']}    Core CPI  {r['inflation_period']}    Rates  {r['curve_date']}",
        10,
        GRAY,
    )
    save(fig, "quadrant_gearbox")


if __name__ == "__main__":
    history, frame = run()
    performance(frame)
    quadrant(history)
