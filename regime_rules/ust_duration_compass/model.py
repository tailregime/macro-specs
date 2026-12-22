"""Monthly rule and daily par-bond approximations. Yields enter in percentage points."""

import math

GEARS = [
    "<1Y Cash/T-Bills",
    "1-3Y Short",
    "3-5Y Belly",
    "7-10Y Intermediate",
    "10Y+ Long",
]
PAIRS = [(0.5, 0.25), (2, 1), (5, 3), (10, 7), (20, 10)]
COST = 0.001
TIMING_FLOOR = 50
ATTACK_SUM = 130
LONG_SUM = 155


def gear(valuation, timing):
    if not all(
        isinstance(x, (float, int)) and math.isfinite(x) and 0 <= x <= 100
        for x in (valuation, timing)
    ):
        return None
    total = valuation + timing
    if timing >= TIMING_FLOOR and total >= ATTACK_SUM:
        return 5 if total >= LONG_SUM else 4
    return 1 if total < 70 else 2 if total < 100 else 3


def bond(maturity, shorter, start, lower, end, days):
    """Semiannual par modified duration and convexity, including a one-period bill."""
    dt = days / 365.25
    y = start / 100
    q = 1 + y / 2
    n = 2 * maturity
    if abs(y) < 1e-7:
        duration, convexity = maturity, maturity * (maturity + 0.5)
    else:
        duration = (1 - q ** (-n)) / y
        convexity = 2 * (duration - maturity * q ** (-n - 1)) / y
    roll = (lower - start) * dt / (maturity - shorter) / 100
    move = (end - start) / 100 + roll
    return y * dt - duration * move + 0.5 * convexity * move**2


def score(nominal, real, spread, sahm, inflation, trend):
    """Equal weights. Each component is clipped before averaging."""
    values = [nominal, real, spread, sahm, inflation, trend]
    if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in values):
        raise ValueError("Incomplete factors")
    raw = [
        20 * nominal,
        25 * (real + 1),
        50 + 25 * spread,
        25 + 100 * sahm,
        50 - 50 * inflation,
        50 - 100 * trend,
    ]
    names = ["nominal", "real", "spread", "sahm", "core_cpi_change", "yield_change"]
    # Store integer hundredths of an axis point for exact attribution.
    legs = {k: round(max(0, min(100, v)) * 100 / 3) for k, v in zip(names, raw)}
    for i in (0, 3):
        total = round(sum(max(0, min(100, v)) for v in raw[i : i + 3]) * 100 / 3)
        legs[max(names[i : i + 3], key=legs.get)] += total - sum(
            legs[k] for k in names[i : i + 3]
        )
    v, t = [min(10000, sum(list(legs.values())[i : i + 3])) / 100 for i in (0, 3)]
    return dict(
        inputs=dict(zip(names, values)),
        contributions={k: v / 100 for k, v in legs.items()},
        valuation=v,
        timing=t,
        value=gear(v, t),
        label=GEARS[gear(v, t) - 1],
    )
