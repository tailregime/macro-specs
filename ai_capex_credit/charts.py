"""Standalone editorial charts and a single-file HTML research card."""

from base64 import b64encode
from datetime import date, timedelta
from html import escape
import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.ticker import StrMethodFormatter
from PIL import Image

from ai_capex_credit.analysis import HORIZON, OFFSETS, quarter_label
from ai_capex_credit.options import PRICING_MODEL
from ai_capex_credit.sources import HERE, load_json, write_bytes

PAPER = {"bg": "#FBF6EE", "ink": "#171614", "primary": "#9B2C2C", "secondary": "#234E70", "border": "#DDD4C6"}
BG, INK, RED, BLUE, BORDER = (PAPER[key] for key in ("bg", "ink", "primary", "secondary", "border"))
GRAY = "#60594F"
COLORS = {
    "ORCL": RED, "MSFT": "#4F6D60", "GOOGL": "#805A25", "META": "#735F81", "AMZN": "#537888",
    "big5": BLUE, "big4": "#393A33", "coreweave": BLUE,
}
LABELS = {"big5": "Big 5", "big4": "Big 4 ex Oracle", "oracle": "Oracle", "coreweave": "CoreWeave",
          "microsoft": "Microsoft", "alphabet": "Alphabet", "meta": "Meta", "amazon": "Amazon"}
CDS_TICKERS = {"oracle": "ORCL", "microsoft": "MSFT", "alphabet": "GOOGL", "meta": "META", "amazon": "AMZN"}

matplotlib.rcParams.update({
    "font.family": "DejaVu Sans", "text.color": INK, "axes.labelcolor": INK,
    "axes.facecolor": BG, "axes.edgecolor": BORDER, "axes.spines.top": False, "axes.spines.right": False,
    "xtick.color": GRAY, "ytick.color": GRAY, "grid.color": BORDER, "grid.linewidth": .6,
    "axes.titlepad": 10, "axes.titlesize": 12, "axes.titleweight": "bold",
})


def figure(title, subtitle, footer, ratios, *, bottom=.123, hspace=.52):
    fig = Figure(figsize=(11.8, 8.6 if len(ratios) < 4 else 10.2), facecolor=BG)
    fig.add_artist(Line2D([.064, .957], [.958, .958], transform=fig.transFigure, color=INK, linewidth=1.44))
    fig.text(.064, .922, title, family="DejaVu Serif", fontsize=24, weight="bold", va="top")
    fig.text(.065, .852, subtitle, fontsize=10, color=GRAY)
    fig.text(.065, .045, footer, fontsize=8.5, color=GRAY, va="bottom", linespacing=1.45)
    grid = fig.add_gridspec(len(ratios), 1, left=.1, right=.951, top=.80, bottom=bottom,
                           hspace=hspace, height_ratios=ratios)
    return fig, [fig.add_subplot(grid[i]) for i in range(len(ratios))]


def axis(ax, title, yformat="{x:,.0f}"):
    ax.set_title(title, loc="left")
    ax.grid(axis="y")
    ax.set_axisbelow(True)
    ax.set_ymargin(.12)
    ax.yaxis.set_major_formatter(StrMethodFormatter(yformat))
    for label in ax.get_xticklabels() + ax.get_yticklabels():
        label.set_family("DejaVu Sans Mono")
        label.set_fontsize(9)


def month_ticks(ax):
    ax.xaxis.set_major_locator(mdates.MonthLocator(interval=4))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %y"))


def legend(ax, columns):
    handles, labels = ax.get_legend_handles_labels()
    if labels:
        ax.legend(handles, labels, frameon=False, loc="lower right", bbox_to_anchor=(1.01, 1.015),
                  ncol=columns, handlelength=1.6, columnspacing=1.0, fontsize=8.3)


def note(ax, title, body):
    ax.set_axis_off()
    ax.text(0, .82, title, transform=ax.transAxes, fontsize=12, weight="bold", va="top")
    ax.text(0, .50, body, transform=ax.transAxes, fontsize=10, color=GRAY, linespacing=1.5, va="top")


