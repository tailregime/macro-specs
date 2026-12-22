"""Calendar aggregation and descriptive event-study rules."""

from collections import defaultdict
from datetime import date
from itertools import groupby
from statistics import median, quantiles

MONTH_DAYS = 365.25 / 12
HORIZON = 4
THRESHOLD_PP = 1.5
MATERIAL_PP = 2.0
OFFSETS = range(-2, HORIZON + 1)
QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))


def cloud_groups(companies):
    buckets = defaultdict(dict)
    for ticker, rows in companies.items():
        for row in rows:
            day = date.fromisoformat(row["end"])
            period = f"{day.year}-Q{(day.month - 1) // 3 + 1}"
            if ticker in buckets[period]:
                raise ValueError(f"multiple fiscal quarter ends for {ticker} in {period}")
            buckets[period][ticker] = row
    result = {}
    for period, rows in sorted(buckets.items()):
        totals = {}
        for label, required in (("big5", set(companies)), ("big4", set(companies) - {"ORCL"})):
            if not required.issubset(rows) or any(rows[t]["fcf_usd"] is None for t in required):
                continue
            ocf = sum(rows[t]["ocf_usd"] for t in required)
            capex = sum(rows[t]["capex_usd"] for t in required)
            totals[label] = {
                "filed": max(rows[t]["filed"] for t in required),
                "fcf_usd": ocf - capex, "capex_ocf_pct": 100 * capex / ocf if ocf > 0 else None,
            }
        result[period] = {"issuers": rows, **totals}
    return result


def cloud_findings(groups):
    breaches = defaultdict(lambda: {"negative_fcf": [], "capex_above_80_pct": []})
    complete = {}
    for period, row in groups.items():
        if period[:4] not in ("2025", "2026"):
            continue
        for ticker, item in row["issuers"].items():
            record = breaches[ticker]
            if item["fcf_usd"] is not None and item["fcf_usd"] < 0:
                record["negative_fcf"].append(period)
            if item["capex_ocf_pct"] is not None and item["capex_ocf_pct"] > 80:
                record["capex_above_80_pct"].append(period)
        if "big5" in row:
            complete[period] = row["big5"]
    return {"issuers": dict(breaches), "complete_big5": complete}


def contiguous(previous, current):
    return (
        75 <= (date.fromisoformat(current["end"]) - date.fromisoformat(previous["end"])).days <= 110
        and current["fiscal_quarter"] == previous["fiscal_quarter"] % 4 + 1
    )


def offset(rows, index, steps):
    target = index + steps
    if not 0 <= target < len(rows):
        return None
    low, high = sorted((index, target))
    if any(not contiguous(rows[i], rows[i + 1]) for i in range(low, high)):
        return None
    return rows[target]


def contract_at(rows, i):
    prior = offset(rows, i, -4)
    if prior is None:
        return None
    a, b = rows[i]["operating_income_usd"], prior["operating_income_usd"]
    return a < b if None not in (a, b) else None


def gm_yoy_at(rows, i):
    prior = offset(rows, i, -4)
    if prior is None:
        return None
    current_margin, prior_margin = rows[i]["gross_margin_pct"], prior["gross_margin_pct"]
    return current_margin - prior_margin if None not in (current_margin, prior_margin) else None


def months(first, second, field):
    return round((date.fromisoformat(second[field]) - date.fromisoformat(first[field])).days / MONTH_DAYS, 2)


def confirmation(rows, i, threshold):
    peak = rows[i]["gross_margin_pct"]
    prior = offset(rows, i, -1)
    if peak is None or prior is None or prior["gross_margin_pct"] is None or peak <= prior["gross_margin_pct"]:
        return None
    filed = max(prior["filed"], rows[i]["filed"])
    for step in (1, 2):
        following = offset(rows, i, step)
        if following is None or following["gross_margin_pct"] is None or following["gross_margin_pct"] >= peak:
            return None
        filed = max(filed, following["filed"])
        if peak - following["gross_margin_pct"] >= threshold - 1e-10:
            return following, filed
    return None


def event_study(companies):
    full = issuer_study(companies, THRESHOLD_PP)
    material = issuer_study(companies, MATERIAL_PP)
    material["gm_trajectory_summary"] = margin_trajectory(material["episodes"])
    return {**full, "material": material}


