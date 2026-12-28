"""Deterministic execution model. All accounts, books and fills are local."""
import logging
from concurrent.futures import Future
from decimal import Decimal as D
from queue import Queue
from random import Random
import unittest
from unittest.mock import patch

from hedge.config import Config
from hedge.engine import Engine
from hedge.logic import Book, Leverage, Position, Snapshot


class InlinePool:
    """Complete simulated history deterministically without a real worker."""

    def submit(self, fn, *args):
        future = Future()
        try:
            future.set_result(fn(*args))
        except Exception as exc:
            future.set_exception(exc)
        return future


class InventoryModel(unittest.TestCase):
    """Compare the real engine with a stack of individual old/new units per wallet."""
    markets = {"SOL": 2, "BTC": 5, "ETH": 4}
    dexes = [""]
    connected = True
    connected_at = 0
    epoch = 0
    streams = None
    history_pool = InlinePool()

    def history_page(self, user, start, end):
        return [r for r in self.receipts[user] if start <= r["time"] <= end]

    def now(self):
        return self.clock

    def snapshot(self, quantities):
        return Snapshot(self.clock, {
            c: Position(D(n), D(abs(n) * 100), self.setting)
            for c, n in quantities.items() if n
        })

    @staticmethod
    def size(lots):
        return sum(sign for sign, _ in lots)

    def target(self, coin):
        managed = sum(sign for wallet in self.wallets.values()
                      for sign, new in wallet[coin] if new)
        return self.original[coin] - managed

    def frames(self):
        sources = [self.snapshot({c: self.size(lots) for c, lots in wallet.items()})
                   for wallet in self.wallets.values()]
        return (*sources, self.snapshot(self.balance))

    def pairs(self, due):
        return {"": self.frames()}

    rest_pairs = pairs

    def trade_check(self, coin, read_setting):
        return self.frames(), self.setting if read_setting else None

    def validate_leverage(self, coin, setting):
        self.assertEqual(setting, self.setting)

    def quote(self, coin):
        return Book(self.clock, D("99.9"), D("100.1"))

    def ws_inputs(self, coin, epoch, flat, change):
        self.ws_reads += 1
        return self.quote(coin), self.setting if flat else None

    def send(self, order, cloid, expires):
        self.assertNotIn(cloid, self.ids)
        self.ids.add(cloid)
        coin = order.coin
        old, target = self.balance[coin], self.target(coin)
        # The requested trade must go toward the reference target, never across flat.
        self.assertEqual(order.change, -old if old * target < 0 else target - old)
        self.assertNotEqual(order.change, 0)
        self.assertEqual(order.reduce_only, old * order.change < 0)
        self.assertGreaterEqual(old * (old + order.change), 0)
        qty = abs(int(order.change))
        if len(self.ids) % 4 == 0 and qty > 1:
            qty //= 2
            self.partials += 1
        self.balance[coin] += qty if order.change > 0 else -qty
        self.events.put(("hedge", [{"coin": coin, "time": self.clock}], False))
        return {"status": "ok", "response": {"data": {"statuses": [
            {"filled": {"totalSz": str(qty)}}]}}}

    def simulate(self, seed, count, rounds):
        rng = Random(seed)
        self.config = Config("A0", "hedge", "testnet", tuple(self.markets),
                             tuple(f"A{i}" for i in range(1, count)))
        self.ids = set()
        self.events = Queue()
        self.setting = Leverage("cross", 3)
        self.partials = self.ws_reads = 0
        self.clock = 1700000000000
        self.receipts = {user: [] for user in self.config.sources}
        self.original = dict(SOL=-4, BTC=3, ETH=0)
        self.balance = self.original.copy()
        self.wallets = {user: {c: [(rng.choice([-1, 1]), False)] * rng.randrange(7)
                               for c in self.markets} for user in self.config.sources}
        bot = Engine(self, live=True)
        bot.start()
        tid = 0
        for step in range(rounds):
            self.clock += 20
            batch = []
            for _ in range(rng.randint(1, 5)):
                user = rng.choice(self.config.sources)
                coin = rng.choice(tuple(self.markets))
                lots = self.wallets[user][coin]
                before = self.size(lots)
                sign = rng.choice([-1, 1])
                size = rng.randint(1, 7)
                for _ in range(size):
                    if lots and lots[-1][0] != sign:
                        lots.pop()
                    else:
                        lots.append((sign, True))
                tid += 1
                event = (user, [dict(coin=coin, time=self.clock, tid=tid, px="100",
                                     startPosition=str(before), side="B" if sign > 0 else "A",
                                     sz=str(size))], False)
                batch.append(event)
                self.receipts[user].extend(event[1])
                if tid % 7 == 0:
                    batch.append(event)
            for event in batch:
                bot.notification(event)
            # Replay duplicate snapshots at every 11th step, and force resync periodically.
            if step % 11 == 0:
                for user, rows, _ in reversed(batch):
                    bot.notification((user, rows, True))
            if step % 19 == 0:
                bot.notification((None, [], True))
            bot.dispatch_fills()
            for _ in range(20):
                self.clock += 5
                bot.poll([""], urgent=True)
                if not bot.pending:
                    break
            self.assertFalse(bot.pending)
            self.assertFalse(bot.unresolved)
            for coin in self.markets:
                self.assertEqual(self.balance[coin], self.target(coin), (seed, step, coin))
                if coin in bot.tracks:
                    t = bot.tracks[coin]
                    self.assertFalse(t.paused)
                    self.assertEqual(t.outside, self.original[coin])
                    self.assertEqual(t.expected, self.balance[coin])
        self.assertGreater(self.partials, 0)
        self.assertGreater(self.ws_reads, 0)
        return tid, len(self.ids), self.partials, self.ws_reads

    def run_model(self, seed, count, rounds):
        with (patch("hedge.engine.now_ms", self.now), patch("hedge.hyper.now_ms", self.now),
              patch("hedge.sources.now_ms", self.now)):
            return self.simulate(seed, count, rounds)

    def test_randomized_inventory(self):
        previous = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, previous)
        for count in (2, 5, 9):
            with self.subTest(wallets=count):
                self.run_model(1707 + count, count, 250)
