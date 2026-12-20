"""Generate the comparison using synthetic fixtures and the catalog calculator."""
from datetime import date, datetime
from decimal import Decimal
from html import escape
import json

from official_sources import number
from refresh import ROOT, calculate, load_specs, source_key


def load_vectors():
    return json.loads((ROOT / "golden_vectors.json").read_text(encoding="utf-8"))


def calibrated(vector, specs):
    spec = specs[vector["indicator"]]
    cutoff = vector["date"]
    releases = vector.get("released_at", {})
    raw = {
        source_key(term["source"]): {
            date.fromisoformat(day): number(value)
            for day, value in series.items()
            if value not in (None, "", ".") and day <= cutoff
            and (not releases or datetime.fromisoformat(releases[day])
                 <= datetime.fromisoformat(vector["as_of"]))
        }
        for term, series in zip(spec["components"], vector["series"], strict=True)
    }
    rows = calculate(spec, raw)
    if releases:
        return rows[-1]["value"] if rows else None
    return next((row["value"] for row in rows if row["date"] == cutoff), None)


def naive(vector):
    day = vector["date"]
    series = vector["series"]
    case = vector["id"]
    if case in ("units", "signs"):
        assets, tga, rrp = (number(values[day]) for values in series)
        rrp /= 1_000_000_000
        if case == "units":
            return assets - tga - rrp
        return (assets + tga) / 1000 + rrp
    if case == "spread":
        left, right = (number(values[max(date for date in values if date <= day)])
                       for values in series)
        return left - right
    if case == "release":
        observed = max(observation for observation in series[0] if observation <= day)
        return number(series[0][observed]) / 1000
    if case == "missing":
        try:
            return number(series[0][day])
        except ArithmeticError:
            return Decimal(0)
    raise ValueError(f"Unknown vector: {case}")


def format_value(value, unit):
    if value is None:
        return "No observation"
    return f"{Decimal(str(value)).normalize():,f} {unit}"


def generate():
    specs = load_specs()
    lines = [
        "# Naive Script vs. As-Of Diff", "",
        "Synthetic offline fixtures. Both columns use the same input series and query.",
        "The NY Fed repo fixture uses source dollars, displayed in USD billions.",
        "The spread's naive result is in percentage points (pp). The spec returns",
        "basis points only for matched dates. The release fixture models the",
        "[H.4.1 release schedule](https://www.federalreserve.gov/releases/h41/).",
        "It illustrates cutoff logic with fixture timestamps. The latest-vintage MCP",
        "service does not expose historical as-of queries.", "",
        "| Check | Query | Naive Script | TailRegime Spec / As-Of | Error source |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 530" role="img" aria-labelledby="title">',
        '<title id="title">Naive Script vs. As-Of Diff</title>',
        '<rect width="1000" height="530" fill="#FBF6EE"/>',
        '<g font-family="Georgia, serif" fill="#171614">',
        '<text x="40" y="60" font-size="32">Naive Script vs. As-Of Diff</text>',
        '<text x="40" y="94" font-size="17">Five synthetic inputs, evaluated against the same queries</text>',
        '<text x="640" y="138" text-anchor="end" fill="#9B2C2C" font-size="17">Naive Script</text>',
        '<text x="960" y="138" text-anchor="end" fill="#234E70" font-size="17">TailRegime Spec / As-Of</text>',
    ]
    for index, vector in enumerate(load_vectors()):
        unit = vector["unit"]
        wrong = format_value(naive(vector), "pp" if vector["id"] == "spread" else unit)
        right = format_value(calibrated(vector, specs), unit)
        label, reason = vector["label"], vector["reason"]
        query = vector.get("as_of", vector["date"])
        lines.append(f"| {label} | `{query}` | {wrong} | {right} | {reason} |")
        y = 182 + index * 68
        svg.extend([
            f'<path d="M40 {y - 24}H960" stroke="#171614" stroke-opacity=".2"/>',
            f'<text x="40" y="{y}" font-size="19">{escape(label)}</text>',
            f'<text x="40" y="{y + 22}" font-size="15">{escape(reason)}</text>',
            f'<text x="640" y="{y}" text-anchor="end" font-family="monospace" fill="#9B2C2C" font-size="19">{escape(wrong)}</text>',
            f'<text x="960" y="{y}" text-anchor="end" font-family="monospace" fill="#234E70" font-size="19">{escape(right)}</text>',
        ])
    lines.extend(["", "![Naive Script vs. As-Of Diff](assets/naive-vs-asof-diff.svg)"])
    svg.extend(["</g>", "</svg>"])
    docs = ROOT.parent / "docs"
    (docs / "assets").mkdir(parents=True, exist_ok=True)
    for path, content in ((docs / "naive-vs-asof-diff.md", lines),
                          (docs / "assets" / "naive-vs-asof-diff.svg", svg)):
        path.write_text("\n".join(content) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    generate()