def issuer_study(companies, threshold):
    episodes = []
    for ticker, rows in companies.items():
        contractions = [contract_at(rows, i) for i in range(len(rows))]
        margin_yoy = [gm_yoy_at(rows, i) for i in range(len(rows))]
        for i, peak in enumerate(rows):
            if peak["end"] < "2009-01-01" or not (signal := confirmation(rows, i, threshold)):
                continue
            confirmed, confirmed_filed = signal
            previous_yoy, current_yoy = margin_yoy[i - 1], margin_yoy[i]
            event = {
                "issuer": ticker, "peak_end": peak["end"], "peak_filed": peak["filed"],
                "confirmation_end": confirmed["end"], "decline_filed": confirmed["filed"],
                "confirmation_filed": confirmed_filed,
                "outcome": "censored", "turn_end": None, "turn_filed": None,
                "peak_lead_months": None, "filing_lead_days": None, "filing_lead_months": None,
                "filing_lead_quarters": None, "trajectory": {},
                "peak_to_confirmation_pp": peak["gross_margin_pct"] - confirmed["gross_margin_pct"],
                "gm_yoy_decelerating": (
                    current_yoy < previous_yoy if None not in (previous_yoy, current_yoy) else None
                ),
            }
            at_peak = contractions[i]
            if at_peak is True:
                event["outcome"] = "already_contracting"
                for j in range(i, max(0, i - HORIZON) - 1, -1):
                    if not j or offset(rows, i, j - i - 1) is None or contractions[j] is not True:
                        break
                    if contractions[j - 1] is False:
                        record_turn(event, peak, rows[j])
                        break
            elif at_peak is False:
                for step in range(1, HORIZON + 1):
                    if offset(rows, i, step) is None or contractions[i + step] is None:
                        break
                    if contractions[i + step]:
                        event["outcome"] = "hit"
                        record_turn(event, peak, rows[i + step])
                        break
                else:
                    event["outcome"] = "false_alarm"
            for step in OFFSETS:
                obs = offset(rows, i, step)
                if obs is None:
                    continue
                gross = obs["gross_margin_pct"]
                income = obs["operating_income_usd"]
                base_income = peak["operating_income_usd"]
                event["trajectory"][str(step)] = {
                    "gm_delta_pp": gross - peak["gross_margin_pct"] if gross is not None else None,
                    "oi_delta_pct_of_peak_revenue": (
                        100 * (income - base_income) / peak["revenue_usd"]
                        if income is not None and base_income is not None else None
                    ),
                }
            episodes.append(event)
    counts = {kind: sum(event["outcome"] == kind for event in episodes)
              for kind in ("hit", "false_alarm", "already_contracting", "censored")}
    hits = [event for event in episodes if event["outcome"] == "hit"]
    hit_leads = [event["filing_lead_days"] for event in hits]
    median_days = median(hit_leads) if hits else None
    scored = counts["hit"] + counts["false_alarm"]
    deceleration = [e for e in episodes if e["gm_yoy_decelerating"] and e["outcome"] in {"hit", "false_alarm"}]
    return {
        "threshold_pp": threshold, "episodes": episodes, "counts": counts,
        "n_confirmed": len(episodes), "n_scored": scored,
        "hit_rate_pct": 100 * counts["hit"] / scored if scored else None,
        "false_alarm_pct": 100 * counts["false_alarm"] / scored if scored else None,
        "median_hit_peak_lead_months": median([e["peak_lead_months"] for e in hits]) if hits else None,
        "median_hit_filing_lead_days": median_days,
        "median_hit_filing_lead_months": round(median_days / MONTH_DAYS, 2) if hits else None,
        "hits_known_after_confirmation": sum(lead > 0 for lead in hit_leads),
        "hits_known_on_confirmation": hit_leads.count(0),
        "hits_known_before_confirmation": sum(lead < 0 for lead in hit_leads),
        "yoy_decelerating_scored": len(deceleration),
        "yoy_decelerating_hits": sum(e["outcome"] == "hit" for e in deceleration),
    }


def record_turn(event, peak, turn):
    lead = (date.fromisoformat(turn["filed"]) - date.fromisoformat(event["confirmation_filed"])).days
    event.update(
        turn_end=turn["end"], turn_filed=turn["filed"],
        peak_lead_months=months(peak, turn, "end"),
        filing_lead_days=lead, filing_lead_months=round(lead / MONTH_DAYS, 2),
        filing_lead_quarters=round(lead / (3 * MONTH_DAYS), 4),
    )


def margin_trajectory(episodes):
    summary = {}
    for step in OFFSETS:
        values = [
            value for event in episodes
            if (value := event["trajectory"].get(str(step), {}).get("gm_delta_pp")) is not None
        ]
        if values:
            q1, center, q3 = quantiles(values, n=4, method="inclusive") if len(values) > 1 else values * 3
            summary[str(step)] = {"n": len(values), "p25": q1, "median": center, "p75": q3,
                                  "min": min(values), "max": max(values)}
    return summary


