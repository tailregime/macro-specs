
import json
from pathlib import Path
import unittest

from PIL import Image

from charts import BG, BLUE, PNG_SIZE, CHART, RED, build_figure, layout_report, render, series

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "local" / "snapshot.json"


def fixture():
    """A snapshot shaped like the real one, with three panels of quarterly data."""
    dates = [f"{year}-{month}" for year in range(2019, 2027) for month in ("03-31", "06-30", "09-30", "12-31")
             if (year, month) <= (2026, "09-30")]
    n = len(dates)

    def history(values):
        return [{"date": d, "available_from": d, "value": v, "n": 800} for d, v in zip(dates, values)]

    return {
        "source": {"index_name": "risview_test", "index_created": "2026-11-19T16:41:28Z"},
        "crossfoot": {"rows": 149112},
        "indicators": {
            "us_banks_cre_concentration_breach_share": {"unit": "percent", "history": history([15 + i % 9 for i in range(n)])},
            "us_banks_noncurrent_cre_rate": {"unit": "percent", "history": history([0.4 + i * 0.03 for i in range(n)])},
        },
        "variants": {"us_banks_cre_to_capital_p90": {
            "regional": {"unit": "percent", "history": history([330 + (i * 7) % 40 for i in range(n)])}}},
    }


def rgb(hex_color):
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


class ChartTests(unittest.TestCase):
    def test_render_from_fixture_produces_a_2x_png_without_clipped_or_overlapping_text(self):
        out = ROOT / "local" / "chart_fixture.png"
        self.addCleanup(out.unlink, True)
        self.assertEqual(render(fixture(), out), out)
        report = layout_report(build_figure(fixture()))
        self.assertEqual((report["outside"], report["overlaps"]), ([], []))
        self.assertGreater(report["texts"], 40)
        with Image.open(out) as image:
            self.assertEqual(image.size, PNG_SIZE)  # 11.8 x 9.6 inches at 200 dpi
            self.assertEqual(image.convert("RGB").getpixel((5, 5)), rgb(BG))

    def test_layout_guard_rejects_overlapping_or_clipped_text(self):
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        fig = Figure(figsize=(4, 3))
        FigureCanvasAgg(fig)
        fig.text(.5, .5, "overlapping label one")
        fig.text(.52, .5, "overlapping label two")
        fig.text(.98, .5, "clipped at the right edge", ha="left")
        report = layout_report(fig)
        self.assertEqual(len(report["overlaps"]), 1)
        self.assertEqual(report["outside"], ["clipped at the right edge"])

    def test_series_reads_base_and_variant_history(self):
        snapshot = fixture()
        self.assertEqual(len(series(snapshot, "us_banks_noncurrent_cre_rate")), 31)
        self.assertEqual(len(series(snapshot, "us_banks_cre_to_capital_p90", "regional")), 31)
        self.assertEqual(series(snapshot, "missing"), [])

    def test_missing_series_is_rejected(self):
        snapshot = fixture()
        del snapshot["indicators"]["us_banks_noncurrent_cre_rate"]
        with self.assertRaisesRegex(ValueError, "run refresh.py"):
            build_figure(snapshot)

    @unittest.skipUnless(SNAPSHOT.exists(), "no local snapshot; run refresh.py to render the real chart")
    def test_committed_chart_is_the_2x_render_of_the_local_snapshot_with_a_clean_layout(self):
        snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        report = layout_report(build_figure(snapshot))
        self.assertEqual((report["outside"], report["overlaps"]), ([], []))
        with Image.open(CHART) as image:
            self.assertEqual(image.size, PNG_SIZE)
            pixels = list(image.convert("RGB").getdata())
        self.assertIn(rgb(BG), pixels[:1000])
        self.assertIn(rgb(RED), pixels)
        self.assertIn(rgb(BLUE), pixels)
        latest = snapshot["indicators"]["us_banks_noncurrent_cre_rate"]["latest"]["date"]
        self.assertIn(f"latest quarter ({latest}) became usable on", self.footer_text(snapshot))

    @staticmethod
    def footer_text(snapshot):
        return " ".join(text.get_text().replace("\n", " ") for text in build_figure(snapshot).texts)


if __name__ == "__main__":
    unittest.main()
