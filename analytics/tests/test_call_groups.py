from dataclasses import replace
from decimal import Decimal as D
import json

from analytics import calculator, database, sync
from analytics.config import ArchivedGroup, CallGroup, Wallet, load_config
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class CallGroupTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        extra = tuple(Wallet(name, "0x" + digit * 40)
                      for name, digit in (("A3", "5"), ("idle", "6"), ("outside", "7")))
        for w in extra:
            self.api.by_address[w.address] = w.name
            self.api.data[w.name] = dict(userFillsByTime=[], userFunding=[], historicalOrders=[])
        self.cfg = replace(CFG, wallets=CFG.wallets + extra[:2], observers=extra[2:], call_groups=(
            CallGroup("A", ("A1", "idle"), ("outside",)), CallGroup("A2", ("A3",))))
        with database.connect(self.path) as db, db:
            for w in self.cfg.wallets + self.cfg.observers:
                database.sample(db, database.wallet_id(db, self.cfg, w), "SOL", BASE, 2, "isolated")

    def report(self, cfg=None, **filters):
        with database.connect(self.path) as db:
            return calculator.report(database.load_book(db, cfg or self.cfg), **filters)

    def test_active_call_margin_keeps_closed_followers_but_only_for_open_signals(self):
        self.api.now = BASE + 23
        fill = self.api.fill
        fill("A", 10, 1)
        fill("A1", 11, 5)
        fill("A", 12, -1)  # No active caller until the next opening.
        fill("A", 15, 2)
        fill("A1", 16, 1)  # Only this addition belongs to the new call.
        fill("A1", 17, -6)
        fill("A2", 18, -1)
        fill("A3", 19, 3)  # Opposite direction, then a full exit.
        fill("A3", 20, -3)
        fill("outside", 21, 5)
        fill("B", 22, -1)
        fill("A", 23, 1, coin="BTC")  # Open with no entries yet.
        sync.sync(self.path, self.cfg, self.api)
        report = self.report()
        active = report["activeCallMargins"]
        self.assertEqual(report["calls"]["margin"], 450)
        self.assertEqual((active["margin"], active["fills"], active["estimatedCount"]), (200, 2, 2))
        sol = active["byCoin"]["SOL"]
        self.assertEqual(sol["leaders"], {"A": "long", "A2": "short"})
        self.assertEqual(sol["margin"], 200)
        self.assertEqual(active["byCoin"]["BTC"]["margin"], 0)
        filtered = self.report(source="A1", coin="BTC", until=BASE + 12)
        self.assertEqual(filtered["calls"]["fills"], 0)
        self.assertEqual(filtered["activeCallMargins"], active)
        _, added = sync.sync(self.path, self.cfg, self.api)
        self.assertFalse(any(added.values()))
        self.assertEqual(self.report()["activeCallMargins"], active)

        self.api.now = BASE + 24
        fill("A1", 24, 1, coin="BTC")  # Unknown leverage, so don't publish a partial sum.
        sync.sync(self.path, self.cfg, self.api)
        active = self.report()["activeCallMargins"]
        self.assertIsNone(active["margin"])
        self.assertIsNone(active["byCoin"]["BTC"]["margin"])
        self.assertEqual(active["byCoin"]["SOL"]["margin"], 200)

    def accounts_toml(self):
        accounts = ""
        for w in self.cfg.wallets + self.cfg.observers:
            section = "[hedge]" if w.hedge else "[[call_observers]]" if w in self.cfg.observers else "[[sources]]"
            accounts += f'{section}\nname = "{w.name}"\naddress = "{w.address}"\n'
        return accounts

    def test_config_validates_exclusive_follower_and_observer_assignments(self):
        path = self.path.with_suffix(".toml")
        accounts = self.accounts_toml()
        groups = """network = "mainnet"
[[call_groups]]
leader = "A"
followers = ["A1", "idle"]
observers = ["outside"]
[[call_groups]]
leader = "A2"
followers = ["A3"]
"""
        path.write_text(groups + accounts, encoding="utf-8")
        self.assertEqual(load_config(path).call_groups, self.cfg.call_groups)
        for bad in [
            'call_leader = "A"\n' + groups,
            groups.replace('"A2"', '"A"'),
            groups.replace('["A3"]', '"A3"'),
            groups + 'observers = ["outside"]\n',
            groups.replace('["outside"]', '["A1"]'),
            *(groups.replace('["A3"]', f'["{n}"]') for n in ("A1", "A", "A2", "B", "outside", "absent")),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                path.write_text(bad + accounts, encoding="utf-8")
                load_config(path)
        path.write_text(groups + accounts.replace('name = "A1"', 'name = "A1"\nexclude_from_calls = true'),
                        encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(path)

    def test_archive_requires_known_accounts_and_an_unambiguous_cutoff(self):
        path = self.path.with_suffix(".toml")
        groups = """network = "mainnet"
[[call_groups]]
leader = "A"
followers = ["A1", "A2", "A3"]
observers = ["outside"]
[[call_history]]
leader = "A2"
followers = ["A3"]
until = 2026-12-29T16:53:24.584Z
"""
        path.write_text(groups + self.accounts_toml(), encoding="utf-8")
        self.assertEqual(load_config(path).call_history, (ArchivedGroup("A2", ("A3",), 1798563204584),))
        for bad in (groups.replace("584Z", "584"), groups.replace('leader = "A2"', 'leader = "missing"'),
                    *(groups.replace('["A3"]', f'["{n}"]') for n in ("A2", "B", "outside", "absent"))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                path.write_text(bad + self.accounts_toml(), encoding="utf-8")
                load_config(path)

    def test_caller_handoff_assigns_each_entry_once_and_survives_replay(self):
        cutoff = BASE + 20
        cfg = replace(self.cfg, call_groups=(CallGroup("A", ("A1", "A2", "A3", "idle"), ("outside",)),),
                      call_history=(ArchivedGroup("A2", ("A3",), cutoff),))
        fill = self.api.fill
        fill("A", 10, 1)
        fill("A2", 12, 2)  # Still a caller, even though A is long too.
        fill("A1", 13, 1, fee=".03")
        fill("A3", 19, 1, fee=".02")
        fill("A3", 20, 2, fee=".04")  # Same position, new caller at the boundary.
        fill("A2", 21, 1, fee=".01")
        fill("outside", 22, 3)
        fill("B", 23, -8)
        sync.sync(self.path, self.cfg, self.api)
        before = self.report()
        report = self.report(cfg)
        calls = report["calls"]
        self.assertEqual(calls["leader"], "A")
        self.assertEqual([(r["time"] - BASE, r["leader"], r["source"]) for r in calls["rows"]],
                         [(21, "A", "A2"), (20, "A", "A3"), (19, "A2", "A3"), (13, "A", "A1")])
        self.assertEqual((calls["margin"], calls["positions"]), (250, 3))
        groups = {g["leader"]: g for g in calls["groups"]}
        signals = {s["leader"]: s for s in calls["bySignal"]}
        self.assertEqual((signals["A2"]["end"], signals["A2"]["margin"]), (cutoff, 50))
        self.assertEqual(signals["A"]["margin"], 200)
        self.assertEqual(report["activeCallMargins"]["margin"], 200)
        self.assertEqual({w["name"]: w["margin"] for w in signals["A"]["wallets"]},
                         {"A1": 50, "A2": 50, "A3": 100})
        self.assertNotIn("until", groups["A"])
        self.assertEqual(groups["A2"]["until"], cutoff)
        self.assertEqual((groups["A"]["margin"], groups["A2"]["margin"]), (200, 50))
        self.assertEqual(groups["A"]["comparison"]["margin"], 350)
        self.assertEqual(report["all"], before["all"])
        self.assertEqual(report["callPositions"]["fees"], D(".10"))
        self.assertEqual(sum(g["callPositions"]["fees"] for g in groups.values()), D(".10"))
        self.assertEqual(self.report(cfg, source="A3", until=cutoff)["calls"]["margin"], 50)
        # Include the archived caller's zero when no follower entered during this narrow range.
        early = self.report(cfg, since=BASE+13, until=BASE+19)["calls"]
        self.assertCountEqual([(s["leader"], s["margin"]) for s in early["bySignal"]], [("A", 50), ("A2", 0)])
        recent = self.report(cfg, since=cutoff)["calls"]
        self.assertEqual([g["leader"] for g in recent["groups"]], ["A"])
        self.assertEqual([(s["leader"], s["margin"]) for s in recent["bySignal"]], [("A", 150)])
        self.assertEqual(recent["margin"], 150)
        self.assertEqual({w["name"]: w["margin"] for w in recent["groups"][0]["wallets"]},
                         {"A1": 0, "A2": 50, "A3": 100, "idle": 0})
        self.assertEqual(self.report(cfg, coin="BTC")["calls"]["margin"], 0)
        database.initialize(self.path)
        _, added = sync.sync(self.path, cfg, self.api)
        self.assertFalse(any(added.values()))
        # A rebuilt book uses Decimal, a cached one contains the same wire values as strings.
        self.assertEqual(json.loads(database.encode(self.report(cfg))), json.loads(database.encode(report)))
        self.assertNotEqual(self.report(replace(cfg, call_history=()))["calls"]["margin"], calls["margin"])

    def test_simultaneous_leaders_share_one_hedge_without_repeating_fees_or_pnl(self):
        fill = self.api.fill
        fill("A", 10, 1, fee=".01")
        fill("A2", 10, 1, fee=".01")
        fill("A1", 11, 1, fee=".02")
        fill("A1", 12, 1, fee=".02")
        fill("A3", 13, 3, fee=".06")
        fill("outside", 14, 4, fee="9")
        fill("B", 15, -7, fee=".07")
        self.api.fund("A1", 100, 2, "-.01")
        for name, qty, fee in (("A", -1, ".01"), ("A2", -1, ".01"),
                               ("A1", -2, ".04"), ("A3", -3, ".06")):
            fill(name, 40_000, qty, 110, fee)
        fill("B", 40_001, 7, 110, ".07")
        sync.sync(self.path, self.cfg, self.api)
        report = self.report()
        calls = report["calls"]
        self.assertIsNone(calls["leader"])
        self.assertIsNone(calls["comparison"])
        self.assertIsNone(report["activeCallMargins"])
        self.assertEqual((calls["signals"], calls["positions"], calls["fills"], calls["margin"]),
                         (2, 2, 3, 250))
        self.assertCountEqual([(r["leader"], r["source"]) for r in calls["rows"]],
                              [("A", "A1"), ("A", "A1"), ("A2", "A3")])
        a, b = sorted(calls["groups"], key=lambda g: g["leader"])
        self.assertEqual({w["name"]: w["margin"] for w in a["wallets"]}, {"A1": 100, "idle": 0})
        self.assertEqual((a["margin"], b["margin"]), (100, 150))
        self.assertEqual(a["comparison"]["margin"], 300)
        self.assertEqual(a["comparison"]["accountCount"], 2)
        self.assertEqual([r["source"] for r in a["comparison"]["rows"]], ["outside"])
        self.assertIsNone(b["comparison"])
        for total, fees, net in ((a["callPositions"], ".12", "-.13"),
                                 (b["callPositions"], ".18", "-.18"),
                                 (report["callPositions"], ".30", "-.31"),
                                 (report["all"], ".38", "-.39")):
            self.assertEqual((total["fees"], total["net"]), (D(fees), D(net)))
        database.initialize(self.path)
        _, added = sync.sync(self.path, self.cfg, self.api)
        self.assertFalse(any(added.values()))
        self.assertEqual(self.report(), report)

    def test_both_directions_belong_only_to_the_assigned_leader_and_window(self):
        fill = self.api.fill
        fill("A", 10, 1)
        fill("A2", 10, -1)
        fill("A1", 11, -1)  # Belongs to A even though it follows A2's direction.
        fill("A3", 12, 1)
        fill("A1", 13, 3)   # Only the new long of 2 counts.
        fill("A3", 14, -4)  # Only the new short of 3 counts.
        fill("A", 20, -1)
        fill("A1", 20, 1)
        fill("A3", 21, -1)
        sync.sync(self.path, self.cfg, self.api)
        calls = self.report()["calls"]
        self.assertCountEqual([(r["leader"], r["qty"], r["opposite"]) for r in calls["rows"]],
                              [("A", -1, True), ("A", 2, False), ("A2", 1, True),
                               ("A2", -3, False), ("A2", -1, False)])
        self.assertEqual(calls["margin"], 400)
        self.assertEqual((calls["same"]["margin"], calls["opposite"]["margin"]), (300, 100))
        self.assertCountEqual([(s["leader"], s["side"], s["same"]["margin"], s["opposite"]["margin"])
                               for s in calls["bySignal"]], [("A", "long", 100, 50), ("A2", "short", 200, 50)])
        filtered = self.report(source="A1")["calls"]
        self.assertEqual((filtered["fills"], filtered["margin"]), (2, 150))
        self.assertEqual([s["leader"] for s in filtered["bySignal"]], ["A"])
        self.assertEqual([w["name"] for g in filtered["groups"] for w in g["wallets"]], ["A1"])
        self.assertTrue(all(g["comparison"] is None for g in filtered["groups"]))
        self.assertEqual(self.report(source="A")["calls"]["fills"], 0)

    def test_group_without_followers_keeps_only_its_external_comparison(self):
        cfg = replace(self.cfg, call_groups=(CallGroup("A", (), ("outside",)), self.cfg.call_groups[1]))
        self.api.fill("A", 10, 1)
        self.api.fill("outside", 11, 3)
        self.api.fill("A1", 12, 1, fee=".03")  # Unassigned, but still ours.
        sync.sync(self.path, cfg, self.api)
        report = self.report(cfg)
        calls = report["calls"]
        group = next(g for g in calls["groups"] if g["leader"] == "A")
        self.assertEqual((group["wallets"], group["fills"], group["margin"]), ([], 0, 0))
        self.assertEqual(group["comparison"]["margin"], 150)
        self.assertEqual(calls["rows"], [])
        self.assertEqual(report["all"]["fees"], D(".03"))

    def test_offline_reassignment_and_rename_rebuild_from_the_same_journal(self):
        self.api.fill("A", 10, 1)
        self.api.fill("A2", 11, -1)
        self.api.fill("A1", 12, 1)
        self.api.fill("A3", 13, -2)
        sync.sync(self.path, self.cfg, self.api)
        before = self.report()
        self.assertEqual(before["calls"]["margin"], 150)
        swapped = replace(self.cfg, call_groups=(
            CallGroup("A", ("A3", "idle"), ("outside",)), CallGroup("A2", ("A1",))))
        reassigned = self.report(swapped)
        self.assertEqual(reassigned["calls"]["margin"], 150)
        self.assertCountEqual([(r["leader"], r["source"], r["opposite"]) for r in reassigned["calls"]["rows"]],
                              [("A", "A3", True), ("A2", "A1", True)])
        self.assertEqual(reassigned["all"], before["all"])
        renamed = replace(self.cfg, wallets=tuple(
            replace(w, name="new") if w.name == "A1" else w for w in self.cfg.wallets),
            call_groups=(CallGroup("A", ("new", "idle"), ("outside",)), self.cfg.call_groups[1]))
        after = self.report(renamed)
        self.assertEqual({r["source"] for r in after["calls"]["rows"]}, {"new", "A3"})
        self.assertEqual(after["addresses"]["new"], before["addresses"]["A1"])
        self.assertEqual(after["callPositions"], before["callPositions"])
        self.assertEqual(after["all"], before["all"])
