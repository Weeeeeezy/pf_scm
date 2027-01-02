from decimal import Decimal as D
import threading
from unittest.mock import patch

from analytics import calculator, database, live, sync
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class LiveTests(SyncTestCase):
    def test_live_aggregate_and_stale(self):
        stamp = BASE
        def positions(size, factor, mode="isolated"):
            return (stamp, {"SOL": dict(size=str(size), mark="60", leverage=factor,
                                         mode=mode, marginUsed="10.44")})
        data = {"B":positions("-14.75",5,"cross"), "A":positions("1.62",5),
                "A1":positions(".82",1), "A2":positions("12.31",3)}
        result = live.compare(CFG, data, True)
        row = result["rows"][0]
        self.assertEqual(row["status"], "BALANCED")
        self.assertEqual(row["target"], D("-14.75"))
        self.assertEqual(row["delta"], 0)
        self.assertEqual([(leg["leverage"], leg["mode"]) for leg in row["legs"]],
                         [(5, "cross"), (5, "isolated"), (1, "isolated"), (3, "isolated")])
        self.assertEqual(result["pumpMargin"], D("31.32"))
        self.assertEqual(result["hedgeMargin"], D("10.44"))
        self.assertEqual(result["totalMargin"], D("41.76"))
        stale = live.compare(CFG, data, False)
        self.assertEqual(stale["rows"][0]["status"], "STALE")
        self.assertIsNone(stale["totalMargin"])
        data["A"] = (stamp - 20000, data["A"][1])
        self.assertFalse(live.compare(CFG, data, True)["fresh"])
        del data["A"]
        partial = live.compare(CFG, data, True)
        self.assertIsNone(partial["totalMargin"])
        row = partial["rows"][0]
        self.assertIsNone(row["exposure"])
        self.assertEqual(row["status"], "STALE")

    def test_margin_counts_both_sides_and_one_shared_hedge_per_contract(self):
        snapshots = {w.name: (BASE, {}) for w in CFG.wallets}
        self.assertEqual(live.compare(CFG, snapshots, True)["totalMargin"], 0)
        snapshots["A"][1]["SOL"] = dict(size="3", mark="60", marginUsed="36.123456")
        snapshots["A1"][1]["SOL"] = dict(size="-1", mark="60", marginUsed="12")
        snapshots["B"][1]["SOL"] = dict(size="-2", mark="60", marginUsed="12.000001")
        snapshots["A"][1]["NEAR"] = dict(size="1", mark="3", marginUsed="0.3")
        result = live.compare(CFG, snapshots, True)
        self.assertEqual(result["totalMargin"], D("60.423457"))
        snapshots["B"][1]["SOL"]["marginUsed"] = None
        result = live.compare(CFG, snapshots, True)
        self.assertIsNone(result["totalMargin"])

    def test_liquidation_uses_hedge_mark_and_adverse_direction(self):
        snapshots = {w.name: (BASE + 1, {}) for w in CFG.wallets}
        snapshots["A"][1]["SOL"] = dict(size="2", mark="101", liquidationPx="40")
        self.assertIsNone(live.compare(CFG, snapshots, True)["rows"][0]["hedgeLiquidation"])
        for size, price, pct in [("-2", "218.65", "118.65"), ("2", "97.5", "2.5"),
                                 ("2", "101", "0"), ("-2", "99", "0"), ("2", "100", "0")]:
            with self.subTest(size=size, price=price):
                snapshots["B"] = BASE, {"SOL": dict(size=size, mark="100", liquidationPx=price)}
                row = live.compare(CFG, snapshots, True)["rows"][0]
                self.assertEqual(row["mark"], D("101"))
                self.assertEqual(row["hedgeLiquidation"],
                                 dict(mark=D("100"), price=price, distancePct=D(pct), time=BASE))
                self.assertIsNone(live.compare(CFG, snapshots, False)["rows"][0]["hedgeLiquidation"])

    def test_missing_liquidation_price_preserves_position(self):
        pos = dict(coin="SOL", szi="2", positionValue="200")
        snapshots = {w.name: (BASE, {}) for w in CFG.wallets}
        for price in [None, "", "NaN", "Infinity", "invalid", "0", "-1"]:
            with self.subTest(price=price):
                if price is not None:
                    pos["liquidationPx"] = price
                snapshots["B"] = live.account_snapshot(dict(time=BASE, assetPositions=[dict(position=pos)]))
                row = live.compare(CFG, snapshots, True)["rows"][0]
                self.assertEqual(row["status"], "EXTRA")
                self.assertIsNone(row["hedgeLiquidation"]["distancePct"])
                self.assertIsNone(row["hedgeLiquidation"]["price"])

    def test_liquidation_stream_updates_without_spurious_margin_and_expires_independently(self):
        monitor = live.Monitor(self.path, CFG, threading.Event())
        def send(stamp, price):
            pos = dict(coin="SOL", szi="-25.58", positionValue="1534.4163", marginUsed="306.88",
                       liquidationPx=price)
            state = dict(time=stamp, assetPositions=[dict(position=pos)])
            monitor.event("clearinghouseState", dict(user=CFG.wallets[0].address, clearinghouseState=state))
            current = monitor.current()
            self.assertFalse(current["fresh"])  # Pump.fun not connected yet.
            return current["rows"][0]["hedgeLiquidation"]

        first = send(BASE, "131.1542046568")
        self.assertEqual(first["mark"], D("59.985"))
        self.assertEqual(round(first["distancePct"], 2), D("118.65"))
        self.assertEqual(send(BASE + 1, "61.1847")["distancePct"], 2)
        self.assertIsNone(send(BASE + 2, None)["distancePct"])
        self.assertEqual(monitor.current()["marginRevision"], 1)
        self.assertFalse(monitor.drain())
        with database.connect(self.path) as db:
            self.assertEqual(database.margin_history(db, CFG, "B", "SOL", None, None)[0], 1)
        with patch("analytics.live.monotonic", return_value=monitor.seen["B"] + live.MAX_AGE + 1):
            self.assertIsNone(monitor.current()["rows"][0]["hedgeLiquidation"])
        monitor.update("B", (BASE + 3, {}))
        self.assertEqual(monitor.current()["rows"], [])

    def test_rest_quote_expires_during_sync_and_is_not_live_after_restart(self):
        self.api.fill("B", 1, "-1")
        def info(kind, user, **params):
            data = self.api(kind, user, **params)
            if kind == "clearinghouseState" and data["assetPositions"]:
                data["assetPositions"][0]["position"]["liquidationPx"] = "75"
            return data
        monitor = live.Monitor(self.path, CFG, threading.Event())
        with patch("analytics.sync.monotonic", return_value=100):
            sync.sync(self.path, CFG, info, monitor)
        with patch("analytics.live.monotonic", return_value=100 + live.MAX_AGE + 1):
            self.assertIsNone(monitor.current()["rows"][0]["hedgeLiquidation"])
        restart = live.Monitor(self.path, CFG, threading.Event())
        self.assertIsNone(restart.current()["rows"][0]["hedgeLiquidation"])
        self.api.now += 1000
        _, added = sync.sync(self.path, CFG, info, restart)
        self.assertEqual(added["fills"], 0)
        self.assertEqual(restart.current()["rows"][0]["hedgeLiquidation"]["price"], "75")

    def test_wrong_side_partial_oversized_and_unrelated_hedge(self):
        def pos(qty):
            return {"size":str(qty), "mark":"60"}
        def rows(a, b, a1=0):
            data = {w.name:(BASE, {}) for w in CFG.wallets}
            for name, qty in (("A",a),("B",b),("A1",a1)):
                if qty:
                    data[name][1]["SOL"] = pos(qty)
            data["B"][1]["BTC"] = pos(1)
            return live.compare(CFG, data, True)["rows"]
        for b, status in [(0,"MISSING"),(1,"SAME_SIDE"),(-1,"SHORTFALL"),(-3,"EXCESS")]:
            btc, sol = rows(2, b)
            self.assertEqual(btc["status"], "EXTRA")
            self.assertEqual(sol["status"], status)
            self.assertEqual(sol["exposure"], abs(2+b)*60)
        self.assertEqual(rows(2,0,-2)[1]["status"], "OFFSET")

    def test_stream_refresh_does_not_skip_history_or_overwrite_past_leverage(self):
        self.run_sync()
        wake = threading.Event()
        monitor = live.Monitor(self.path, CFG, wake)
        self.assertFalse(monitor.current()["fresh"])
        saved = self.api.now
        address = CFG.wallets[1].address
        monitor.event("userFills", dict(user=address, isSnapshot=True))
        self.assertFalse(wake.is_set())
        monitor.event("userFills", dict(user=address, isSnapshot=False))
        self.assertTrue(wake.is_set())
        events = monitor.drain()
        self.assertEqual(events, {("A", "fills")})
        factor = 5
        def api(kind, user, **params):
            data = self.api(kind, user, **params)
            if kind == "clearinghouseState":
                for item in data["assetPositions"]:
                    item["position"].update(leverage=dict(type="cross",value=factor), marginUsed="20.14")
            return data
        self.api.now += 4000
        self.api.fill("A", self.api.now-BASE-1, 1)
        self.api.fund("A", self.api.now-BASE, "1", ".01")
        self.assertEqual(sync.refresh_events(self.path, CFG, api, events, monitor)["fills"], 1)
        self.assertEqual(sync.refresh_events(self.path, CFG, api, events, monitor)["fills"], 0)
        with database.connect(self.path) as db:
            self.assertEqual(set(database.watermarks(db, CFG).values()), {saved})
            saved_book = database.load_book(db, CFG)
        self.assertEqual(calculator.report(saved_book)["all"]["pumpMargin"]["entry"], D(20))
        factor = 10
        self.api.now += 1000
        sync.refresh_events(self.path, CFG, api, {("A","settings")}, monitor)
        self.api.now += 1000
        self.api.fill("A", self.api.now-BASE, 1)
        _, added = sync.sync(self.path, CFG, api)
        self.assertEqual(added, {"fills":1, "orders":0, "funding":1})
        with database.connect(self.path) as db:
            book = database.load_book(db, CFG)
        self.assertEqual(calculator.report(book)["all"]["pumpMargin"]["entry"], D(30))
        self.assertEqual([x["leverage"] for x in book["fills"]], [5,10])

    def test_fill_stream_precedes_rest_and_confirmation_enriches_without_duplicate(self):
        self.run_sync()
        monitor = live.Monitor(self.path, CFG, threading.Event())
        t = self.api.now - BASE + 2000
        self.api.now += 3000
        self.api.fill("A", t, "8.16", "60.178")
        b = self.api.fill("B", t + 900, "-8.16", "60.177", fee=".22", builder=".01")
        def delayed(kind, user, **kw):
            return [] if kind == "userFillsByTime" and user == CFG.wallets[0].address else self.api(kind, user, **kw)
        receipt = {k:v for k,v in b.items() if k != "builderFee"}
        monitor.event("userFills", dict(user=CFG.wallets[0].address, fills=[receipt, receipt]))
        events = monitor.drain()
        added = sync.refresh_events(self.path, CFG, delayed, events | {("A","fills")}, monitor)
        self.assertEqual(added["fills"], 2)
        with database.connect(self.path) as db:
            result = calculator.report(database.load_book(db, CFG))
        self.assertFalse(result["alerts"])
        self.assertEqual(result["mirrored"]["cycles"], 1)
        self.assertEqual(result["all"]["net"], D("-.22816"))
        confirmed = self.run_sync()
        self.assertEqual(self.added["fills"], 0)
        self.assertEqual(confirmed["all"]["count"], 2)
        self.assertEqual(confirmed["all"]["builder"], D(".01"))
        self.assertEqual(confirmed["all"]["net"], result["all"]["net"])

    def test_position_arrives_before_receipt_schedules_recheck(self):
        self.run_sync()
        monitor = live.Monitor(self.path, CFG, threading.Event())
        self.api.fill("A", self.api.now - BASE, "8.16")
        def delayed(kind, **kw):
            return [] if kind == "userFillsByTime" else self.api(kind, **kw)
        sync.refresh_events(self.path, CFG, delayed, {("A","fills")}, monitor)
        self.assertEqual(monitor.drain(), {("A","retry")})
        sync.refresh_events(self.path, CFG, self.api, {("A","fills")}, monitor)
        self.assertFalse(monitor.drain())
        with database.connect(self.path) as db:
            self.assertFalse(calculator.report(database.load_book(db, CFG))["alerts"])
