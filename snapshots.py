"""Read public module outputs only. Keep raw caches and restricted research private."""
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from math import isfinite

from render_skill import ROOT

# Input units are those of the standalone snapshot series.
LEGS = {
    "net_liquidity": {"fed_assets": 1, "tga": -1, "on_rrp": -1},
    "sofr_iorb": {"sofr": 100, "iorb": -100},
    "commercial_paper_tbill": {"commercial_paper_90d": 100, "treasury_bill_3m": -100},
    "hyperscaler_fcf": {"ocf_usd": 1, "capex_usd": -1},
}


def finite(value):
    return type(value) in (int, float) and isfinite(value)


def change_drivers(key, before, after):
    """Exact decimal strings preserve the accounting identity over JSON."""
    contributions = {}
    for leg, weight in LEGS[key].items():
        if not all(finite(row.get(leg)) for row in (before, after)):
            return None
        contributions[leg] = weight * (Decimal(str(after[leg])) - Decimal(str(before[leg])))
    return {"contributions": {k: str(v) for k, v in contributions.items()},
            "total_change": str(sum(contributions.values()))}


def ai_rows(data):
    result = {"hyperscaler_fcf": [], "lease_liability_burden": []}
    for period, group in sorted(data.get("cloud_groups", {}).items()):
        if "big5" in group:
            total = group["big5"]
            issuers = group["issuers"].values()
            result["hyperscaler_fcf"].append({
                "date": period, "filed": total["filed"], "value": total["fcf_usd"],
                "legs": {k: sum(row[k] for row in issuers) for k in LEGS["hyperscaler_fcf"]},
                "measure": "Big Five FCF", "unit": "USD",
            })
        oracle = group["issuers"].get("ORCL")
        if oracle and finite(oracle.get("combined_lease_usd")):
            result["lease_liability_burden"].append({
                "date": oracle["end"], "filed": oracle["filed"], "value": oracle["combined_lease_usd"],
                "measure": "ORCL recognized operating and finance leases", "unit": "USD",
            })
    result["semiconductor_gm_inflection"] = [
        {"date": q["end"], "filed": q["filed"], "value": q["gross_margin_pct"],
         "measure": "Calendar aggregate gross margin (level only)", "unit": "percent"}
        for q in data.get("chip_calendar", {}).get("quarters", []) if q["filed"]
    ]
    gap = data.get("credit", {}).get("same_day_gaps", {}).get("oracle_minus_microsoft")
    if gap:
        result["ai_credit_divergence"] = [
            {"date": gap["latest_day"], "value": gap["latest_bp"], "measure": "Oracle minus Microsoft",
             "unit": "basis_points"}
        ]
    # Public exports deliberately exclude the licensed option chain.
    return result


def load_rows(module):
    base = ROOT / module
    if module == "regime_rules/ust_duration_compass":
        return json.loads((base / "snapshot.json").read_bytes())
    if module == "private_credit":
        from private_credit.analysis import observations
        from private_credit.refresh import basket_as_of, load_snapshot
        snapshot, path = load_snapshot()
        rows = observations(basket_as_of(snapshot))
        return {k: [row | {"snapshot_as_of": snapshot["as_of"], "snapshot": path.name}
                    for row in series if row["sufficient_coverage"]] for k, series in rows.items()}
    if module == "ai_capex_credit":
        return ai_rows(json.loads((base / "outputs/research.json").read_bytes()))
    snapshot = json.loads((base / "local/snapshot.json").read_bytes())
    if snapshot["schema_version"] != 2:
        raise ValueError("Unsupported snapshot")
    return {k: item["history"] for k, item in snapshot["indicators"].items()}


def utc_time(value=None):
    """Date-only gates are inclusive UTC days. Intraday inputs must specify an offset."""
    if value is None:
        return datetime.now(timezone.utc)
    if len(value) == 10:
        day = date.fromisoformat(value)
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("Use YYYY-MM-DD or an ISO timestamp with a UTC offset")
    return instant.astimezone(timezone.utc)


def published(row, cutoff):
    gates = [row[field] for field in ("available_at", "available_from", "filed") if field in row]
    if not gates and "date" in row:
        gates.append(row["date"])
    return all(isinstance(gate, str) and utc_time(gate) <= cutoff for gate in gates)


def latest(key, series, cutoff, required_gate=None):
    history = series.get(key, [])
    if required_gate and any(not r.get(required_gate) for r in history):
        return {"status": "invalid"}
    rows = [r for r in history if published(r, cutoff)]
    if history and not rows:
        return {"status": "pending_publication"}
    result = summarize(key, sorted(rows, key=lambda r: r.get("date", "")), series, cutoff)
    if len(rows) < len(history):
        result["pending_publication"] = True
    return result


def summarize(key, rows, series, cutoff):
    if not rows or not finite(rows[-1].get("value")):
        return {"status": "missing"}
    row = rows[-1].copy()
    row.pop("legs", None)
    if key in LEGS:
        row["change_drivers"] = None
        if len(rows) >= 2 and finite(rows[-2].get("value")):
            previous, current = rows[-2:]
            if key == "hyperscaler_fcf":
                inputs = previous["legs"], current["legs"]
            else:
                dates = previous["date"], current["date"]
                inputs = [{}, {}]
                for leg in LEGS[key]:
                    by_date = {r["date"]: r["value"] for r in series.get(leg, [])
                               if r["date"] in dates and published(r, cutoff)}
                    for point, day in zip(inputs, dates):
                        point[leg] = by_date.get(day)
            drivers = change_drivers(key, *inputs)
            if drivers:
                for point, observation in zip(inputs, (previous, current)):
                    level = sum(Decimal(str(point[k])) * w for k, w in LEGS[key].items())
                    if level != Decimal(str(observation["value"])):
                        break
                else:
                    row["change_drivers"] = drivers | {"from": previous["date"], "to": current["date"]}
    return row | {"status": "ok"}
