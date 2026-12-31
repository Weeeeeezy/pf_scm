from dataclasses import replace
from decimal import Decimal as D
import json
from unittest.mock import patch

from analytics import calculator, database, sync
from analytics.config import ArchivedGroup, CallGroup, CallReward, load_config
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class CallRewardTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = replace(CFG, call_groups=(CallGroup("A", ("A1", "A2")),),
                           call_history=(ArchivedGroup("A2", (), BASE + 30),),
                           call_rewards=(
                               CallReward("A", "SOL", BASE + 10, (D("13.5"), D("130"))),
                               CallReward("A2", "SOL", BASE + 20, (D("9"),)),
                               CallReward("A", "PUMP", BASE + 30, (D("209"),)),
                           ))

    def report(self, cfg=None, **filters):
        with database.connect(self.path) as db:
            return calculator.report(database.load_book(db, cfg or self.cfg), **filters)

    def test_rewards_per_opening_filters_and_restart(self):
        # Split entry, later addition, two followers and an archived leader.
        self.api.fill("A", 10, 1, fee=".03", oid=1)
        self.api.fill("A", 10, 2, fee=".02", oid=1)
        self.api.fill("A", 11, 3)
        self.api.fill("A1", 12, 4)
        self.api.fill("A2", 20, -1)
        self.api.fill("A", 30, 2, coin="PUMP")
        self.api.fill("A1", 31, 1, coin="PUMP")
        self.api.fill("A2", 32, 1, coin="PUMP")
        sync.sync(self.path, self.cfg, self.api)
        result = self.report()
        rewards = result["rewards"]
        self.assertEqual(rewards["totalUsd"], D("361.5"))
        self.assertEqual(rewards["netWithRewardsUsd"], result["all"]["net"] + D("361.5"))
        self.assertEqual([(r["leader"], r["coin"], r["start"], r["totalUsd"]) for r in rewards["rows"]],
                         [("A", "PUMP", BASE + 30, 209), ("A2", "SOL", BASE + 20, 9),
                          ("A", "SOL", BASE + 10, D("143.5"))])
        self.assertEqual(rewards["rows"][-1]["amountsUsd"], [D("13.5"), D("130")])
        for filters, expected in (({"source": "A1"}, 0), ({"source": "A2"}, 9),
                                  ({"source": "A"}, D("352.5")), ({"coin": "SOL"}, D("152.5")),
                                  ({"since": BASE+20, "until": BASE+30}, 9),
                                  ({"coin": "PUMP", "until": BASE+30}, 0)):
            with self.subTest(filters=filters):
                part = self.report(**filters)
                self.assertEqual(part["rewards"]["totalUsd"], expected)
                self.assertEqual(part["rewards"]["netWithRewardsUsd"], part["all"]["net"] + expected)
                self.assertFalse(part["alerts"])

        # Config changes must invalidate the cache, but never touch trading totals.
        without = self.report(replace(self.cfg, call_rewards=()))
        self.assertEqual(without["rewards"], dict(rows=[], totalUsd=0, netWithRewardsUsd=result["all"]["net"]))
        for section in ("all", "mirrored", "other", "wallets", "callPositions", "calls"):
            self.assertEqual(json.loads(database.encode(without[section])), json.loads(database.encode(result[section])))
        database.initialize(self.path)
        _, added = sync.sync(self.path, self.cfg, self.api)
        self.assertFalse(any(added.values()))
        with patch.object(database, "build", side_effect=AssertionError("cache miss")):
            self.assertEqual(self.report(), result)

    def test_ambiguous_millisecond_missing_position_and_filter_scope(self):
        for qty in (1, -1, -2):
            self.api.fill("A", 10, qty)
        # Wrong ticker and a one millisecond difference must not match.
        self.api.fill("A2", 20, 1, coin="PUMP")
        self.api.fill("A", 31, 2, coin="PUMP")
        sync.sync(self.path, self.cfg, self.api)
        result = self.report()
        self.assertEqual(result["rewards"]["totalUsd"], 0)
        self.assertEqual(result["rewards"]["rows"], [])
        self.assertEqual(sum("награда не учтена" in alert for alert in result["alerts"]), 3)
        self.assertTrue(any("несколько" in alert for alert in result["alerts"]))
        self.assertFalse(self.report(source="A1")["alerts"])

    def test_missing_opening_and_unknown_pnl(self):
        self.api.fill("A", 10, 1)["startPosition"] = "2"
        self.api.fill("A2", 20, -1)
        sync.sync(self.path, self.cfg, self.api)
        result = self.report(coin="SOL")
        self.assertIn("A · SOL", " ".join(result["alerts"]))
        self.assertEqual(result["rewards"]["totalUsd"], 9)
        self.assertIsNone(result["all"]["net"])
        self.assertIsNone(result["rewards"]["netWithRewardsUsd"])

    def test_config_legacy_leader_and_invalid_entries(self):
        path = self.path.with_suffix(".toml")
        header = 'network = "mainnet"\ncall_leader = "A"\n' + ''.join(
            f'{"[hedge]" if w.hedge else "[[sources]]"}\nname = "{w.name}"\naddress = "{w.address}"\n'
            for w in CFG.wallets)
        row = """[[call_rewards]]
leader = "A"
coin = "SOL"
start = 2026-12-27T18:11:49.182Z
amounts_usd = [13.5, 130]
"""
        path.write_text(header + row, encoding="utf-8")
        self.assertEqual(load_config(path).call_rewards,
                         (CallReward("A", "SOL", 1798395109182, (D("13.5"), D("130"))),))
        for entry in (row + row, row.replace('"A"', '"A1"'), row.replace('"SOL"', '""'),
                      row.replace(".182Z", ".182"), row.replace(".182Z", ".1821Z"),
                      row.replace("coin =", "ticker ="),
                      *(row.replace("[13.5, 130]", value)
                        for value in ("[]", "[0]", "[-1]", "[false]", "[nan]", "[inf]", '["1"]', "13"))):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                path.write_text(header + entry, encoding="utf-8")
                load_config(path)
        with self.assertRaises(ValueError):
            replace(self.cfg, call_rewards=(CallReward("A2", "SOL", BASE + 30, (D(9),)),))