def chart_cloud(groups, as_of):
    fig, axes = figure(
        "AI buildout is testing cash generation",
        "Five hyperscalers  /  Fiscal quarter ends grouped by calendar quarter",
        f"Source  SEC EDGAR Company Facts, original filing vintages through {as_of}.\n"
        "Complete cohorts only. CapEx is cash PP&E purchases. Intensities require positive operating cash flow.",
        [1, 1],
    )
    periods = list(groups)
    dates = [date(int(period[:4]), *[(3, 31), (6, 30), (9, 30), (12, 31)][int(period[-1]) - 1])
             for period in periods]
    for ax, key, title, factor in (
        (axes[0], "capex_ocf_pct", "Cash CapEx / operating cash flow, %", 1),
        (axes[1], "fcf_usd", "Free cash flow, USD billions", 1e9),
    ):
        if not periods:
            note(ax, title, "SEC inputs unavailable.")
            continue
        for ticker in ("MSFT", "GOOGL", "META", "AMZN", "ORCL", "big4", "big5"):
            values = []
            for row in groups.values():
                item = row.get(ticker, {}) if ticker.startswith("big") else row["issuers"].get(ticker, {})
                value = item.get(key)
                values.append(float("nan") if value is None else value / factor)
            ax.plot(dates, values, label=LABELS.get(ticker, ticker), color=COLORS[ticker],
                    lw=2.2 if ticker in {"ORCL", "big4", "big5"} else 1.25,
                    ls="--" if ticker == "big4" else "-")
        ax.axhline(80 if factor == 1 else 0, color=GRAY, ls=":", lw=1)
        ax.set_xticks([date(year, 1, 1) for year in range(dates[0].year, dates[-1].year + 1)],
                      [str(year) for year in range(dates[0].year, dates[-1].year + 1)])
        ax.set_xlim(date(dates[0].year, 1, 1) - timedelta(days=10), dates[-1] + timedelta(days=35))
        axis(ax, title)
        legend(ax, 7)
    return fig


def chart_credit(result, cds, private):
    options = result["options"]
    oas = result.get("internal_oas", {})
    fig, axes = figure(
        "AI infrastructure credit bifurcation",
        f"Five-year single-name CDS observations  /  Basis points  /  Cutoff {result['as_of']}",
        "Source  Open-Sourced Rates Observatory, irates.today, using SEC security-based swap disclosures via DTCC.\n"
        "Dots show valid print dates. Segments connect observations across gaps. No quote or spread is inferred on blank dates.",
        [1, 1, 1] + ([1] if oas else []),
    )
    all_dates = [date.fromisoformat(row["date"]) for rows in cds.values() for row in rows]
    for ax, names, title in (
        (axes[0], ("oracle", "coreweave"), "Leveraged cloud"),
        (axes[1], ("microsoft", "alphabet", "meta", "amazon"), "Hyperscaler peers"),
    ):
        for name in names:
            rows = cds.get(name, [])
            if rows:
                ax.plot([date.fromisoformat(row["date"]) for row in rows], [row["bp"] for row in rows],
                        label=LABELS[name], color=COLORS[CDS_TICKERS.get(name, name)], marker=".",
                        ms=3, lw=1.15)
        if ax.lines:
            pad = max(timedelta(days=3), (max(all_dates) - min(all_dates)) * .025)
            ax.set_xlim(min(all_dates) - pad, max(all_dates) + pad)
            month_ticks(ax)
            axis(ax, title)
            legend(ax, 4)
        else:
            note(ax, title, "No valid five-year prints in the frozen snapshot.")
    if oas:
        ax = axes[2]
        for i, (name, rows) in enumerate(oas.items()):
            ax.plot([date.fromisoformat(row["date"]) for row in rows], [row["bp"] for row in rows],
                    label=name, color=[BLUE, GRAY, RED][i])
        month_ticks(ax)
        axis(ax, "ICE BofA corporate OAS, bp · ICE Data Indices via FRED · internal use")
        legend(ax, 3)
    ax = axes[-1]
    title = "ORCL June 2027 implied volatility smile"
    basis = f"{PRICING_MODEL} IV (bid/ask midpoint)"
    if not options:
        reason = "No authorized quote snapshot is available." if private else "Authorized Nasdaq observations are required for this panel."
        note(ax, title, f"{basis}\n{reason}\n80/120, 65/ATM and 50/ATM skew values are unavailable in this card.")
    else:
        for side, color in (("put", RED), ("call", BLUE)):
            rows = [row for row in options["smile"][side] if 50 <= row["moneyness_pct"] <= 120]
            ax.plot([row["moneyness_pct"] for row in rows], [row["iv_pct"] for row in rows], marker=".",
                    lw=1.4, ms=4, label=side.title(), color=color)
        ax.set_xlim(49, 121)
        ax.set_xticks(range(50, 121, 10), [f"{k}%" for k in range(50, 121, 10)])
        panel_title = f"{title} · {options['expiry']}"
        axis(ax, panel_title, "{x:.0f}%")
        ax.set_title(panel_title, loc="left", pad=17)
        ax.text(0, 1.015, f"{basis} · Strike / spot on x-axis", transform=ax.transAxes, va="bottom",
                fontsize=8.5, color=GRAY)
        legend(ax, 2)
    return fig


