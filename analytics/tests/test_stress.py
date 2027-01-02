from decimal import Decimal as D
import unittest

from analytics.stress import scenarios


def leg(coin, size, value):
    return dict(coin=coin, size=D(size), notional=D(value))


LINEAR = ((D(0), 10),)
TIERED = LINEAR + ((D(100), 5),)


class StressTests(unittest.TestCase):
    def test_long_and_short_breach_at_different_maintenance_levels(self):
        for side, equity, direction, required in [(1, 145, "down", 45), (-1, 155, "up", 55)]:
            with self.subTest(side=side):
                result = scenarios([leg("A", side, 1000)], D(equity), D(50), {"A": LINEAR})
                adverse = result["adverse"]
                self.assertEqual(adverse, result[direction])
                self.assertEqual(adverse["thresholdPct"], 10)
                self.assertEqual([s["movePct"] for s in adverse["samples"]], [5, 10, 20, 30, 40, 50])
                self.assertEqual(adverse["samples"][1], dict(movePct=10, pnl=-100, maintenance=required, buffer=0))
                self.assertLess(adverse["samples"][2]["buffer"], 0)

    def test_opposite_legs_offset_pnl_but_maintenance_still_changes(self):
        legs = [leg("A", 3, 1000), leg("B", -7, 1000)]
        result = scenarios(legs, D(150), D(100), {"A": LINEAR, "B": LINEAR})
        self.assertEqual(result["up"]["thresholdPct"], 50)
        self.assertIsNone(result["down"]["thresholdPct"])
        self.assertEqual(result["up"]["samples"][1], dict(movePct=10, pnl=0, maintenance=110, buffer=40))
        self.assertEqual(result["adverse"]["thresholdPct"], D("2.5"))
        self.assertEqual(result["adverse"]["samples"][1], dict(movePct=10, pnl=-200, maintenance=100, buffer=-150))

    def test_tier_crossing_in_either_direction(self):
        short = scenarios([leg("A", -1, 80)], D(36), D(4), {"A": TIERED})
        self.assertEqual(short["up"]["thresholdPct"], D("37.5"))
        self.assertEqual(short["up"]["samples"][4]["maintenance"], D("6.2"))
        long = scenarios([leg("A", 1, 120)], D(63), D(7), {"A": TIERED})
        self.assertEqual(long["down"]["thresholdPct"], 50)
        self.assertEqual(long["down"]["samples"][-1]["maintenance"], 3)
        self.assertIsNone(long["up"]["thresholdPct"])

    def test_reported_maintenance_is_the_anchor(self):
        result = scenarios([leg("A", 1, 1000)], D(145), D("50.000001"), {"A": LINEAR})
        sample = result["down"]["samples"][1]
        self.assertEqual(sample["maintenance"], D("45.000001"))
        self.assertEqual(sample["buffer"], D("-0.000001"))
        self.assertLess(result["adverse"]["thresholdPct"], 10)

    def test_threshold_includes_both_endpoints_and_can_be_out_of_range(self):
        for equity, expected in [("-1", 0), ("0", 0), ("5", 0), ("5.00000095", D("0.000001")),
                                 ("100", 100), ("101", None)]:
            with self.subTest(equity=equity):
                result = scenarios([leg("A", 1, 100)], D(equity), D(5), {"A": LINEAR})
                self.assertEqual(result["adverse"]["thresholdPct"], expected)

    def test_rejects_bad_tiers_and_inconsistent_exchange_data(self):
        for tiers in [None, (), ((1, 10),), ((0, 0),), ((0, True),), ((0, 10), (0, 5)),
                      ((0, 10), (100, 20)), ((0, 10), (None, 5)), ((0, 10), (D("NaN"), 5))]:
            with self.subTest(tiers=tiers), self.assertRaises(ValueError):
                scenarios([leg("A", 1, 100)], D(50), D(5), {"A": tiers})
        for schedules in (None, {}):
            with self.assertRaises(ValueError):
                scenarios([leg("A", 1, 100)], D(50), D(5), schedules)
        with self.assertRaises(ValueError):
            scenarios([leg("A", 1, 100)], D(50), D("5.001"), {"A": LINEAR})
