from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

from analytics import live, risk
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class RiskFeedTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.monitor = live.Monitor(self.path, CFG, Event())
        self.feed = self.monitor.risk
        self.user = CFG.wallets[0].address
        self.monitor.modes[CFG.hedge] = "unifiedAccount", 200
        self.meta = ([None, dict(name="xyz"), dict(name="other")], [
            dict(collateralToken=0, universe=[dict(name="SOL", marginTableId=10)]),
            dict(collateralToken=0, universe=[]), dict(collateralToken=1, universe=[])])
        self.main = dict(time=BASE, crossMaintenanceMarginUsed="5", assetPositions=[
            dict(position=dict(coin="SOL", szi="2", positionValue="100", unrealizedPnl="10",
                               leverage=dict(type="cross", value=5)))])
        self.dex = dict(time=BASE, crossMaintenanceMarginUsed="0", assetPositions=[])
        self.spot = dict(balances=[dict(coin="USDC", total="80")], tokenToAvailableAfterMaintenance=[[0, "75"]])
        self.clock = Mock(return_value=100)
        for module in ("analytics.live", "analytics.risk_feed"):
            clock = patch(module + ".monotonic", self.clock)
            clock.start()
            self.addCleanup(clock.stop)

    def push(self, user, main):
        self.monitor.event("allDexsClearinghouseState", dict(
            user=user, clearinghouseStates=[["xyz", self.dex], ["", main]]))
        self.monitor.event("spotState", dict(user=user, spotState=self.spot))

    def current(self):
        return self.monitor.current()["hedgeRisk"]

    def test_only_hedge_and_no_persistence_or_trigger(self):
        self.feed.market, self.feed.expires = risk.markets(*self.meta), 300
        self.push(CFG.wallets[1].address, self.main)
        self.assertEqual(self.current()["status"], "pending")
        self.push(self.user.upper(), self.main)
        self.assertFalse(self.monitor.current()["fresh"])
        self.assertEqual(self.current()["buffer"], 75)
        self.assertFalse(self.monitor.snapshots)
        self.assertFalse(self.monitor.drain())
        self.clock.return_value = 113
        self.push(self.user, self.main)
        self.assertEqual(self.current()["status"], "stale")
        self.clock.return_value = 201
        self.push(self.user, self.main)
        self.assertEqual(self.current()["status"], "pending")

    def test_mismatch_and_bad_market_do_not_break_monitor(self):
        self.feed.market, self.feed.expires = risk.markets(*self.meta), 150
        self.push(self.user, self.main)
        self.clock.return_value = 106
        self.feed.spot(self.spot)
        self.assertEqual(self.current()["status"], "mismatch")
        self.push(self.user, dict(self.main, time=BASE + 1, crossMaintenanceMarginUsed="NaN"))
        self.assertEqual(self.current()["status"], "incomplete")
        self.push(self.user, dict(self.main, time=BASE + 2, crossMaintenanceMarginUsed="6"))
        self.assertEqual(self.current()["status"], "mismatch")
        self.clock.return_value = 151
        self.push(self.user, self.main)
        self.assertEqual(self.current()["status"], "stale")

    def test_rest_fallback_fetches_only_usdc_reuses_metadata_and_preserves_newer_tick(self):
        api = Mock()
        api.risk_metadata.return_value = self.meta
        api.risk_state.side_effect = lambda addr, dex: {None: self.spot, "": self.main, "xyz": self.dex}[dex]
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.feed._refresh(api, pool)
            self.assertEqual(self.current()["buffer"], 75)
            self.assertEqual({c.args for c in api.risk_state.call_args_list},
                             {(self.user, dex) for dex in ("", "xyz", None)})
            self.clock.return_value = 104
            self.feed._refresh(api, pool)
            self.assertEqual(api.risk_state.call_count, 3)
            self.clock.return_value = 110
            self.feed._refresh(api, pool)
            self.assertEqual(api.risk_state.call_count, 6)
            api.risk_metadata.assert_called_once()
        self.push(self.user, dict(self.main, time=BASE + 1))
        self.feed._update({"": self.main, "xyz": self.dex}, 109, dict(balances=[]))
        self.assertEqual(self.current()["buffer"], 75)
        self.assertEqual(self.feed.states[""]["time"], BASE + 1)
