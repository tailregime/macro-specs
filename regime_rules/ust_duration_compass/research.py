"""Run with python -m regime_rules.ust_duration_compass.research [--freeze]."""

import json
import sys
import numpy as np
import pandas as pd
from .fetch import CACHE, CURVE, MONTHS, ROOT
from .model import COST, PAIRS, score, bond

KEY = "ust_duration_compass"


def read(key, day=""):
    series = pd.read_csv(
        CACHE / f"{key}{day}.csv", index_col=0, parse_dates=True
    ).squeeze("columns")
    expected = key + ("_" + day.replace("-", "") if day else "")
    if series.name != expected or not series.index.is_unique:
        raise ValueError(f"Wrong vintage for {expected}")
    return series.rename(key)


def freeze():
    daily = (
        pd.concat([read(k) for k in CURVE], axis=1)
        .sort_index()
        .loc["2015-09":]
        .dropna()
    )
    if daily.index[-1].to_period("M") < MONTHS[-1] + 1:
        raise ValueError("Incomplete rate panel")
    blocks = []
    for month in MONTHS:
        day = str(month.end_time.date())
        block = pd.concat([read(k, day) for k in ["UNRATE", "CPILFESL"]], axis=1)
        block.index = block.index.to_period("M")
        blocks.append(
            block.sort_index()
            .reindex(pd.period_range(month - 24, month - 1, freq="M"))
            .assign(available_at=day)
        )
    pd.concat(blocks).to_csv(ROOT / "vintages.csv", index_label="period")
    daily.to_csv(ROOT / "rates.csv", index_label="date")


def macro(panel, day):
    # One coherent vintage per decision. No splicing revisions across releases.
    visible = panel.loc[panel.available_at <= day]
    vintage = visible.available_at.max()
    if visible.empty or (day - vintage).days > 35:
        raise ValueError("No recent vintage")
    data = visible.loc[visible.available_at == vintage].set_index("period").sort_index()
    data = data.loc[data.index < vintage.to_period("M")]
    month = day.to_period("M")
    data = data.reindex(pd.period_range(month - 24, month - 1, freq="M")).replace(
        [np.inf, -np.inf], np.nan
    )
    avg = data.UNRATE.rolling(3).mean()
    sahm = (avg - avg.shift(1).rolling(12, min_periods=8).min()).dropna()
    yoy = data.CPILFESL.pct_change(12, fill_method=None) * 100
    inflation = yoy.diff(3).replace([np.inf, -np.inf], np.nan).dropna()
    if any(x.empty or x.index[-1] < month - 4 for x in (sahm, inflation)):
        raise ValueError("Missing or stale BLS input")
    return (float(sahm.iloc[-1]), float(inflation.iloc[-1])), dict(
        vintage=str(vintage.date()),
        unemployment_period=str(sahm.index[-1]),
        valid_baseline_windows=int(avg.loc[: sahm.index[-1]].iloc[-13:-1].count()),
        inflation_period=str(inflation.index[-1]),
    )


def decisions(daily, panel):
    monthly = daily.groupby(daily.index.to_period("M")).last()
    dates = daily.index.to_series().groupby(daily.index.to_period("M")).last()
    history = []
    for m in pd.period_range(
        "2015-12", panel.available_at.max().to_period("M"), freq="M"
    ):
        day = m.end_time.normalize()
        if (day - dates[m]).days > 5:
            raise ValueError("Stale yield curve")
        obs = monthly.loc[m]
        (sahm, cpi), sources = macro(panel, day)
        row = score(
            obs.DGS10,
            obs.DFII10,
            obs.DGS10 - obs.DGS2,
            sahm,
            cpi,
            obs.DGS10 - monthly.loc[m - 3].DGS10,
        )
        row.update(
            date=str(day.date()),
            available_at=str((day + pd.Timedelta(days=1)).date()),
            curve_date=str(dates[m].date()),
            change_drivers=None,
            **sources,
        )
        if history:
            prev = history[-1]
            row["change_drivers"] = {
                "from": prev["date"],
                "to": row["date"],
                "gear_change": row["value"] - prev["value"],
                "contributions": {
                    k: round(v - prev["contributions"][k], 2)
                    for k, v in row["contributions"].items()
                },
                "total_change": round(
                    row["valuation"]
                    + row["timing"]
                    - prev["valuation"]
                    - prev["timing"],
                    2,
                ),
            }
        history.append(row)
    return history


