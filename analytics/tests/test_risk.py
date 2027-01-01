from decimal import Decimal as D
import unittest

from analytics import risk


DEXES = [None, {"name": "other"}, {"name": "xyz"}]
METAS = [
    dict(collateralToken=0, universe=[dict(name="SOL", marginTableId=10)]),
    dict(collateralToken=1, universe=[dict(name="other:BTC", marginTableId=20)]),
    dict(collateralToken=0, universe=[dict(name="xyz:GOLD", marginTableId=51)],
         marginTables=[[51, dict(marginTiers=[dict(lowerBound="0", maxLeverage=20),
                                             dict(lowerBound="100", maxLeverage=10)])]]),
]


def position(coin, size, value, margin, *, mode="cross", pnl="0", liquidation=None):
    return dict(position=dict(coin=coin, szi=size, positionValue=value, marginUsed=margin,
                              leverage=dict(type=mode, value=5), unrealizedPnl=pnl,
                              liquidationPx=liquidation))


def state(time, maintenance, *positions):
    return dict(time=time, assetPositions=list(positions), crossMaintenanceMarginUsed=maintenance,
                crossMarginSummary=dict(accountValue="125"), marginSummary=dict(accountValue="999"))


class MarketTests(unittest.TestCase):
    def test_selects_usdc_and_resolves_single_and_explicit_tiers(self):
        market = risk.markets(DEXES, METAS)
        self.assertEqual(market.dexes, {"", "xyz", "other"})
        self.assertEqual(market.usdc, {"", "xyz"})
        self.assertEqual(market.tiers, {"SOL": ((0, 10),), "xyz:GOLD": ((0, 20), (100, 10))})

    def test_rejects_ambiguous_or_incomplete_metadata(self):
        for dexes, metas in [
            (DEXES, METAS[:-1]),
            ([None, DEXES[1], DEXES[1]], METAS),
            (DEXES, [METAS[2], METAS[1], METAS[0]]),
            ([None], [dict(METAS[0], collateralToken=False)]),
            ([None], [METAS[1]]),
        ]:
            with self.subTest(dexes=dexes, metas=metas), self.assertRaises(ValueError):
                risk.markets(dexes, metas)


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.market = risk.markets(DEXES, METAS)
        self.spot = dict(balances=[dict(coin="USDT", total="5000"), dict(coin="USDC", total="300", hold="220")],
                         tokenToAvailableAfterMaintenance=[[1, "5000"], [0, "172.5"]])
        self.states = {
            "xyz": state(20000, "7.5", position("xyz:GOLD", "-4", "200", "40", pnl="-3", liquidation="60"),
                         position("xyz:OIL", "1", "200", "40", mode="isolated", pnl="77")),
            "other": state(1, "250", position("other:BTC", "1", "10000", "2000")),
            "": state(18000, "20", position("SOL", "4", "400", "80", pnl="12", liquidation="75"),
                      position("BTC", "-1", "300", "60", mode="isolated", pnl="99")),
        }

    def unified(self):
        return risk.evaluate("unifiedAccount", self.market, self.states, self.spot)

    def test_unified_uses_gross_positions_and_excludes_isolated_margin_once(self):
        result = self.unified()
        self.assertEqual(result["status"], "ok")
        self.assertEqual((result["dexCount"], result["time"]), (2, 18000))
        self.assertEqual(result["isolatedMargin"], 100)
        self.assertEqual(result["equity"], 200)
        self.assertEqual(result["unrealizedPnl"], 9)
        self.assertEqual(result["maintenance"], D("27.5"))
        self.assertEqual(result["buffer"], D("172.5"))
        self.assertEqual(result["ratioPct"], D("13.75"))
        self.assertEqual((result["notional"], result["effectiveLeverage"]), (600, 3))
        self.assertEqual([(p["coin"], p["size"], p["mark"], p["liquidationPx"], p["distancePct"])
                          for p in result["positions"]],
                         [("SOL", 4, 100, "75", 25), ("xyz:GOLD", -4, 50, "60", 20)])
        self.assertEqual(result["scenarios"]["adverse"]["samples"][1]["pnl"], -60)

    def test_standard_uses_main_cross_equity_without_spot_or_another_isolated_deduction(self):
        for mode in ("standard", "default", "disabled", "dexAbstraction"):
            with self.subTest(mode=mode):
                result = risk.evaluate(mode, self.market, self.states, None)
                self.assertEqual(result["status"], "ok")
                self.assertEqual((result["dexCount"], result["notional"]), (1, 400))
                self.assertEqual((result["equity"], result["maintenance"], result["buffer"]), (125, 20, 105))
                self.assertEqual((result["ratioPct"], result["effectiveLeverage"]), (16, D("3.2")))

    def test_optional_available_balance_checks_only_usdc_with_rounding_tolerance(self):
        for available, expected in [("172.50001", "ok"), ("172.499989", "mismatch")]:
            with self.subTest(available=available):
                self.spot["tokenToAvailableAfterMaintenance"][1][1] = available
                self.assertEqual(self.unified()["status"], expected)
        del self.spot["tokenToAvailableAfterMaintenance"]
        self.assertEqual(self.unified()["status"], "ok")

    def test_requires_all_usdc_markets_and_rejects_unknown_collateral(self):
        del self.states["other"]
        self.assertEqual(self.unified()["status"], "ok")
        self.states["new"] = state(20000, "0")
        self.assertEqual(self.unified()["status"], "incomplete")
        del self.states["new"], self.states["xyz"]
        self.assertEqual(self.unified()["status"], "incomplete")
        self.assertEqual(risk.evaluate("standard", self.market, self.states, None)["status"], "ok")

    def test_rejects_market_skew_over_five_seconds(self):
        self.states[""]["time"] = 15000
        self.assertEqual(self.unified()["status"], "ok")
        self.states[""]["time"] -= 1
        self.assertEqual(self.unified()["status"], "mismatch")

    def test_unsupported_account_modes_have_no_estimate(self):
        for mode in ("portfolioMargin", "unknown", None):
            with self.subTest(mode=mode):
                self.assertEqual(risk.evaluate(mode, self.market, {}, None), dict(status="unsupported", mode=mode))

    def test_flat_requires_no_cross_positions_and_no_maintenance(self):
        self.states[""] = state(18000, "0", position("BTC", "1", "100", "20", mode="isolated"))
        self.states["xyz"] = state(20000, "0")
        self.assertEqual(self.unified()["status"], "flat")
        self.states["xyz"]["crossMaintenanceMarginUsed"] = "1"
        self.assertEqual(self.unified()["status"], "incomplete")

    def test_open_cross_position_with_zero_maintenance_is_incomplete(self):
        self.states[""]["crossMaintenanceMarginUsed"] = "0"
        result = risk.evaluate("standard", self.market, self.states, None)
        self.assertEqual(result["status"], "incomplete")

    def test_missing_leg_liquidation_price_preserves_account_estimate(self):
        self.states["xyz"]["assetPositions"][0]["position"]["liquidationPx"] = None
        result = self.unified()
        self.assertEqual(result["buffer"], D("172.5"))
        self.assertIsNone(result["positions"][1]["distancePct"])

    def test_zero_equity_keeps_shortfall_but_omits_ratios(self):
        self.spot = dict(balances=[dict(coin="USDC", total="100")])
        result = self.unified()
        self.assertEqual(result["buffer"], D("-27.5"))
        self.assertIsNone(result["ratioPct"])
        self.assertIsNone(result["effectiveLeverage"])

    def test_missing_tier_table_only_disables_scenarios(self):
        self.market = risk.markets(DEXES, [*METAS[:2], dict(METAS[2], marginTables=[])])
        result = self.unified()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["buffer"], D("172.5"))
        self.assertIsNone(result["scenarios"])