def cycle_window(cycle):
    start, end = (date.fromisoformat(cycle[key]) for key in ("start", "end"))
    return quarter_label(start) if start == end else f"{quarter_label(start)}–{quarter_label(end)}"


def chart_chip_calendar(ax, calendar, as_of):
    quarters = calendar["quarters"]
    dates = [date.fromisoformat(row["end"]) for row in quarters]
    margins = ("gross_margin_pct", "operating_margin_pct", "nvda_gross_margin_pct")
    if not any(row[key] is not None for row in quarters for key in margins):
        note(ax, "Semiconductor margins", "No complete margin observations in the frozen snapshot.")
        return False
    for key, label, color, style, width in (
        ("gross_margin_pct", "Aggregate gross", RED, "-", 2.4),
        ("operating_margin_pct", "Aggregate operating", BLUE, "-", 2.4),
        ("nvda_gross_margin_pct", "NVDA gross", GRAY, "--", 1.25),
    ):
        values = [row[key] if row[key] is not None else float("nan") for row in quarters]
        ax.plot(dates, values, label=label, color=color, ls=style, lw=width, alpha=.78 if style == "--" else 1)
    for i, cycle in enumerate(calendar["contractions"]):
        start, end = (date.fromisoformat(cycle[key]) for key in ("start", "end"))
        boundary = (start.replace(day=1, month=start.month - 2), end + timedelta(days=1))
        ax.axvspan(*boundary, color=RED, alpha=.11, lw=0,
                   label="Operating income down YoY" if i == 0 else None, zorder=0)
        if cycle["n_quarters"] < 2:
            continue
        lead = cycle["peak_filing_lead_months"]
        lead_days = cycle["peak_filing_lead_days"]
        if lead is None:
            timing = "Peak unavailable"
        elif lead_days == 0:
            timing = "Same date · 0.00 mo"
        else:
            timing = f"Peak {'leads' if lead_days > 0 else 'lags'} {lead:+.2f} mo".replace("-", "−")
        marker = "" if cycle["onset_observed"] else "*"
        ax.text(boundary[0] + (boundary[1] - boundary[0]) / 2, .037, f"{cycle_window(cycle)}{marker}\n{timing}",
                transform=ax.get_xaxis_transform(), fontsize=8.1, color=INK, ha="center", va="bottom",
                bbox=dict(facecolor=BG, edgecolor="none", alpha=.86, pad=2.1))
        for row in quarters:
            if row["end"] == cycle["peak_end"]:
                ax.scatter(date.fromisoformat(row["end"]), row["gross_margin_pct"], s=24,
                           facecolor=BG, edgecolor=RED, linewidth=1.25, zorder=4)
                break
    floor, ceiling = ax.get_ylim()
    ax.set_ylim(min(-17, floor - 15), max(81, ceiling))
    ax.set_xlim(date(2010, 1, 1), date(max(2010, int(as_of[:4])) + 1, 1, 1))
    ax.xaxis.set_major_locator(mdates.YearLocator(2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    axis(ax, "Six-chip margin cycle", "{x:.0f}%")
    legend(ax, 4)
    return any(not cycle["onset_observed"] and cycle["n_quarters"] >= 2 for cycle in calendar["contractions"])


def chart_material_rollovers(fig, ax, material):
    summary = material["gm_trajectory_summary"]
    title = f"Issuer rollovers ≥{material['threshold_pp'] * 100:.0f} bp · {material['n_confirmed']} episodes"
    if not summary:
        note(ax, title, "No material rollovers in the frozen snapshot.")
        return
    bounds = ax.get_position()
    ax.set_position([bounds.x0, bounds.y0, bounds.width * .68, bounds.height])
    values = {key: [summary.get(str(step), {}).get(key, float("nan")) for step in OFFSETS]
              for key in ("p25", "median", "p75")}
    ax.fill_between(OFFSETS, values["p25"], values["p75"], color=BLUE, alpha=.22, label="Middle 50% (IQR)")
    ax.plot(OFFSETS, values["median"], color=RED, lw=2.5, marker="o", ms=4, label="Median")
    ax.axhline(0, lw=.9, color=GRAY, ls=":")
    ax.axvline(0, lw=.9, color=GRAY, ls=":")
    ax.set_xlim(OFFSETS.start - .3, HORIZON + .3)
    ticks = [f"{f'Q{step:+}' if step else 'Peak'}\nn={summary.get(str(step), {}).get('n', 0)}" for step in OFFSETS]
    ax.set_xticks(list(OFFSETS), ticks)
    axis(ax, title, "{x:.0f} pp")
    legend(ax, 2)

    troughs = []
    for event in material["episodes"]:
        delta, step = min(
            (obs["gm_delta_pp"], int(step)) for step, obs in event["trajectory"].items()
            if int(step) > 0 and obs["gm_delta_pp"] is not None
        )
        troughs.append((delta, step, event["issuer"], event["peak_end"]))
    side = fig.add_axes([bounds.x0 + bounds.width * .73, bounds.y0, bounds.width * .27, bounds.height])
    side.set_axis_off()
    side.text(0, .98, "Deepest post-peak declines", weight="bold", fontsize=10, va="top")
    side.text(0, .84, "One episode per issuer · trough within four quarters", color=GRAY, fontsize=7.6, va="top")
    seen = set()
    for delta, step, ticker, peak in sorted(troughs):
        if ticker in seen:
            continue
        seen.add(ticker)
        peak_date = date.fromisoformat(peak).strftime("%b %Y")
        y = .75 - .16 * len(seen)
        side.text(0, y, f"{ticker:<4}  {peak_date}  Q+{step}", family="DejaVu Sans Mono", fontsize=8.5, va="center")
        side.text(1, y, f"{delta:.1f} pp".replace("-", "−"), color=RED, ha="right", va="center", weight="bold",
                  fontsize=9)
        if len(seen) == 4:
            break


def chart_chips(study, calendar, as_of):
    fig, axes = figure(
        "Chip margins and profit contractions",
        "Six U.S. chipmakers on the calendar  /  Gross-margin change around material issuer peaks",
        "",
        [1.55, 1], bottom=.156, hspace=.42,
    )
    fig.set_size_inches(11.8, 9.0)
    left_censored = chart_chip_calendar(axes[0], calendar, as_of)
    chart_material_rollovers(fig, axes[1], study["material"])
    foot = (
        f"Source  SEC EDGAR Company Facts, original filings through {as_of}. Aggregate margins use summed dollars.\n"
        "Circles mark the highest gross margin in the four quarters before through the first observed contraction."
    )
    if left_censored:
        foot += "\n* Earlier six-chip year-over-year coverage is missing. Lead compares the peak and first observed contraction filings."
    fig.text(.065, .036, foot, fontsize=8.3, color=GRAY, va="bottom", linespacing=1.45)
    return fig


def fmt(value, suffix="", digits=1):
    return "—" if value is None else f"{value:,.{digits}f}{suffix}"


def table(headers, rows):
    head = "".join(f"<th scope='col'>{escape(label)}</th>" for label in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def dollars(value):
    return fmt(None if value is None else value / 1e9)


def cloud_detail(result):
    findings = result["cloud_findings"]
    headline = ""
    if findings["complete_big5"]:
        period = list(findings["complete_big5"])[-1]
        latest_big5 = findings["complete_big5"][period]["fcf_usd"]
        latest_big4 = result["cloud_groups"][period]["big4"]["fcf_usd"]
        headline = (f"<p><strong>{period} was the latest complete Big 5 quarter.</strong> "
                    f"Combined FCF was USD {dollars(latest_big5)} billion and FCF excluding Oracle was "
                    f"USD {dollars(latest_big4)} billion.</p>")
    breaches = table(("Issuer", "Quarterly FCF below zero", "Cash CapEx / OCF above 80%"),
                     [(name, ", ".join(row["negative_fcf"]) or "—", ", ".join(row["capex_above_80_pct"]) or "—")
                      for name, row in findings["issuers"].items()])
    latest = {}
    for group in result["cloud_groups"].values():
        latest.update(group["issuers"])
    leases = []
    for name, row in latest.items():
        source = row.get("lease_note_source")
        commitment = row.get("uncommenced_lease_usd")
        if commitment is None:
            commitment = row.get("uncommenced_operating_usd", row.get("uncommenced_finance_usd"))
        cell = dollars(commitment)
        if source:
            cell = f"<a href='{escape(source, quote=True)}'>{cell}</a>"
        leases.append((name, row["end"], dollars(row["operating_lease_usd"]), dollars(row["finance_lease_usd"]),
                       dollars(row["combined_lease_usd"]), cell))
    lease_table = table(("Issuer", "Fiscal end", "Operating", "Finance", "Recognized total", "Uncommenced"), leases)
    return (
        f"{headline}<h3>Threshold breaches in 2025–26</h3>{breaches}"
        f"<h3>Latest lease disclosures, USD billions</h3>{lease_table}"
        "<p class='small'>Uncommenced amounts are filing-note disclosures with issuer-specific scope. "
        "Figures are shown separately from discounted balance-sheet liabilities. A dash indicates unavailable data.</p>"
    )


def credit_detail(result):
    gaps = result["credit"]["same_day_gaps"]
    details = table(("Builder less peer", "Shared dates", "Median, bp", "Latest shared date", "Latest, bp"),
                    [(key.replace("_minus_", " / ").title(), row["n"], fmt(row["median_bp"]),
                      row["latest_day"], fmt(row["latest_bp"])) for key, row in gaps.items()])
    options = result["options"]
    if options:
        details += "<h3>ORCL tail skew, volatility points</h3>" + table(("Measure", "Value"), [
            ("80% put − 120% call", fmt(options["put80_minus_call120_vol_pp"])),
            ("65% put − ATM put", fmt(options["put65_minus_atm_put_vol_pp"])),
            ("50% put − ATM put", fmt(options["put50_minus_atm_put_vol_pp"])),
        ])
    return details


def chip_detail(result):
    study = result["study"]
    material = study["material"]
    summary = table(
        ("Confirming drop", "Peaks", "Scored", "Hits", "False alarms", "Already contracting", "Censored",
         "Median lead from peak, mo", "Median lead from confirmation, mo", "Hit contractions filed after / same day / before confirmation"),
        [(f"{label} ≥{sample['threshold_pp'] * 100:.0f} bp", sample["n_confirmed"], sample["n_scored"],
          f"{sample['counts']['hit']} ({fmt(sample['hit_rate_pct'], '%')})",
          f"{sample['counts']['false_alarm']} ({fmt(sample['false_alarm_pct'], '%')})",
          sample["counts"]["already_contracting"], sample["counts"]["censored"],
          fmt(sample["median_hit_peak_lead_months"], digits=2), fmt(sample["median_hit_filing_lead_months"], digits=2),
          f"{sample['hits_known_after_confirmation']} / {sample['hits_known_on_confirmation']} / "
          f"{sample['hits_known_before_confirmation']}")
         for label, sample in (("Full study", study), ("Material", material))],
    )
    cycles = table(("Contraction window", "Aggregate gross-margin peak", "Peak filed", "Contraction filed",
                    "Lead, days", "Lead, mo"),
                   [(cycle_window(cycle) + (" (first observed)" if not cycle["onset_observed"] else ""),
                     cycle["peak_end"] or "—", cycle["peak_filed"] or "—", cycle["contraction_filed"],
                     fmt(cycle["peak_filing_lead_days"], digits=0), fmt(cycle["peak_filing_lead_months"], digits=2))
                    for cycle in result["chip_calendar"]["contractions"]])
    coverage = table(("Issuer", "First quarter", "Last quarter", "Usable GM quarters"),
                     [(ticker, info["first"], info["last"], info["gm_quarters"])
                      for ticker, info in result["chip_coverage"].items()])
    episodes = ""
    for label, sample in (("All event episodes", study), ("Material event episodes", material)):
        details = table(("Issuer", "Peak", "Signal available", "Outcome", "Turn", "Peak lead, mo", "Filing lead, days"),
                        [(event["issuer"], event["peak_end"], event["confirmation_filed"],
                          event["outcome"].replace("_", " ").title(), event["turn_end"] or "—",
                          fmt(event["peak_lead_months"], digits=2), fmt(event["filing_lead_days"], digits=0))
                         for event in sample["episodes"]])
        episodes += f"<details><summary>{label}</summary>{details}</details>"
    return (
        f"<h3>Aggregate contraction windows</h3>{cycles}"
        "<p class='small'>The fiscal quarter is assigned to the nearest calendar quarter end. "
        "The two aggregate margins divide summed gross profit or operating income by summed revenue for all six issuers. "
        "Aggregate filing dates use the last constituent filing required for each observation. "
        "Peak timing is retrospective and looks back up to four calendar quarters, including the contraction's onset.</p>"
        f"<h3>Issuer signal results</h3>{summary}"
        "<p class='small'>Filing lead equals the turn filing date minus the date all peak and confirmation quarters were available. "
        "The median includes same-day and negative leads. "
        f"Among full-study peaks with decelerating YoY margins, {study['yoy_decelerating_hits']} of "
        f"{study['yoy_decelerating_scored']} scored peaks hit.</p>{episodes}"
        f"<details><summary>Coverage of filing history</summary>{coverage}</details>"
    )


def compact_png(png):
    buffer = io.BytesIO()
    with Image.open(io.BytesIO(png)) as original:
        chart = original.convert("RGB")
        chart.thumbnail((1300, 1300), Image.Resampling.LANCZOS)
        chart.quantize(colors=128).save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render(result, cds, out, *, private):
    as_of = result["as_of"]
    charts = [
        ("A-Hyperscaler-cash-flow", "Cash CapEx intensity and free cash flow by issuer",
         chart_cloud(result["cloud_groups"], as_of), cloud_detail(result)),
        ("B-Credit-bifurcation", "Daily CDS prints for cloud infrastructure issuers and hyperscalers",
         chart_credit(result, cds, private), credit_detail(result)),
        ("C-Chip-margin-lead", "Calendar semiconductor margins and material issuer rollover event study",
         chart_chips(result["study"], result["chip_calendar"], as_of), chip_detail(result)),
    ]
    sections = []
    stamp = as_of.replace("-", "")
    for label, alt, fig, detail in charts:
        buffer = io.BytesIO()
        fig.savefig(buffer, dpi=200, format="png", facecolor=BG)
        png = buffer.getvalue()
        write_bytes(out / f"{stamp}-{label}.png", png)
        embed = b64encode(compact_png(png)).decode("ascii")
        sections.append(f"<section><img width='1180' height='{int(fig.get_figheight() * 100)}' "
                        f"src='data:image/png;base64,{embed}' alt='{escape(alt)}'>{detail}</section>")
    title = "AI CapEx and Credit"
    body = f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{color-scheme:light;background:{BG};color:{INK};font:16px/1.55 system-ui,sans-serif}}
body {{margin:0}} main {{max-width:1150px;margin:auto;padding:34px clamp(16px,4vw,50px) 50px}}
header {{border-top:2px solid {INK};padding-top:18px}} h1,h3 {{font-family:Georgia,serif}}
h1 {{font-size:clamp(2.4rem,6vw,4.2rem);margin:0;line-height:1.04}} h3 {{margin:24px 0 8px}}
.date,.small {{color:{GRAY};font-size:.9rem}} section {{border-bottom:1px solid {BORDER};padding:0 0 30px;margin:0 0 28px}}
img {{display:block;width:100%;height:auto}} .scroll {{overflow-x:auto}}
table {{border-collapse:collapse;width:100%;font: .85rem/1.5 ui-monospace,monospace;font-variant-numeric:tabular-nums}}
th,td {{text-align:left;border-bottom:1px solid {BORDER};padding:7px 8px;vertical-align:top}}
th {{color:{BLUE}}} summary {{cursor:pointer;font-weight:600;padding:8px 0}} a {{color:{BLUE}}}
</style>
<main><header><h1>{title}</h1><p class="date">Filing cutoff {as_of} · {"Internal market-data copy" if private else "Public-source research card"}</p></header>
{''.join(sections)}</main></html>
"""
    path = out / f"{stamp}-AI-CapEx-and-Credit.html"
    write_bytes(path, body.encode())
    return path
