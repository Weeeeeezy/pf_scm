from decimal import Decimal as D
import unittest
from unittest.mock import patch

from analytics import calculator, collector, database, matcher, sync
from analytics.config import Config, Wallet, load_config
from analytics.tests.fixtures import BASE, CFG, SyncTestCase, observed


class AnalyticsTests(SyncTestCase):
    def test_real_history_restart_shared_hedge_and_funding(self):
        self.api = observed()
        result = self.run_sync()
        self.assertFalse(result["alerts"])
        self.assertEqual(self.added, {"fills": 24, "funding": 7, "orders": 0})
        self.assertEqual(result["all"]["volume"], D("2708.04297"))
        self.assertEqual(result["all"]["builder"], D("1.108033"))
        self.assertEqual(result["all"]["fees"], D("2.326637"))
        self.assertEqual(result["all"]["net"], D("-2.133904"))
        self.assertEqual(result["mirrored"]["fees"], D(".688760"))
        self.assertEqual(result["mirrored"]["net"], D("-.727600"))
        self.assertEqual(result["closed"]["net"], D("-.595463"))
        self.assertEqual(result["opened"]["net"], D("-.132137"))
        self.assertEqual(result["other"]["net"], D("-1.406304"))
        self.assertEqual(result["other"]["cycles"], 5)
        self.assertEqual(sum(r["net"] for r in result["wallets"]), result["all"]["net"])
        for _ in range(2):
            database.initialize(self.path, backup=True)
            self.assertEqual(self.run_sync(), result)
            self.assertEqual(sum(self.added.values()), 0)
        self.assertEqual(len(list(self.path.parent.glob("backups/*.db"))), 1)

    def test_rename_reuses_history_and_relabels_offline(self):
        self.api = observed()
        old = self.run_sync()
        renamed = Config(CFG.network, (*CFG.wallets[:-1], Wallet("nika", CFG.wallets[-1].address)))
        self.assertEqual(renamed.scope, CFG.scope)
        with database.connect(self.path) as db:
            book = database.load_book(db, renamed)
        result = calculator.report(book, source="nika")
        self.assertEqual(result["addresses"]["nika"], CFG.wallets[-1].address)
        self.assertNotIn("A2", result["addresses"])
        self.assertIn("A1", result["addresses"])  # Filters still list the other sources.
        self.assertEqual(result["mirrored"]["cycles"], 1)
        self.assertEqual(len(calculator.ledger(book, wallet="nika")), 11)
        self.assertEqual(calculator.ledger(book, wallet="A2"), [])
        _, added = sync.sync(self.path, renamed, self.api)
        self.assertEqual(sum(added.values()), 0)
        with database.connect(self.path) as db:
            current = calculator.report(database.load_book(db, renamed))
        self.assertEqual(old["all"], current["all"])
        self.assertEqual(old["mirrored"], current["mirrored"])

    def test_original_address_spelling_only_for_display(self):
        path = self.path.with_suffix(".toml")
        mixed = "0x" + "aB" * 20
        path.write_text(f'network="mainnet"\n[hedge]\nname="B"\naddress="{CFG.wallets[0].address}"\n'
                        f'[[sources]]\nname="nika"\naddress="{mixed}"\n', encoding="utf-8")
        cfg = load_config(path)
        self.assertEqual(cfg.wallets[1].address, mixed.lower())
        self.assertEqual(cfg.accounts[1]["address"], mixed)

    def test_two_mirrors_same_source_and_contract_remain_distinct(self):
        self.api = observed()
        self.api.now += 600_000
        self.api.fill("A2", 11_567_894, ".82", "60.475", fee=".047109")
        self.api.fill("B", 11_570_467, "-.82", "60.476", fee=".022315")
        result = self.run_sync(source="A2", coin="SOL")
        matches = [c for c in result["cycles"] if c["status"] == "MATCHED"]
        self.assertEqual([c["size"] for c in matches], [D(".82"), D("3.22")])
        self.assertNotEqual(matches[0]["id"], matches[1]["id"])
        self.assertIsNone(matches[0]["end"])
        self.assertLess(matches[1]["end"], matches[0]["start"])
        self.assertEqual(result["closed"]["net"], D("-.595463"))
        self.assertEqual(result["opened"]["net"], D("-.068604"))
        self.assertEqual(self.run_sync(source="A2", coin="SOL"), result)
        self.assertEqual(sum(self.added.values()), 0)

    def test_restart_long_break_close_and_late_receipt(self):
        self.api.now = BASE+4000
        self.api.fill("A", 1, 1, fee=".2")
        self.assertEqual(self.run_sync()["other"]["cycles"], 1)
        self.api.fill("B", 3000, -1, fee=".1")
        self.api.now += 86_400_000
        self.api.fill("A", 70_000_000, -1, 110, fee=".2")
        self.api.fill("B", 70_017_527, 1, 111, fee=".1")
        r = self.run_sync()
        self.assertEqual(self.added["fills"], 3)
        self.assertEqual(r["closed"]["net"], D("-1.6"))
        self.assertEqual(r["cycles"][0]["pairs"][-1]["lag"], 17527)
        self.assertEqual(self.run_sync()["closed"]["net"], D("-1.6"))

    def test_same_timestamp_partial_fills_and_orders(self):
        self.api.fill("A", 100, 1, oid=500)
        self.api.fill("A", 100, 2, oid=500)
        self.api.data["A"]["userFillsByTime"].reverse()
        self.api.fill("B", 150, -3)
        order = dict(oid=1, coin="SOL", side="B", origSz="3", limitPx="100", orderType="Limit")
        for status in ("open", "filled", "filled"):
            self.api.data["A"]["historicalOrders"].append(dict(order=order,status=status,statusTimestamp=BASE+100))
        self.assertFalse(self.run_sync()["alerts"])
        self.assertEqual(self.added["orders"], 2)
        self.assertEqual(len(self.book["cycles"][0]["matches"]), 2)
        self.assertEqual(self.run_sync()["mirrored"]["count"], 3)
        self.assertEqual(sum(self.added.values()), 0)

    def test_failed_write_rolls_back_everything(self):
        self.api.fill("A", 123, 1)
        old = self.run_sync()
        self.api.fill("B", 20_000_100, -1)
        self.api.now += 1000
        with patch.object(database, "cache", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
            self.run_sync()
        with database.connect(self.path) as db:
            self.assertEqual(set(database.watermarks(db, CFG).values()), {old["asof"]})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)
            self.assertEqual(calculator.report(database.load_book(db, CFG)), old)
        self.run_sync()
        self.assertEqual(self.added["fills"], 1)

    def test_ambiguity_does_not_duplicate_hedge(self):
        self.api.fill("A", 100, 1)
        self.api.fill("A2", 105, 1)
        self.api.fill("B", 125, -1)
        r = self.run_sync()
        self.assertEqual(r["mirrored"]["count"], 0)
        self.assertEqual(r["all"]["count"], 3)
        self.assertEqual(sorted(c["status"] for c in r["cycles"]), ["AMBIGUOUS","AMBIGUOUS","UNASSIGNED"])

    def test_partial_position_and_mark(self):
        self.api.fill("A", 100, 3, 60)
        self.api.fill("B", 105, -2, 60)
        result = self.run_sync()
        self.assertEqual(result["cycles"][0]["status"], "PARTIAL")
        self.assertEqual(result["all"]["net"], D(".41"))
        self.api.fill("A", 200, -3, 61)
        self.assertIsNone(self.run_sync()["cycles"][0]["end"])

    def test_flip_splits_without_inventing_fees(self):
        self.api.fill("A", 100, 1)
        self.api.fill("B", 105, -1)
        self.api.fill("A", 200, -3, fee=".3")
        self.api.fill("B", 210, 1)
        self.api.fill("B", 215, 2)
        result = self.run_sync()
        self.assertEqual(result["mirrored"]["cycles"], 2)
        self.assertEqual(result["closed"]["fees"], D(".1"))
        self.assertEqual(result["opened"]["fees"], D(".2"))
        self.assertEqual(len(self.book["fills"]), 5)

    def test_funding_shared_and_rebate(self):
        self.api.fill("A", 1, 2, fee="-.1")
        self.api.fill("B", 20, -2)
        self.api.fill("A1", 50000, 1)
        self.api.fill("B", 50001, -1)
        self.api.fund("B", 60000, -3, ".03")
        self.assertEqual(self.run_sync(source="A")["mirrored"]["net"], D(".12"))
        self.assertEqual(self.run_sync()["all"]["net"], D(".13"))

    def test_early_protective_exit_and_filters(self):
        self.api.fill("A", 100, 2)
        self.api.fill("B", 120, -2)
        self.api.fill("B", 980, 2)
        self.api.fill("A", 1000, -2)
        r = self.run_sync(source="A",coin="SOL",until=BASE+500)
        self.assertEqual(r["closed"]["count"], 4)
        self.assertEqual(r["cycles"][0]["pairs"][-1]["lag"], -20)
        self.assertEqual(len(calculator.ledger(self.book,until=BASE+500)),2)
        self.assertEqual(calculator.report(self.book,coin="ETH")["all"]["count"],0)

    def test_incomplete_history_not_profit(self):
        self.api.fill("A",100,-1)["startPosition"]="1"
        r=self.run_sync()
        self.assertTrue(r["alerts"])
        self.assertIsNone(r["all"]["net"])

    def test_pages_overlap_on_last_timestamp(self):
        rows=[dict(time=i//2+1,coin="A",side="B",tid=i,oid=20) for i in range(1290)]
        def api(kind, **kw):
            return [x for x in rows if x["time"]>=kw["startTime"]][:501]
        self.assertEqual(collector.history(api,"userFillsByTime","x",0,1000),rows)

    def test_missing_page_does_not_advance(self):
        self.api.fill("A", 1, 2)
        self.run_sync()
        def bad(kind,**params):
            if kind=="userFunding":
                raise TimeoutError
            return self.api(kind,**params)
        self.api.now+=500
        with self.assertRaises(TimeoutError):
            sync.sync(self.path,CFG,bad)
        with database.connect(self.path) as db:
            self.assertEqual(set(database.watermarks(db,CFG).values()),{BASE+20_000_000})

    def test_margin_turnover_partial_exit_reversal_and_missing(self):
        legs = [dict(start="0", qty="3", price="50", leverage=5),
                dict(start="3", qty="-1", price="60", leverage=3),
                dict(start="2", qty="-3", price="60", leverage=3)]
        result = calculator.margin(legs)
        self.assertEqual(result["entry"], D(50))
        self.assertEqual(result["turnover"], D(110))
        legs[1]["leverage"] = None
        self.assertIsNone(calculator.margin(legs)["entry"])
        self.assertEqual(calculator.margin(legs)["missing"], 1)

    def test_source_closed_with_unpaired_hedge_and_new_leverage(self):
        self.api.fill("A", 10, "12.31", "60.245")
        self.api.fill("B", 3000, "-12.31", "60.244")
        self.api.fill("A", 2100000, "-12.31", "60.15")
        self.api.fill("A", 2164157, "8.16", "60.178")
        self.api.fill("B", 2166652, "-8.16", "60.177")
        self.run_sync()
        with database.connect(self.path) as db:
            journal = database.journal(db, CFG)
        journal["A"]["leverage"] = {"SOL":[(BASE+4000, 3), (BASE+2164963, 1)]}
        result = calculator.report(matcher.build(CFG, journal))
        new, old = result["cycles"]
        self.assertEqual(old["sourceEnd"], BASE+2100000)
        self.assertIsNone(old["end"])
        self.assertEqual(old["positions"], {"SOL":D("-12.31")})
        self.assertEqual(new["status"], "MATCHED")
        self.assertEqual(new["pumpMargin"]["entry"], D("491.05248"))
        self.assertEqual(new["legs"][0]["leverage"], 1)
        self.assertEqual(old["legs"][0]["leverage"], 3)


if __name__ == "__main__":
    unittest.main()