def calendar_end(day):
    ends = [date(day.year - 1, 12, 31)] + [date(day.year, month, end) for month, end in QUARTER_ENDS]
    return min(ends, key=lambda end: abs(end - day))


def quarter_label(day):
    return f"{day.year} Q{(day.month - 1) // 3 + 1}"


def chip_calendar(companies):
    buckets = defaultdict(dict)
    for ticker, rows in companies.items():
        for row in rows:
            end = calendar_end(date.fromisoformat(row["end"]))
            if ticker in buckets[end]:
                raise ValueError(f"multiple fiscal ends near {end} for {ticker}")
            buckets[end][ticker] = row
    quarters = {}
    for year in range(2009, max(buckets, default=date(2010, 1, 1)).year + 1):
        for month, day in QUARTER_ENDS:
            end = date(year, month, day)
            rows = buckets.get(end, {})
            complete = len(rows) == len(companies) and bool(rows)
            totals = {}
            for field in ("revenue_usd", "gross_profit_usd", "operating_income_usd"):
                values = [row[field] for row in rows.values()]
                totals[field] = sum(values) if complete and None not in values else None
            revenue, gross, income = totals.values()
            prior = quarters.get(end.replace(year=year - 1), {})
            prior_income = prior.get("operating_income_usd")
            comparable = None not in (income, prior_income)
            filed = max(row["filed"] for row in rows.values()) if complete else None
            quarters[end] = {
                "end": end.isoformat(), "quarter": quarter_label(end), "filed": filed,
                "n_issuers": len(rows), **totals,
                "gross_margin_pct": 100 * gross / revenue if revenue and gross is not None else None,
                "operating_margin_pct": 100 * income / revenue if revenue and income is not None else None,
                "nvda_gross_margin_pct": rows.get("NVDA", {}).get("gross_margin_pct"),
                "operating_income_contracting": income < prior_income if comparable else None,
                "operating_income_yoy_pct": (
                    100 * (income - prior_income) / abs(prior_income) if comparable and prior_income else None
                ),
                "operating_income_yoy_filed": max(filed, prior["filed"]) if comparable else None,
            }
    history = [row for end, row in quarters.items() if end.year >= 2010]
    return {"quarters": history, "contractions": aggregate_contractions(history)}


def aggregate_contractions(history):
    cycles = []
    for contracting, run in groupby(enumerate(history), key=lambda item: item[1]["operating_income_contracting"]):
        if contracting is not True:
            continue
        episode = list(run)
        i, onset = episode[0]
        candidates = [row for row in history[max(0, i - HORIZON):i + 1] if row["gross_margin_pct"] is not None]
        # Use the latest quarter if the highest margin was tied.
        peak = max(candidates, key=lambda row: (row["gross_margin_pct"], row["end"]), default=None)
        turn_filed = onset["operating_income_yoy_filed"]
        lead = (date.fromisoformat(turn_filed) - date.fromisoformat(peak["filed"])).days if peak else None
        cycles.append({
            "start": onset["end"], "end": episode[-1][1]["end"], "n_quarters": len(episode),
            "onset_observed": i > 0 and history[i - 1]["operating_income_contracting"] is False,
            "contraction_filed": turn_filed, "peak_end": peak["end"] if peak else None,
            "peak_filed": peak["filed"] if peak else None, "peak_filing_lead_days": lead,
            "peak_filing_lead_months": round(lead / MONTH_DAYS, 2) if lead is not None else None,
        })
    return cycles


def credit_summary(series):
    tape = {name: {row["date"]: row["bp"] for row in rows} for name, rows in series.items()}
    gaps = {}
    for builder in ("oracle", "coreweave"):
        for cash_rich in ("microsoft", "alphabet"):
            left, right = tape.get(builder, {}), tape.get(cash_rich, {})
            shared = sorted(left.keys() & right.keys())
            gap = [left[day] - right[day] for day in shared]
            if shared:
                gaps[f"{builder}_minus_{cash_rich}"] = {
                    "n": len(shared), "median_bp": median(gap), "latest_day": shared[-1], "latest_bp": gap[-1],
                }
    return {"same_day_gaps": gaps, "valid_days": {key: len(rows) for key, rows in series.items()}}


def benchmark_overlap(cds, oas):
    comparisons = {}
    for issuer, prints in cds.items():
        dates = {row["date"] for row in prints}
        for series, rows in oas.items():
            matched = [row for row in rows if row["date"] in dates]
            if matched:
                comparisons.setdefault(issuer, {})[series] = {
                    "n_shared_dates": len(matched), "median_oas_bp": median(row["bp"] for row in matched),
                    "latest_shared_date": matched[-1]["date"], "latest_oas_bp": matched[-1]["bp"],
                }
    return comparisons
