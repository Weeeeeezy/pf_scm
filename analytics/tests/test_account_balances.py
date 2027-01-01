import json
from decimal import Decimal as D
from threading import Event
from unittest.mock import Mock, patch

from analytics import collector, database, live
from analytics.config import Config, Wallet
from analytics.events import spot_usdc
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class AccountBalances(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = Config(CFG.network, CFG.wallets, observers=(Wallet("outside", "0x" + "9"*40),))
        self.monitor = live.Monitor(self.path, self.cfg, Event())

    def test_api_uses_exactly_one_collateral_source(self):
        api = collector.PublicAPI(CFG)
        spot = dict(balances=[dict(coin="HYPE", total="19.3"),
                              dict(coin="USDC", total="1670.40614157", hold="98.46")])
        for mode in ("unifiedAccount", "portfolioMargin"):
            with patch.object(api, "_public", side_effect=[mode, spot]) as read:
                self.assertEqual(api.usdc_balance("addr"), (mode, D("1670.40614157")))
                self.assertEqual([call.args[1] for call in read.call_args_list],
                                 ["userAbstraction", "spotClearinghouseState"])
        for mode in ("disabled", "default", "dexAbstraction", "standard"):
            state = dict(marginSummary=dict(accountValue="275.75"), withdrawable="200")
            with patch.object(api, "_public", return_value=state) as read:
                self.assertEqual(api.usdc_balance("addr", mode), (mode, D("275.75")))
                read.assert_called_once_with(api.url, "clearinghouseState", user="addr", dex="")
        with patch.object(api, "_public", return_value="unknown"), self.assertRaises(ValueError):
            api.usdc_balance("addr")

    def test_absent_usdc_and_unusable_responses_are_distinct(self):
        self.assertEqual(spot_usdc(dict(balances=[])), 0)
        self.assertEqual(spot_usdc(dict(balances=[dict(coin="HYPE", total="7")])), 0)
        for balances in (None, {}, [dict(coin="USDC", total="NaN")],
                         [dict(coin="USDC", total="2")] * 2):
            with self.subTest(balances=balances), self.assertRaises(ValueError):
                spot_usdc(dict(balances=balances))

    def poll(self, api):
        stop = Event()
        with patch.object(stop, "wait", side_effect=lambda delay: stop.set()):
            self.monitor.poll_balances(api, stop)

    def accounts(self):
        return {row["name"]: row for row in self.monitor.current()["accounts"]}

    def test_separate_ages_and_margin_sum_with_no_database_changes(self):
        self.assertTrue(all(c["balance"] is None and c["marginUsed"] is None
                            for c in self.accounts().values()))
        api = Mock()
        api.usdc_balance.return_value = ("unifiedAccount", D(0))
        with patch("analytics.live.monotonic", return_value=100), patch("analytics.live.time", return_value=12345):
            self.poll(api)
            self.monitor.update("B", (BASE, {
                "SOL": dict(size="-3", mark="60", marginUsed="10.000001"),
                "ZEC": dict(size="0.5", mark="1000", marginUsed="88.46")}), notify=False)
            self.monitor.update("A", (BASE, {}), notify=False)
            self.monitor.update("A1", (BASE, {"BTC": dict(size=".1", mark="1000")}), notify=False)
            rows = self.accounts()
        self.assertEqual(list(rows), ["B", "A", "A1", "A2"])
        self.assertEqual(api.usdc_balance.call_count, 4)
        self.assertEqual(rows["B"], dict(name="B", hedge=True, mode="unifiedAccount",
            balance=D(0), balanceFresh=True, balanceTime=12345000,
            solanaAddress=None, solanaBalance=None, solanaTime=None, solanaFresh=False,
            positionsFresh=True, marginUsed=D("98.460001"), marginFresh=True, marginTime=BASE))
        self.assertEqual(rows["A"]["marginUsed"], 0)
        self.assertTrue(rows["A"]["marginFresh"])
        self.assertIsNone(rows["A1"]["marginUsed"])
        self.assertTrue(rows["A1"]["positionsFresh"])  # Size known, margin missing.
        self.assertFalse(rows["A2"]["positionsFresh"])
        self.assertIsNone(rows["A2"]["marginUsed"])
        with patch("analytics.live.monotonic", return_value=101 + live.MAX_AGE):
            row = self.accounts()["B"]
            self.assertTrue(row["balanceFresh"])
            self.assertFalse(row["marginFresh"])
            self.assertFalse(row["positionsFresh"])
            self.assertIsNone(row["marginUsed"])
        with patch("analytics.live.monotonic", return_value=101 + live.MAX_BALANCE_AGE):
            self.monitor.update("B", (BASE + 1, {}), notify=False)
            row = self.accounts()["B"]
            self.assertTrue(row["marginFresh"])
            self.assertFalse(row["balanceFresh"])
            self.assertIsNone(row["balance"])
        self.assertFalse(self.monitor.drain())
        with database.connect(self.path) as db:
            self.assertIsNone(database.report_time(db, self.cfg))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM margin_snapshots").fetchone()[0], 0)

    def test_partial_balance_error_never_invalidates_position_feed(self):
        for w in self.cfg.wallets:
            self.monitor.update(w.name, (BASE, {}), notify=False)
        api = Mock()
        api.usdc_balance.return_value = ("unifiedAccount", D("7.5"))
        self.poll(api)
        self.assertTrue(self.accounts()["B"]["balanceFresh"])

        def partial(address, mode):
            if address == CFG.wallets[0].address:
                raise TimeoutError
            return mode, D("0.02")

        api.usdc_balance.side_effect = partial
        with self.assertLogs("uvicorn.error", level="WARNING"):
            self.poll(api)
        rows = self.accounts()
        self.assertIsNone(rows["B"]["balance"])
        self.assertFalse(rows["B"]["balanceFresh"])
        self.assertEqual(rows["B"]["marginUsed"], 0)
        self.assertEqual(rows["A"]["balance"], D("0.02"))
        self.assertTrue(self.monitor.current()["fresh"])

    def test_notional_is_positive_and_uses_each_legs_own_mark(self):
        snapshots = {w.name: (BASE, {}) for w in self.cfg.wallets}
        snapshots["B"] = BASE, {"PUMP": dict(size="-13117", mark=".003826", marginUsed="10")}
        snapshots["A"] = BASE + 1, {"PUMP": dict(size="13117", mark=".003828", marginUsed="50")}
        row, = live.compare(self.cfg, snapshots, True)["rows"]
        self.assertEqual(row["mark"], D(".003828"))
        self.assertEqual(row["exposure"], 0)
        self.assertEqual([leg["notionalUsd"] for leg in row["legs"]],
                         [D(13117) * D(".003826"), D(13117) * D(".003828")])

    def test_mode_cache_expires_independently_of_successful_polls(self):
        api, stop = Mock(), Event()
        api.usdc_balance.return_value = ("unifiedAccount", D(5))
        with patch("analytics.live.monotonic", return_value=100) as now:
            def advance(delay):
                if now.return_value == 100:
                    now.return_value += delay
                elif now.return_value < 100 + live.MODE_TTL:
                    now.return_value = 100 + live.MODE_TTL
                else:
                    stop.set()
            with patch.object(stop, "wait", side_effect=advance):
                self.monitor.poll_balances(api, stop)
        for w in CFG.wallets:
            modes = [call.args[1] for call in api.usdc_balance.call_args_list if call.args[0] == w.address]
            self.assertEqual(modes, [None, "unifiedAccount", None])

    def spot(self, wallet, value):
        state = dict(balances=[dict(coin="USDC", total=value, hold="1")])
        self.monitor.event("spotState", dict(user=wallet.address, spotState=state))

    def test_only_confirmed_unified_accounts_accept_spot_stream(self):
        api = Mock()
        modes = dict(zip((w.address for w in CFG.wallets),
                         ("unifiedAccount", "disabled", "portfolioMargin", "default")))
        api.usdc_balance.side_effect = lambda addr, mode: (modes[addr], D(2))
        with patch("analytics.live.monotonic", return_value=100) as now:
            self.spot(CFG.wallets[0], "5")
            self.assertIsNone(self.accounts()["B"]["balance"])
            self.poll(api)
            for w in CFG.wallets:
                self.spot(w, "5.01")
            self.assertEqual([x["balance"] for x in self.accounts().values()], [D("5.01"), 2, 2, 2])
            self.poll(api)
            self.assertEqual(api.usdc_balance.call_count, 7)  # WS replaces only the unified REST call.
            self.assertEqual(self.accounts()["B"]["balance"], D("5.01"))
            now.return_value += live.MAX_AGE + 1
            self.poll(api)
            self.assertEqual(api.usdc_balance.call_count, 11)
            self.assertEqual(self.accounts()["B"]["balance"], 2)
            now.return_value += live.MODE_TTL
            self.spot(CFG.wallets[0], "9")
            self.assertIsNone(self.accounts()["B"]["balance"])
            modes[CFG.wallets[0].address] = "disabled"
            self.poll(api)
            self.spot(CFG.wallets[0], "9")
            self.assertEqual(self.accounts()["B"]["mode"], "disabled")
            self.assertEqual(self.accounts()["B"]["balance"], 2)
            self.assertFalse(self.monitor.drain())

    def test_concurrent_spot_tick_survives_slow_rest_and_failed_rest(self):
        api = Mock()
        api.usdc_balance.return_value = ("unifiedAccount", D(5))
        self.poll(api)
        def delayed(address, mode):
            if address == CFG.wallets[0].address:
                self.spot(CFG.wallets[0], "11.123456")
            if address == CFG.wallets[1].address:
                self.spot(CFG.wallets[1], "22")
                raise TimeoutError
            return mode, D(10)

        api.usdc_balance.side_effect = delayed
        with self.assertLogs("uvicorn.error", level="WARNING"):
            self.poll(api)
        rows = self.accounts()
        self.assertEqual(rows["B"]["balance"], D("11.123456"))
        self.assertEqual(rows["A"]["balance"], 22)
        self.assertEqual(rows["A1"]["balance"], 10)

    def test_hedge_and_nine_sources_keep_streaming_with_an_eleventh_account(self):
        extra = tuple(Wallet(f"extra{i}", f"0x{i:040x}") for i in range(1, 8))
        cfg = Config(CFG.network, CFG.wallets + extra, observers=self.cfg.observers)
        monitor = live.Monitor(self.path, cfg, Event())
        stop, status = Event(), {}
        with patch("websockets.sync.client.connect") as connect:
            ws = connect.return_value.__enter__.return_value
            def receive(timeout):
                stop.set()
                return '{"channel":"pong"}'
            ws.recv.side_effect = receive
            collector.listen(cfg, monitor, stop, status)
        subscribed = [json.loads(c.args[0])["subscription"] for c in ws.send.call_args_list]
        self.assertEqual(status["stream"], "WebSocket + REST")
        self.assertEqual([s["user"] for s in subscribed if s["type"] == "allDexsClearinghouseState"],
                         [cfg.wallets[0].address])
        for kind in ("clearinghouseState", "spotState", "userFills", "userFundings"):
            self.assertEqual([s["user"] for s in subscribed if s["type"] == kind],
                             [w.address for w in cfg.wallets[:10]])

        for w in cfg.wallets:
            monitor.update(w.name, (BASE, {}), notify=False)
        # A position change on the REST-only wallet must wake the journal worker.
        position = dict(coin="ZEC", szi="0.97", positionValue="1030.14")
        api = Mock(return_value=dict(time=BASE+3000, assetPositions=[dict(position=position)]))
        stop = Mock()
        stop.wait.side_effect = [False, True]
        monitor.backup(api, stop)
        api.assert_called_once_with("clearinghouseState", user=extra[-1].address, dex="")
        self.assertEqual(monitor.drain(), {(extra[-1].name, "fills")})
        current = monitor.current()
        self.assertTrue(current["fresh"])
        self.assertEqual(current["rows"][0]["sourceSize"], D("0.97"))
        self.assertEqual(len(current["accounts"]), 11)

    def test_optional_spot_errors_do_not_disconnect_positions(self):
        api, stop, connection = Mock(), Event(), Mock()
        api.usdc_balance.return_value = ("unifiedAccount", D(2))
        self.poll(api)
        user = CFG.wallets[0].address
        frames = iter([
            dict(channel="error", data="subscription failed: allDexsClearinghouseState"),
            dict(channel="allDexsClearinghouseState", data=None),
            dict(channel="error", data="subscription failed: spotState"),
            dict(channel="spotState", data=None),
            dict(channel="spotState", data=dict(user=user, spotState={"balances":[{"coin":"USDC", "total":"x"}]})),
            dict(channel="spotState", data=dict(user=user, spotState={"balances":[]})),
            dict(channel="clearinghouseState", data=dict(user=user, clearinghouseState=dict(
                time=BASE, assetPositions=[]))),
        ])
        def recv(timeout):
            message = next(frames)
            if message["channel"] == "clearinghouseState":
                stop.set()
            return json.dumps(message)
        connection.recv.side_effect = recv
        status = {}
        with self.assertLogs(level="WARNING"), patch("websockets.sync.client.connect") as connect:
            connect.return_value.__enter__.return_value = connection
            collector.listen(self.cfg, self.monitor, stop, status)
        self.assertEqual(connect.call_count, 1)
        subscriptions = [json.loads(c.args[0])["subscription"] for c in connection.send.call_args_list]
        self.assertEqual([s for s in subscriptions if s["type"] == "spotState"],
                         [dict(type="spotState", user=w.address) for w in CFG.wallets])
        self.assertEqual(status["stream"], "WebSocket")
        self.assertEqual(self.accounts()["B"]["balance"], 0)
        self.assertEqual(self.accounts()["B"]["marginUsed"], 0)
