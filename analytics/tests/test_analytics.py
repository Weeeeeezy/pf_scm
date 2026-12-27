"""Run from pf_scm with python -m unittest discover -s analytics/tests -v."""
from decimal import Decimal as D
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from analytics import calculator, collector, database, sync, live
from analytics.config import Config, Wallet, load_config

CFG = Config("mainnet", tuple(Wallet(name, "0x" + str(i+1)*40, i == 0)
                               for i, name in enumerate(("B", "A", "A1", "A2"))))
BASE = 1_000_000_000


class Exchange:
    """An offline source of public /info rows. Times are milliseconds."""
    def __init__(self):
        self.by_address = {w.address: w.name for w in CFG.wallets}
        self.data = {w.name: dict(userFillsByTime=[], userFunding=[], historicalOrders=[])
                     for w in CFG.wallets}
        self.now = BASE + 20_000_000
        self.price = D("60.41")

    def fill(self, name, t, qty, price="100", fee="0", coin="SOL", builder="0", oid=None):
        rows = self.data[name]["userFillsByTime"]
        start = sum(D(r["sz"]) * (1 if r["side"] == "B" else -1) for r in rows if r["coin"] == coin)
        qty = D(str(qty))
        tid = len(rows)+1
        rows.append(dict(time=BASE+t, coin=coin, side="B" if qty > 0 else "A", sz=str(abs(qty)),
                         px=str(price), fee=str(fee), builderFee=str(builder), feeToken="USDC",
                         startPosition=str(start), tid=tid, oid=oid or tid, closedPnl="0"))
        return rows[-1]

    def fund(self, name, t, size, amount):
        self.data[name]["userFunding"].append(dict(time=BASE+t, hash="0x0",
            delta=dict(type="funding", coin="SOL", szi=str(size), usdc=str(amount))))

    def __call__(self, kind, user, **params):
        data = self.data[self.by_address[user]]
        if kind == "clearinghouseState":
            size = {}
            for r in data["userFillsByTime"]:
                if r["time"] <= self.now:
                    size[r["coin"]] = size.get(r["coin"], 0) + D(r["sz"])*(1 if r["side"] == "B" else -1)
            rows = [dict(position=dict(coin=k, szi=str(v), positionValue=str(abs(v)*self.price)))
                    for k, v in size.items() if v and k.partition(":")[0 if ":" in k else 2] == params["dex"]]
            return dict(time=self.now, assetPositions=rows)
        if kind == "historicalOrders":
            return data[kind]
        return [r for r in data[kind] if params["startTime"] <= r["time"] <= params["endTime"]]


def observed():
    # 24 genuine SOL fills on 27 Dec, cut at 21:04:41 UTC. No keys or order identifiers.
    # Times relative to 18:00 UTC. The startPosition field is reconstructed.
    ex = Exchange()
    def ts(hms):
        h, m, s = hms.split(":")
        return int(((int(h)-18)*3600 + int(m)*60 + D(s))*1000)
    for line in """
    A 18:11:49.182 1.62 61.118 .094060 .049505
    B 18:11:54.177 -1.62 61.122 .044557 0
    A1 19:21:47.042 8.77 61.076 .508854 .267818
    A1 19:21:47.042 3.38 61.076 .196114 .103218
    A1 19:22:56.887 -12.15 61.110 .705361 .371243
    A1 19:29:13.186 .18 61.264 .010475 .005513
    A1 19:30:57.485 -.18 61.241 .010471 .005511
    A1 19:39:18.911 .19 61.111 .011029 .005805
    A1 19:39:31.605 -.19 61.110 .011029 .005805
    A2 19:59:43.980 .78 61.107 .045279 .023831
    A2 20:13:46.679 -.78 60.894 .045121 .023748
    A2 20:15:34.486 .25 60.839 .014448 .007604
    A2 20:15:34.486 .54 60.839 .031209 .016426
    B 20:15:36.826 -.79 60.838 .021627 0
    A2 20:28:30.869 .81 60.946 .046897 .024683
    B 20:28:33.794 -.81 60.945 .022214 0
    A2 20:29:14.161 1.62 61.018 .093906 .049424
    B 20:29:21.634 -1.62 60.993 .044463 0
    A2 20:35:07.356 -1.02 61.087 .059192 .031154
    A2 20:35:07.356 -2.20 61.087 .127671 .067195
    B 20:35:12.423 3.22 61.088 .088516 0
    A2 21:03:33.099 .82 60.435 .047078 .024778
    A2 21:04:05.778 -.20 60.422 .011479 .006042
    A2 21:04:05.778 -.62 60.422 .035587 .018730
    """.strip().splitlines():
        name, t, qty, price, fee, builder = line.split()
        ex.fill(name, ts(t), qty, price, fee, builder=builder)
    for t, amount in enumerate((".001237", ".000824", ".000829"), 1):
        ex.fund("A", t*3600000, "1.62", "-"+amount)
        ex.fund("B", t*3600000, "-1.62", amount)
    ex.fund("A2", 7200000, ".78", "-.000397")
    ex.now = BASE + ts("21:04:41")
    return ex


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"test.db"
        database.initialize(self.path)
        self.api = Exchange()

    def run_sync(self, **kw):
        _, self.added = sync.sync(self.path, CFG, self.api)
        with database.connect(self.path) as db:
            self.book = database.load_book(db, CFG)
        return calculator.report(self.book, **kw)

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
        self.assertEqual(live.compare(CFG, data, False)["rows"][0]["status"], "STALE")
        data["A"] = (stamp - 20000, data["A"][1])
        self.assertFalse(live.compare(CFG, data, True)["fresh"])
        del data["A"]
        row = live.compare(CFG, data, True)["rows"][0]
        self.assertIsNone(row["exposure"])
        self.assertEqual(row["status"], "STALE")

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
        result = calculator.report(sync.build(CFG, journal))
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