def simulate(daily, history):
    frame = pd.DataFrame(index=daily.index)
    dates = daily.index.to_series()
    frame["prev_date"] = dates.shift()
    frame["days"] = (dates - frame.prev_date).dt.days
    for i, ((m, s), key, lower) in enumerate(
        zip(
            PAIRS,
            ["DGS6MO", "DGS2", "DGS5", "DGS10", "DGS20"],
            ["DGS3MO", "DGS1", "DGS3", "DGS7", "DGS10"],
        ),
        1,
    ):
        frame[i] = [0] + [
            bond(m, s, a, b, c, d)
            for a, b, c, d in zip(
                daily[key], daily[lower], daily[key].iloc[1:], frame.days.iloc[1:]
            )
        ]
    switches = {
        pd.Timestamp(r["available_at"]).to_period("M"): r["value"] for r in history
    }
    frame = frame.loc["2016":].copy()
    # Trade after the first close, with the old gear earning the return into that close.
    target = pd.Series(
        [switches[m] for m in frame.index.to_period("M")], index=frame.index
    )
    frame["gear"] = target.shift(1, fill_value=target.iloc[0])
    frame["switch"] = target.ne(frame.gear)
    gross = np.array([frame.at[t, g] for t, g in frame.gear.items()])
    frame["net"] = (1 + gross) * (1 - COST * frame.switch) - 1
    frame.at[frame.index[0], "prev_date"] = frame.index[0]
    frame.at[frame.index[0], "days"] = 0
    frame["days"] = frame.days.astype(int)
    frame.loc[frame.index[0], ["net", 1, 2, 3, 4, 5]] = 0
    return frame


def metrics(frame):
    nav = (1 + frame[["net", 1, 2, 3, 4, 5]]).cumprod()
    total_days = (frame.index[-1] - frame.prev_date.iloc[0]).days
    if total_days <= 0 or frame.days.sum() != total_days:
        raise ValueError("Return intervals do not span the annualization period")
    years = total_days / 365.25
    dd = nav / nav.cummax().clip(lower=1) - 1
    return pd.DataFrame(
        dict(
            days=total_days,
            total=nav.iloc[-1] - 1,
            cagr=nav.iloc[-1] ** (1 / years) - 1,
            mdd=dd.min(),
        )
    )


def run():
    daily = pd.read_csv(ROOT / "rates.csv", index_col=0, parse_dates=True)
    panel = pd.read_csv(ROOT / "vintages.csv", parse_dates=["available_at"])
    panel["period"] = pd.PeriodIndex(panel.period, freq="M")
    history = decisions(daily, panel)
    return history, simulate(daily, history)


if __name__ == "__main__":
    if "--freeze" in sys.argv:
        freeze()
    history, frame = run()
    (ROOT / "snapshot.json").write_text(
        json.dumps({KEY: history}, allow_nan=False, indent=2) + "\n", encoding="ascii"
    )
    print(history[-1])
    for part in (frame.loc[:"2020"], frame.loc["2021":], frame):
        print(part.index[[0, -1]], part.switch.sum(), metrics(part))
    CACHE.mkdir(exist_ok=True)
    frame.to_csv(CACHE / "daily.csv")
    ((1 + frame[["net", 1, 2, 3, 4, 5]]).resample("ME").prod() - 1).to_csv(
        CACHE / "monthly.csv"
    )
