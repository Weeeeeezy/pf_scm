from dataclasses import replace
from decimal import Decimal as D
import threading
from unittest.mock import patch

from analytics import calculator, database, live, sync
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class MarginTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.api.now = BASE + 100
        self.cfg = replace(CFG, call_leader="A")
        self.used = "18.76"

    def info(self, kind, user, **params):
        data = self.api(kind, user, **params)
        if kind == "clearinghouseState":
            for item in data["assetPositions"]:
                item["position"].update(leverage=dict(value=5, type="isolated"), marginUsed=self.used)
        return data

    def replay(self):
        _, self.added = sync.sync(self.path, self.cfg, self.info)
        with database.connect(self.path) as db:
            book = database.load_book(db, self.cfg)
            self.fills = calculator.ledger(book, wallet="A1")
            self.count, self.samples = database.margin_history(db, self.cfg, "A1", "SOL", None, None)
        return calculator.report(book)

    def test_enter_add_reduce_flat_and_restart(self):
        self.api.fill("A", 10, 4)
        self.api.fill("A1", 50, 1)
        self.assertEqual(self.replay()["calls"]["actual"], D("18.76"))
        self.api.now += 100
        self.api.fill("A1", 120, 2)
        self.used = "57.8"
        result = self.replay()
        self.assertEqual(D(self.fills[0]["marginAfter"]), D("57.8"))
        self.assertEqual(result["calls"]["margin"], D("58.76"))  # 18.76 + 2 * 100 / 5
        self.assertEqual(result["calls"]["estimated"], 40)
        self.api.now += 100
        self.api.fill("A1", 225, -1)
        self.used = "38.25"
        self.replay()
        self.assertEqual(self.fills[0]["marginTime"], BASE + 300)
        self.api.now += 100
        self.api.fill("A1", 350, -2)
        closed = self.replay()
        self.assertEqual([r["marginKind"] for r in self.fills], ["flat", "actual", "actual", "actual"])
        self.assertEqual(self.fills[1]["marginMode"], "isolated")
        self.assertEqual(self.fills[1]["marginMark"], "60.41")
        # Exits affect the group's position PnL, never its entry margin or matched rows.
        group, = result["calls"]["groups"]
        self.assertEqual(group["callPositions"], result["callPositions"])
        expected = dict(result["calls"], groups=[dict(group, callPositions=closed["callPositions"])])
        self.assertEqual(closed["calls"], expected)
        for _ in range(2):
            database.initialize(self.path)
            self.assertEqual(self.replay(), closed)
            self.assertFalse(sum(self.added.values()))
            self.assertEqual(self.count, 3)
        with database.connect(self.path) as db:
            count, rows = database.margin_history(db, self.cfg, "A1", "SOL", BASE+100, BASE+300, limit=1)
            self.assertEqual(count, 2)
            self.assertEqual(rows[0]["time"], BASE+200)

    def test_stream_before_rest_preserves_short_lived_margin(self):
        self.replay()
        monitor = live.Monitor(self.path, self.cfg, threading.Event())
        self.api.fill("A1", 125, 1)
        self.api.now = BASE + 145
        state = self.info("clearinghouseState", CFG.wallets[2].address, dex="")
        for _ in range(2):
            monitor.event("clearinghouseState", dict(user=CFG.wallets[2].address, clearinghouseState=state))
        self.assertEqual(monitor.current()["marginRevision"], 1)
        self.replay()  # Identical REST observation.
        self.assertEqual(self.count, 1)
        self.api.fill("A1", 150, 2)
        self.api.now = BASE + 155
        self.used = "56.42"
        monitor.update("A1", live.account_snapshot(self.info("clearinghouseState", CFG.wallets[2].address, dex="")))
        self.api.fill("A1", 160, -3)
        self.api.now = BASE + 170
        self.replay()
        self.assertEqual(self.count, 2)
        self.assertEqual([r["marginAfter"] for r in self.fills], ["0", "56.42", "18.76"])

    def test_live_margin_without_a_new_trade_updates_only_margin_history(self):
        self.api.fill("A1", 50, 1)
        self.replay()
        monitor = live.Monitor(self.path, self.cfg, threading.Event())
        self.api.now += 30
        self.used = "18.79"
        monitor.update("A1", live.account_snapshot(self.info("clearinghouseState", CFG.wallets[2].address, dex="")))
        self.assertEqual(monitor.current()["marginRevision"], 1)
        self.assertFalse(monitor.drain())
        with database.connect(self.path) as db:
            total, latest = database.margin_history(db, self.cfg, "", "", None, None, limit=1)
            _, earlier = database.margin_history(db, self.cfg, "", "", None, None, limit=1, offset=1)
            self.assertEqual(total, 2)
            self.assertEqual([latest[0]["marginUsed"], earlier[0]["marginUsed"]], ["18.79", "18.76"])
            self.assertEqual(database.margin_history(db, self.cfg, "", "BTC", None, None, limit=1), (0, []))

    def test_close_then_reopen_same_size_cannot_reuse_later_snapshot(self):
        for time, qty in [(10, 1), (20, -1), (30, 1)]:
            self.api.fill("A1", time, qty)
        self.replay()
        self.assertEqual([f["marginKind"] for f in self.fills], ["actual", "flat", "estimated"])
        self.assertEqual(D(self.fills[-1]["marginAfter"]), 20)
        self.assertIsNone(self.fills[-1]["marginTime"])

    def test_stale_wrong_sign_or_missing_amount_is_never_actual(self):
        self.api.fill("A1", 10, 1)
        self.api.now = BASE + 5011
        self.replay()
        self.assertEqual(self.fills[0]["marginKind"], "estimated")
        with database.connect(self.path) as db:
            journal = database.journal(db, self.cfg)
        for t, size, used in [(9, "1", "20"), (11, "-1", "20"), (12, "1", None)]:
            journal["A1"]["margins"] = {"SOL": [dict(time=BASE+t, size=size, marginUsed=used)]}
            self.assertEqual(sync.build(self.cfg, journal)["fills"][0]["marginKind"], "estimated")

    def test_flip_keeps_observation_only_on_new_side(self):
        self.api.fill("A1", 10, 1)
        self.api.fill("A1", 20, -3)
        new, old = self.replay()["cycles"]
        self.assertEqual(old["legs"][-1]["marginKind"], "flat")
        self.assertIsNone(old["legs"][-1]["marginTime"])
        self.assertEqual(new["legs"][0]["marginKind"], "actual")

    def test_same_millisecond_and_split_hedge_only_publish_one_observation(self):
        self.api.fill("A1", 20, 1)
        self.api.fill("A1", 20, 2)
        self.api.fill("A2", 21, 1)
        self.api.fill("B", 25, -4)
        report = self.replay()
        self.assertEqual([f["marginKind"] for f in self.fills], ["estimated", "actual"])
        parts = [leg for c in report["cycles"] for leg in c["legs"] if leg["wallet"] == "B"]
        self.assertEqual([p["marginKind"] for p in parts], ["shared", "shared"])
        self.assertTrue(all(p["marginAfter"] is None for p in parts))

    def test_failed_publication_rolls_back_rest_sample(self):
        self.api.fill("A1", 20, 1)
        with patch.object(database, "cache", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.replay()
        with database.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM margin_snapshots").fetchone()[0], 0)

    def test_old_snapshot_migrated_once_without_false_attribution(self):
        self.api.fill("A1", 30, 1)
        self.api.now = BASE + 70_000
        self.replay()
        with database.connect(self.path) as db, db:
            db.execute("DROP TABLE margin_snapshots")
        for _ in range(2):
            database.initialize(self.path)
        self.replay()
        self.assertEqual(self.count, 1)
        self.assertEqual(self.fills[0]["marginKind"], "estimated")
