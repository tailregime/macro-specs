"""European-equivalent implied volatility from authorized ORCL chain snapshots."""

from bisect import bisect_left
from datetime import date, datetime
import math
from zoneinfo import ZoneInfo

TARGET = date(2027, 6, 18)
PRICING_MODEL = "European-equivalent Black-Scholes"


def n(value):
    return 0.5 * math.erfc(-value / math.sqrt(2))


def black_scholes(side, spot, strike, years, rate, dividend, vol):
    discounted_spot = spot * math.exp(-dividend * years)
    discounted_strike = strike * math.exp(-rate * years)
    if vol == 0:
        difference = discounted_spot - discounted_strike
        return max(0, difference if side == "call" else -difference)
    spread = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate - dividend + vol ** 2 / 2) * years) / spread
    d2 = d1 - spread
    if side == "call":
        return discounted_spot * n(d1) - discounted_strike * n(d2)
    return discounted_strike * n(-d2) - discounted_spot * n(-d1)


def implied_vol(side, price, spot, strike, years, rate, dividend):
    if side not in ("put", "call") or not all(
        math.isfinite(x) for x in (price, spot, strike, years, rate, dividend)
    ) or min(price, spot, strike, years) <= 0:
        return None
    args = side, spot, strike, years, rate, dividend
    low, high = 0., 8.
    if not black_scholes(*args, low) < price < black_scholes(*args, high):
        return None
    for _ in range(70):
        mid = (low + high) / 2
        if black_scholes(*args, mid) < price:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def number(raw):
    try:
        value = float(str(raw).replace("$", "").replace(",", ""))
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def expiration(raw, group=None):
    value = str(raw).strip().replace(".", "")
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    if group and value:
        return expiration(f"{value}, {group.year}")
    return None


def interpolate(points, target):
    strikes = sorted(points)
    idx = bisect_left(strikes, target)
    if idx < len(strikes) and math.isclose(strikes[idx], target, rel_tol=1e-12):
        return points[strikes[idx]]
    if idx > 0 and math.isclose(strikes[idx - 1], target, rel_tol=1e-12):
        return points[strikes[idx - 1]]
    if not 0 < idx < len(strikes):
        return None
    low, high = strikes[idx - 1:idx + 1]
    if high - low > 0.100000000001:
        return None
    return points[low] + (points[high] - points[low]) * (target - low) / (high - low)


def skew_metrics(puts, calls):
    put80, put65, put50, put100 = (interpolate(puts, k) for k in (.8, .65, .5, 1.))
    call120 = interpolate(calls, 1.2)
    return {
        name: 100 * (left - right) if None not in (left, right) else None
        for name, left, right in (
            ("put80_minus_call120_vol_pp", put80, call120),
            ("put65_minus_atm_put_vol_pp", put65, put100),
            ("put50_minus_atm_put_vol_pp", put50, put100),
        )
    }


def chain_snapshot(payload, metadata, cutoff):
    observed = datetime.fromisoformat(metadata["observed_at"])
    if observed.utcoffset() is None:
        raise ValueError("option snapshot needs a timezone-aware observation timestamp")
    ny_date = observed.astimezone(ZoneInfo("America/New_York")).date()
    if ny_date > cutoff:
        raise ValueError("option snapshot's New York observation date is after the cutoff")
    if not metadata.get("authorization_reference"):
        raise ValueError("option snapshot needs a reference to its research-use authorization")
    spot, rate, dividend = (number(metadata[key]) for key in ("spot", "rate", "dividend_yield"))
    if None in (spot, rate, dividend) or spot <= 0:
        raise ValueError("option snapshot needs positive spot and finite decimal rate and dividend yield")
    rows = (payload.get("data") or {}).get("table", {}).get("rows") or []
    eligible = {}
    group = None
    for row in rows:
        group = expiration(row.get("expirygroup")) or group
        expiry = expiration(row["expiryDate"], group) if row.get("expiryDate") else group
        strike = number(row.get("strike"))
        if expiry and ny_date < expiry and expiry.year == TARGET.year and expiry.month == TARGET.month:
            if strike and strike > 0:
                eligible.setdefault(expiry, []).append((strike, row))
    for selected in sorted(eligible, key=lambda day: (abs(day - TARGET), day)):
        years = (selected - ny_date).days / 365
        surfaces = {"put": {}, "call": {}}
        spreads = {}
        for strike, row in eligible[selected]:
            for side in surfaces:
                prefix = side[0]
                bid, ask = (number(row.get(f"{prefix}_{key}")) for key in ("Bid", "Ask"))
                if bid is None or ask is None or not 0 < bid <= ask:
                    continue
                vol = implied_vol(side, (bid + ask) / 2, spot, strike, years, rate, dividend)
                key = side, strike
                if vol is not None and ask - bid < spreads.get(key, math.inf):
                    spreads[key] = ask - bid
                    surfaces[side][strike / spot] = vol
        if any(surfaces.values()):
            return {
                "observed_at": observed.isoformat(), "expiry": selected.isoformat(),
                "spot": spot, "rate": rate, "dividend_yield": dividend,
                "pricing_model": PRICING_MODEL, "quote_basis": "bid_ask_midpoint",
                **skew_metrics(surfaces["put"], surfaces["call"]), "smile": {
                    side: [{"moneyness_pct": 100 * k, "iv_pct": 100 * surface[k]} for k in sorted(surface)]
                    for side, surface in surfaces.items()
                },
            }
    raise ValueError("no June 2027 option quotes survived expiry, bid/ask and price-bound checks")
