"""Offline exchange responses and a fresh SQLite journal for each test."""
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

from analytics import calculator, database, sync
from analytics.config import Config, Wallet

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


class SyncTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        database.initialize(self.path)
        self.api = Exchange()

    def run_sync(self, **kw):
        _, self.added = sync.sync(self.path, CFG, self.api)
        with database.connect(self.path) as db:
            self.book = database.load_book(db, CFG)
        return calculator.report(self.book, **kw)
