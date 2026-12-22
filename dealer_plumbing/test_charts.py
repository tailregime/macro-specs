
"""Layout guard for the buyer-grade chart: no overlapping text, no clipping, full y-range."""
from datetime import date, timedelta
from pathlib import Path
import struct
import unittest

from matplotlib.figure import Figure

from charts import build, layout_report, render


def synthetic_history(start, count, step_days, values):
    rows = []
    day = date.fromisoformat(start)
    for index in range(count):
        rows.append({"date": day.isoformat(), "value": values(index)})
        day += timedelta(days=step_days)
    return rows


def snapshot():
    def block(unit, history):
        return {"unit": unit, "latest": history[-1], "history": history}
    return {
        "indicators": {
            "nyfed_pd_net_treasury_coupons": block("usd_billion", synthetic_history("2013-04-03", 715, 7, lambda i: -7 + 440 * (i / 714) ** 2 if i % 90 else -5)),
            "nyfed_pd_treasury_repo_net": block("usd_billion", synthetic_history("2013-04-03", 554, 9, lambda i: 65 + 320 * (i / 553))),
            "treasury_auction_dealer_share": block("percent", synthetic_history("2009-10-31", 206, 30, lambda i: 55 - 43 * i / 205)),
            "treasury_auction_bid_to_cover": block("ratio", synthetic_history("2009-10-31", 206, 30, lambda i: 2.0 + 1.3 * (i % 12) / 11)),
        },
        "sources": {"nyfed_pd": {"latest_as_of_date": "2026-12-09"}},
    }


def png_size(path):
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    return struct.unpack(">II", data[16:24])


class ChartLayoutTests(unittest.TestCase):
    def test_report_detects_collisions_on_a_deliberately_broken_figure(self):
        fig = Figure(figsize=(4, 3))
        fig.text(.3, .5, "Overlapping title")
        fig.text(.3, .5, "Other label")
        fig.text(.98, .5, "Clipped at the right edge", ha="left")
        report = layout_report(fig)
        self.assertEqual(report["overlaps"], [("Overlapping title", "Other label")])
        self.assertEqual(report["clipped"], ["Clipped at the right edge"])

    def test_chart_has_no_text_collisions_and_no_clipping(self):
        report = layout_report(build(snapshot()))
        self.assertEqual(report["overlaps"], [])
        self.assertEqual(report["clipped"], [])
        self.assertEqual(report["line_text_collisions"], [])

    def test_chart_renders_a_two_x_png_with_full_data_range(self):
        from refresh import ROOT
        (ROOT / "local").mkdir(exist_ok=True)
        out = ROOT / "local" / "chart-layout-test.png"
        try:
            path, report = render(snapshot(), out)
            width, height = png_size(path)
        finally:
            out.unlink(missing_ok=True)
        self.assertEqual((width, height), (2360, 1680))  # 11.8 x 8.4 inches at 200 dpi
        self.assertEqual(report["overlaps"], [])
        fig = build(snapshot())
        self.assertEqual(len(fig.axes), 4)
        limits = [tuple(round(float(v), 6) for v in axes.get_xlim()) for axes in fig.axes]
        self.assertEqual(limits[0], limits[1])
        self.assertEqual(limits[1], limits[2])
        self.assertEqual(limits[2], limits[3])  # the twin right axis shares the same calendar
        lows, highs = [], []
        for axes in fig.axes[:3]:
            lows.append(axes.get_ylim()[0])
            highs.append(axes.get_ylim()[1])
        coupon = fig.axes[0].lines[0].get_ydata()
        self.assertLess(lows[0], min(min(coupon), 0))
        self.assertGreater(highs[0], max(coupon))
        share = fig.axes[2].lines[0].get_ydata()
        self.assertLess(lows[2], min(share))
        self.assertGreater(highs[2], max(share))
        self.assertEqual([line.get_color() for line in fig.axes[0].lines[:1] + fig.axes[1].lines[:1]],
                         ["#9B2C2C", "#234E70"])
        self.assertEqual(fig.get_facecolor()[:3], (0.984313725490196, 0.9647058823529412, 0.9333333333333333))  # #FBF6EE


if __name__ == "__main__":
    unittest.main()
