"""Offline replication, publication boundaries and white-box invariants."""

import asyncio
import json

import pandas as pd
import pytest

from mcp_server import build_server
from .model import COST, PAIRS, gear, bond, score
from .research import KEY, ROOT, macro, run


@pytest.mark.parametrize(
    "v,t,g",
    [
        (100, 49.9, 3),
        (80, 50, 4),
        (79.99, 50, 3),
        (70, 60, 4),
        (80, 75, 5),
        (0, 0, 1),
        (35, 35, 2),
        (None, 80, None),
        (90, float("nan"), None),
    ],
)
def test_gear(v, t, g):
    assert gear(v, t) == g


@pytest.mark.parametrize("m,s", PAIRS)
def test_shocks(m, s):
    assert bond(m, s, 4, 4, 5, 1) < 0 < bond(m, s, 4, 4, 3, 1)
    assert (
        bond(m, s, 4, 3, 4, 1) > bond(m, s, 4, 4, 4, 1) == pytest.approx(0.04 / 365.25)
    )
    assert bond(m, s, 0, 0, 0, 1) == 0


def test_release_fallback():
    dates = pd.period_range("2017-01", "2018-12", freq="M")
    base = pd.DataFrame(
        dict(
            period=dates,
            available_at=pd.Timestamp("2018-12-31"),
            UNRATE=4.0,
            CPILFESL=100.0,
        )
    )
    base.loc[22, ["UNRATE", "CPILFESL"]] = [5.5, 102.0]
    next_release = base.assign(available_at=pd.Timestamp("2019-01-31"), UNRATE=9.0)
    panel = pd.concat([base, next_release])
    assert macro(panel, pd.Timestamp("2018-12-31"))[0] == pytest.approx((0.5, 2))
    assert macro(panel, pd.Timestamp("2019-01-30"))[0] == pytest.approx((0.5, 2))
    assert macro(panel, pd.Timestamp("2019-01-31"))[0] == pytest.approx((0, 0))
    with pytest.raises(ValueError):
        macro(base.assign(UNRATE=float("nan")), pd.Timestamp("2018-12-31"))
    with pytest.raises(ValueError):
        score(4, 2, 1, 0.5, None, 0)


def test_replay():
    history, frame = run()
    assert history == json.loads((ROOT / "snapshot.json").read_bytes())[KEY]
    assert len(history) >= 132
    for row in history:
        assert row["curve_date"] <= row["date"] < row["available_at"]
        assert row["vintage"] == row["date"]
        assert (
            max(row["inflation_period"], row["unemployment_period"]) < row["date"][:7]
        )
        if row["value"] >= 4:
            assert row["timing"] >= 50 and row["timing"] + row["valuation"] >= 130
        delta = row["change_drivers"]
        if delta:
            assert sum(delta["contributions"].values()) == pytest.approx(
                delta["total_change"]
            )
    for date in frame.index[frame.switch]:
        assert frame.loc[date, "net"] == pytest.approx(
            (1 + frame.at[date, frame.at[date, "gear"]]) * (1 - COST) - 1,
            abs=1e-14,
            rel=0,
        )
        assert frame.loc[str(date.date())[:7]].index[0] == date
        assert frame.at[date, "gear"] != frame.gear.shift(-1)[date]


def test_unified():
    server = build_server(["regime_rules/ust_duration_compass"])

    def call(day):
        content = asyncio.run(
            server.call_tool("get_latest_snapshot", dict(indicator_id=KEY, as_of=day))
        )
        result = json.loads(content[0].text)
        assert len(result["meta"]["sources"][KEY]["urls"]) == 13
        return result["indicators"][KEY]

    assert call("2015-12-31")["status"] == "pending_publication"
    assert call("2016-01-31")["date"] == "2015-12-31"
    assert call("2016-02-01")["change_drivers"]["from"] == "2015-12-31"


def test_incomplete_survey_window():
    history = json.loads((ROOT / "snapshot.json").read_bytes())[KEY]
    rows = {r["date"]: r for r in history}
    assert rows["2025-10-31"]["unemployment_period"] == "2025-08"
    assert rows["2025-12-31"]["unemployment_period"] == "2025-09"
    assert rows["2026-02-28"]["valid_baseline_windows"] == 9
    assert rows["2025-12-31"]["inflation_period"] == "2025-11"


def test_images():
    import struct

    for name in ("nav_drawdown", "quadrant_gearbox"):
        data = (ROOT / f"ust_compass_{name}_2x.png").read_bytes()
        assert struct.unpack(">II", data[16:24]) == (2880, 1800)


def test_annualization_intervals():
    from .research import metrics

    _, frame = run()
    for part, anchor in (
        (frame.loc[:"2020"], "2016-01-04"),
        (frame.loc["2021":], "2020-12-31"),
        (frame, "2016-01-04"),
    ):
        expected = (part.index[-1] - pd.Timestamp(anchor)).days
        stats = metrics(part)
        assert part.prev_date.iloc[0] == pd.Timestamp(anchor)
        assert part.days.sum() == expected
        assert (stats.days == expected).all()
        for k in stats.index:
            assert stats.at[k, "cagr"] == pytest.approx(
                (1 + part[k]).prod() ** (365.25 / expected) - 1
            )
    assert frame.at[pd.Timestamp("2021-01-04"), "days"] == 4
    assert frame.loc["2021":"2026-12-18", "days"].sum() == 2178


def test_skill_thresholds():
    from render_skill import SKILL, catalog
    from .model import TIMING_FLOOR, ATTACK_SUM

    formula = catalog()[KEY][1]["formula"]
    assert f"T>={TIMING_FLOOR} and S>={ATTACK_SUM}" in formula
    assert (
        f"ust_duration_compass: Timing < {TIMING_FLOOR} caps duration at G3 / 3-5Y Belly. "
        f"G4 and G5 require Timing >= {TIMING_FLOOR} and Sum >= {ATTACK_SUM}."
    ) in SKILL.read_text(encoding="utf8")
