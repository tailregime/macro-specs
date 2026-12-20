import unittest
from decimal import Decimal

from generate_golden_diff import calibrated, load_specs, load_vectors, naive


class GoldenVectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = load_specs()
        cls.vectors = {row["id"]: row for row in load_vectors()}

    def check_vector(self, case):
        vector = self.vectors[case]
        self.assertEqual(calibrated(vector, self.specs), vector["expected"])
        self.assertEqual(naive(vector), Decimal(str(vector["naive_expected"])))
        if "control" in vector:
            control = vector["control"]
            self.assertEqual(calibrated(vector | control, self.specs), control["expected"])

    def test_millions_to_billions(self):
        self.check_vector("units")

    def test_liquidity_drains_are_subtracted(self):
        self.check_vector("signs")

    def test_basis_points_require_same_observation_date(self):
        self.check_vector("spread")

    def test_publication_cutoff_includes_exact_release_instant(self):
        self.check_vector("release")

    def test_missing_holiday_observation_stays_missing(self):
        self.check_vector("missing")
