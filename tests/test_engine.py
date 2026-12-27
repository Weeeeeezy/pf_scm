import logging
import unittest
from decimal import Decimal as D
from queue import Queue
from unittest.mock import Mock, call, patch

from hedge.config import Config
from hedge.engine import Engine
from hedge.hyper import now_ms
from hedge.logic import Book, Leverage, Position, Snapshot, Unsafe

CROSS = Leverage("cross", 3)
ISOLATED = Leverage("isolated", 5)


def state(**positions):
    return Snapshot(now_ms(), {coin: Position(D(size), abs(D(size)) * 100, CROSS)
                               for coin, size in positions.items() if size})


class FakeGateway:
    markets = {"SOL": 2, "ETH": 4, "xyz:XYZ100": 3}
    dexes = ["", "xyz"]

    def __init__(self, start=0, old=0):
        self.config = Config("pump", "hedge", "testnet", (), margin_mode="mirror")
        self.initial = (state(SOL=start), state(SOL=old))
        self.events = Queue()
        self.sent = []
        self.responses = []
        self.lookup = {"status": "unknownOid"}
        self.book = None

    def pairs(self, dexes):
        return {"": self.initial, "xyz": (state(), state())}

    def read_leverage(self, user, coin):
        return CROSS

    def validate_leverage(self, coin, target):
        if target.value > 10:
            raise Unsafe("Слишком высокое плечо")

    def set_leverage(self, coin, target):
        raise AssertionError("Unexpected settings change")

    def quote(self, coin):
        return self.book or Book(now_ms(), D("99.99"), D("100.01"))

    def recheck(self, coin):
        return self.current

    def send(self, order, cloid, expires):
        self.sent.append(order)
        if self.responses:
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            if isinstance(result, dict):
                return result
        else:
            result = abs(order.change)
        status = {"filled": {"totalSz": str(result)}}
        return {"status": "ok", "response": {"type": "order", "data": {"statuses": [status]}}}

    def status(self, cloid):
        return self.lookup


class SessionTests(unittest.TestCase):
    def init(self, source=0, hedge=0, live=True):
        self.api = FakeGateway(source, hedge)
        self.bot = Engine(self.api, live=live)
        self.bot.start()

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.init()

    def tick(self, source, hedge):
        self.api.current = state(SOL=source), state(SOL=hedge)
        self.bot.update("", *self.api.current)

    def changes(self):
        return [o.change for o in self.api.sent]

    def test_unresolved_order_blocks_other_increases_and_leverage_changes(self):
        self.api.responses = [TimeoutError()]
        self.tick(2, 0)
        self.bot.pending["SOL"].expires = now_ms() - 2000
        self.tick(2, -2)
        self.api.set_leverage = Mock()
        self.api.current = state(SOL=2, ETH=2), state(SOL=-2)
        self.bot.update("", *self.api.current)
        self.assertEqual(self.changes(), [-2])
        self.api.set_leverage.assert_not_called()
        self.assertIn("До ручной сверки", self.bot.last_report["ETH"])

    def test_full_sol_hedge_above_former_limit(self):
        self.api.book = Book(now_ms(), D("60.49"), D("60.50"))
        self.api.current = Snapshot(now_ms(), {
            "SOL": Position(D("2.02"), D("122.21"), CROSS)
        }), state()
        self.bot.update("", *self.api.current)
        self.assertEqual(self.changes(), [D("-2.02")])
        self.tick("2.02", "-2.02")
        self.assertFalse(self.bot.pending)

    def test_old_source_adds_managed_and_old_exits_ignored(self):
        self.init(source=2)
        for source, hedge in [(2, 0), (4, 0), (4, -2), (1, -2), (1, 0), (0, 0)]:
            self.tick(source, hedge)
        self.assertEqual(self.changes(), [-2, 2])
        self.tick(2, 0)
        self.assertEqual(self.changes(), [-2, 2, -2])

    def test_old_source_reversal_manages_only_new_side(self):
        self.init(source=2)
        self.tick(-3, 0)
        self.assertEqual(self.changes(), [3])

    def test_existing_sol_short_add_and_restore(self):
        self.init(hedge="-1.62")
        for a, b in [(0, "-1.62"), ("12.15", "-1.62"), ("12.15", "-13.77"),
                     (0, "-13.77"), (0, "-1.62"), (0, "-1.62")]:
            self.tick(a, b)
        self.assertEqual(self.changes(), [D("-12.15"), D("12.15")])
        self.assertEqual([o.reduce_only for o in self.api.sent], [False, True])
        self.assertEqual(self.bot.tracks["SOL"].expected, D("-1.62"))
        self.assertEqual(self.bot.tracks["SOL"].overlay, 0)

    def test_partial_ioc_add_trim_restore(self):
        self.init(hedge=2)
        self.api.responses = ["0.5"]
        for a, b in [(-1, 2), (-1, "2.5"), (-1, 3), (-5, 3), (-5, 7),
                     (-3, 7), (-3, 5), (0, 5), (0, 2)]:
            self.tick(a, b)
        self.assertEqual(self.changes(), [1, D("0.5"), 4, -2, -3])
        self.assertFalse(self.bot.pending)

    def test_offset_crosses_zero_and_restores_from_flat(self):
        self.init(hedge=-2)
        for a, b in [(-1, -2), (-1, -1), (-4, -1), (-4, 0), (-4, 2),
                     (0, 2), (0, 0), (0, -2)]:
            self.tick(a, b)
        self.assertEqual(self.changes(), [1, 1, 2, -2, -2])
        self.assertEqual([o.reduce_only for o in self.api.sent], [True, True, False, True, False])
        self.assertFalse(self.bot.pending)
        self.assertFalse(self.bot.tracks["SOL"].paused)

    def test_simulation_uses_total_and_leaves_real_base_alone(self):
        self.init(hedge="-1.62", live=False)
        for a, target in [("12.15", "-13.77"), ("-1.62", "0"), (0, "-1.62")]:
            self.tick(a, "-1.62")
            self.assertEqual(self.bot.tracks["SOL"].expected, D(target))
        self.assertFalse(self.api.sent)

    def test_b_before_new_entry_is_not_a_target(self):
        self.init(hedge=2)
        self.tick(0, 1)
        self.assertFalse(self.api.sent)
        self.tick(3, 1)
        self.tick(3, 0)
        self.tick(3, -2)
        self.tick(0, -2)
        self.tick(0, 0)
        self.tick(0, 1)
        self.tick(0, 4)
        self.tick(-2, 4)
        self.tick(-2, 6)
        self.assertEqual(self.changes(), [-1, -2, 2, 1, 2])
        self.assertEqual(self.bot.tracks["SOL"].overlay, 2)

    def test_old_long_closed_by_fill_then_new_entry_replayed(self):
        self.init(source=10, hedge=-4)
        t = self.bot.since[""]
        close = dict(coin="SOL", time=t+1, side="A", startPosition="10", sz="10", tid=123, px="60")
        self.bot.notification(("pump", [close, close], False))
        with patch("hedge.engine.now_ms", return_value=t+10):
            def step(a, b):
                self.api.current = tuple(Snapshot(t+5, state(SOL=n).positions) for n in (a, b))
                self.bot.update("", *self.api.current)
            step(0, -4)
            self.assertFalse(self.api.sent)
            entry = dict(close, time=t+2, side="B", startPosition="0", sz="2", tid=124)
            self.bot.notification(("pump", [entry, entry], False))
            step(2, -4)
            self.bot.notification(("pump", [close, entry], True))
            step(2, -6)
            step(0, -6)
            step(0, -4)
        self.assertEqual(self.changes(), [-2, 2])
        self.assertEqual(self.bot.tracks["SOL"].overlay, 0)

    def test_old_short_flip_only_copies_remainder(self):
        self.init(source=-10, hedge=5)
        self.tick(3, 5)
        self.tick(3, 2)
        self.tick(0, 2)
        self.tick(0, 5)
        self.assertEqual(self.changes(), [-3, 3])

    def test_ignore_old_source_then_hedge_only_new_one(self):
        self.init(3, -3)
        self.tick(2, -3)
        self.tick(0, -3)
        self.assertFalse(self.api.sent)
        self.tick(1, -3)
        self.tick(1, -4)
        self.tick(0, -4)
        self.tick(0, -3)
        self.assertEqual(self.changes(), [-1, 1])

    def test_add_reduce_flip_close(self):
        for source, hedge in [(1, 0), (1, -1), (2, -1), (2, -2), ("1.5", -2),
                              (-1, "-1.5"), (-1, 0), (-1, 1), (0, 1), (0, 0)]:
            self.tick(source, hedge)
        self.assertEqual(self.changes(), [-1, -1, D("0.5"), D("1.5"), 1, -1])
        self.assertEqual([o.reduce_only for o in self.api.sent], [False, False, True, True, False, True])
        self.assertFalse(self.bot.pending)

    def test_partial_ioc_waits_for_actual_balance(self):
        self.api.responses = ["0.25"]
        self.tick(3, 0)
        self.tick(3, 0)
        self.assertEqual(self.changes(), [-3])
        self.tick(3, "-0.25")
        self.assertEqual(self.changes(), [-3, D("-2.75")])
        self.tick(3, -3)
        self.assertEqual(self.bot.tracks["SOL"].expected, -3)

    def test_tiny_partial_residual_not_rounded_up(self):
        self.api.responses = ["0.99"]
        self.tick(1, 0)
        self.tick(1, "-0.99")
        self.assertEqual(self.changes(), [-1])
        self.assertIn("минимума", self.bot.last_report["SOL"])
        self.tick(0, "-0.99")
        self.assertTrue(self.api.sent[-1].reduce_only)

    def test_external_change_after_fill_freezes(self):
        self.tick(1, 0)
        self.tick(1, -1)
        self.tick(1, 0)
        self.tick(2, 0)
        self.assertTrue(self.bot.tracks["SOL"].paused)
        self.assertEqual(self.changes(), [-1])

    def test_api_timeout_recovered_by_matching_cloid(self):
        self.api.responses = [TimeoutError()]
        self.tick(2, 0)
        self.tick(2, 0)
        pending = self.bot.pending["SOL"]
        pending.expires = now_ms() - 2000
        self.api.lookup = {"status": "order", "order": {"status": "filled", "order": {
            "cloid": pending.cloid, "coin": "SOL", "side": "A", "origSz": "2"}}}
        self.tick(2, -2)
        self.assertFalse(self.bot.pending)
        self.assertEqual(self.changes(), [-2])

    def test_unknown_order_pauses_instead_of_retrying(self):
        self.api.responses = [TimeoutError()]
        self.tick(-1, 0)
        self.bot.pending["SOL"].expires = now_ms() - 2000
        self.tick(-1, 0)
        self.tick(-1, 0)
        self.assertTrue(self.bot.tracks["SOL"].paused)
        self.assertEqual(self.changes(), [1])

    def test_rejection_not_treated_as_filled(self):
        self.api.responses = [{"status": "ok", "response": {"data": {"statuses": [{"error": "margin"}]}}}]
        self.tick(3, 0)
        self.tick(3, 0)
        self.assertFalse(self.bot.pending)
        self.assertEqual(self.changes(), [-3])
        self.assertEqual(self.bot.tracks["SOL"].expected, 0)
        self.tick(2, 0)
        self.assertEqual(self.changes(), [-3, -2])

    def test_rejected_add_does_not_delay_exit(self):
        self.tick(1, 0)
        self.tick(1, -1)
        self.api.responses = [{"status": "err", "response": "Insufficient margin"}]
        self.tick(2, -1)
        self.tick(0, -1)
        self.assertEqual(self.changes(), [-1, -1, 1])
        self.assertTrue(self.api.sent[-1].reduce_only)

    def test_large_first_position_does_not_limit_second_market(self):
        self.tick(25, 0)
        self.tick(25, -25)
        self.api.current = state(SOL=25, ETH=30), state(SOL=-25)
        self.bot.update("", *self.api.current)
        self.assertEqual(self.changes(), [-25, -30])

    def test_feed_duplicate_snapshot_and_fresh_open(self):
        self.init(2)
        t = self.bot.since[""]
        event = dict(coin="SOL", startPosition="0", time=t-10, side="B", sz="3", px="60", tid=42)
        self.bot.notification(("pump", [event], True))
        self.tick(2, 0)
        self.assertFalse(self.api.sent)
        event["time"] = t + 1
        self.bot.notification(("pump", [event, event], False))
        self.api.current = Snapshot(max(now_ms(), t+1), state(SOL=3).positions), state()
        self.bot.update("", *self.api.current)
        self.assertEqual(self.changes(), [-3])

    def test_source_closed_while_reading_book(self):
        with patch.object(self.api, "recheck", return_value=(state(), state())):
            self.tick(3, 0)
        self.assertFalse(self.api.sent)
        self.tick(0, 0)
        self.assertFalse(self.api.sent)

    def test_hedge_opened_manually_during_recheck(self):
        with patch.object(self.api, "recheck", side_effect=lambda _: (state(SOL=1), state(SOL=-1))):
            self.tick(1, 0)
        self.tick(1, -1)
        self.assertFalse(self.api.sent)
        self.assertTrue(self.bot.tracks["SOL"].paused)

    def test_update_overtaken_by_fill_is_not_traded(self):
        event = dict(coin="SOL", startPosition="1", time=now_ms()+500)
        self.api.events.put(("pump", [event], False))
        self.tick(1, 0)
        self.assertFalse(self.api.sent)

    def test_no_stale_data_or_empty_responses(self):
        old = Snapshot(now_ms() - 10000, {})
        with self.assertRaises(Unsafe):
            self.bot.update("", state(SOL=1), old)
        self.api.book = Book(now_ms() - 10000, D("99.99"), D("100.01"))
        self.tick(2, 0)
        self.assertFalse(self.api.sent)

    def test_full_positions_across_dexes_and_reductions(self):
        self.tick(2, 0)
        self.tick(2, -2)
        self.api.current = state(**{"xyz:XYZ100": 20}), state()
        self.bot.update("xyz", *self.api.current)
        self.assertEqual(self.changes(), [-2, -20])
        self.api.current = state(**{"xyz:XYZ100": 20}), state(**{"xyz:XYZ100": -20})
        self.bot.update("xyz", *self.api.current)
        self.tick(0, -2)
        self.tick(0, 0)
        self.assertEqual(self.changes(), [-2, -20, 2])
        self.assertTrue(self.api.sent[-1].reduce_only)

    def test_paper_full_hedge_and_add(self):
        self.init(live=False)
        self.tick("2.02", 0)
        self.assertEqual(self.bot.tracks["SOL"].expected, D("-2.02"))
        self.tick("200.02", 0)
        self.assertEqual(self.bot.tracks["SOL"].expected, D("-200.02"))
        self.assertFalse(self.api.sent)

    def test_paper_mode_never_sends(self):
        self.init(live=False)
        for source in [1, 2, -1, -1, 0]:
            self.tick(source, 0)
        self.assertFalse(self.api.sent)
        self.assertEqual(self.bot.tracks["SOL"].expected, 0)

    def test_wide_spread_entry_and_reduction(self):
        self.api.book = Book(now_ms(), D("85"), D("115"))
        self.tick(1, 0)
        self.tick(1, -1)
        self.tick(0, -1)
        self.tick(0, 0)
        self.assertEqual(self.changes(), [-1, 1])
        self.assertEqual([o.price for o in self.api.sent], [D("84.957"), D("115.06")])
        self.assertTrue(self.api.sent[-1].reduce_only)

    def test_watch_can_close_after_mark_moves(self):
        self.init(live=False)
        self.tick(2, 0)
        self.tick(2, 0)
        self.assertEqual(self.bot.tracks["SOL"].expected, -2)
        self.api.book = Book(now_ms(), D("101.99"), D("102.01"))
        self.tick(0, 0)
        self.assertEqual(self.bot.tracks["SOL"].expected, 0)
        self.assertFalse(self.api.sent)


class MarginTests(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.api = FakeGateway()
        self.api.read_leverage = Mock(return_value=CROSS)
        self.api.set_leverage = Mock()

    def start(self, live=True):
        self.bot = Engine(self.api, live=live)
        self.bot.start()

    def tick(self, source, hedge, a=ISOLATED, b=CROSS):
        def snapshot(size, setting):
            pos = Position(D(size), abs(D(size)) * 100, setting)
            return Snapshot(now_ms(), {"SOL": pos} if size else {})

        self.api.current = snapshot(source, a), snapshot(hedge, b)
        self.bot.update("", *self.api.current)

    def test_wait_for_confirmation_before_opening_even_after_ack(self):
        self.start()
        self.tick(2, 0)
        self.api.read_leverage.assert_called_once_with("hedge", "SOL")
        self.tick(2, 0)
        self.api.set_leverage.assert_called_once_with("SOL", ISOLATED)
        self.assertFalse(self.api.sent)
        self.api.read_leverage.return_value = ISOLATED
        self.tick(2, 0)
        self.tick(2, -2, b=ISOLATED)
        self.assertEqual([o.change for o in self.api.sent], [-2])
        self.api.set_leverage.assert_called_once()

    def test_mode_then_leverage_change_without_trade_and_no_extra_order(self):
        self.start()
        self.tick(-2, 0, a=CROSS)
        isolated3 = Leverage("isolated", 3)
        self.tick(-2, 2, a=isolated3)
        self.tick(-2, 2, a=isolated3, b=isolated3)
        self.tick(-2, 2, a=ISOLATED, b=isolated3)
        self.tick(-2, 2, b=ISOLATED)
        self.tick(-2, 2, b=ISOLATED)
        self.assertEqual(self.api.set_leverage.call_args_list,
                         [call("SOL", isolated3), call("SOL", ISOLATED)])
        self.assertEqual([o.change for o in self.api.sent], [2])
        self.api.read_leverage.assert_called_once()

    def test_matching_position_requires_settings_to_match_before_add(self):
        self.start()
        self.tick(1, 0, a=CROSS)
        self.tick(3, -1)
        self.api.set_leverage.assert_called_once_with("SOL", ISOLATED)
        self.assertEqual(len(self.api.sent), 1)
        self.tick(3, -1, b=ISOLATED)
        self.assertEqual([o.change for o in self.api.sent], [-1, -2])

    def test_ignore_old_source_and_keep_existing_b_settings(self):
        self.api.initial = state(SOL=3), state()
        self.start()
        self.tick(2, 0)
        self.assertFalse(self.api.sent)
        self.api.initial = state(), state(SOL=-1)
        self.start()
        self.tick(2, -1)
        self.tick(2, -3)
        self.tick(0, -3)
        self.tick(0, -1)
        self.api.read_leverage.assert_not_called()
        self.api.set_leverage.assert_not_called()
        self.assertEqual([o.change for o in self.api.sent], [-2, 2])

    def test_reject_does_not_delay_reductions_or_close_with_unknown_settings(self):
        self.start()
        self.tick(2, 0, a=CROSS)
        self.api.set_leverage.side_effect = Unsafe("режим недоступен")
        self.tick(3, -2)
        self.assertIn("режим недоступен", self.bot.last_report["SOL"])
        self.tick(3, -2)
        self.tick(1, -2)
        self.tick(0, -1, a=None, b=None)
        self.assertEqual([o.change for o in self.api.sent], [-2, 1, 1])
        self.assertTrue(all(o.reduce_only for o in self.api.sent[1:]))
        self.api.set_leverage.assert_called_once()

    def test_timeout_reconciles_with_venue_before_any_retry(self):
        self.start()
        self.api.set_leverage.side_effect = TimeoutError()
        self.tick(1, 0)
        self.tick(1, 0)
        self.assertFalse(self.api.sent)
        self.api.read_leverage.return_value = ISOLATED
        self.tick(1, 0)
        self.api.set_leverage.assert_called_once()
        self.assertEqual([o.change for o in self.api.sent], [-1])

    def test_missing_excessive_or_unreadable_settings_block_increases(self):
        self.start()
        self.tick(1, 0, a=None)
        self.tick(1, 0, a=Leverage("isolated", 11))
        self.api.read_leverage.assert_not_called()
        self.api.read_leverage.side_effect = TimeoutError()
        self.tick(1, 0)
        self.assertIn("настройки B", self.bot.last_report["SOL"])
        self.api.set_leverage.assert_not_called()
        self.assertFalse(self.api.sent)

    def test_source_change_or_resting_order_during_preflight(self):
        self.start()
        with patch.object(self.api, "recheck", side_effect=lambda _: (state(SOL=2), state())):
            self.tick(2, 0)
        self.assertIn("Пересчитываю", self.bot.last_report["SOL"])
        with patch.object(self.api, "recheck", side_effect=Unsafe("открытый ордер")):
            self.tick(2, 0)
        self.assertIn("открытый ордер", self.bot.last_report["SOL"])
        self.api.set_leverage.assert_not_called()
        self.assertFalse(self.api.sent)

    def test_simulation_shows_both_accounts_and_model_without_writes(self):
        logging.disable(logging.NOTSET)
        self.api.read_leverage.side_effect = lambda user, coin: ISOLATED if user == "pump" else CROSS
        with self.assertLogs("hedge", level="INFO") as logs:
            self.start(live=False)
            self.tick(2, 0)
            self.tick(2, 0, a=Leverage("cross", 4))
            self.assertEqual(self.bot.margins.virtual["SOL"], Leverage("cross", 4))
            self.tick(0, 0)
        out = "\n".join(logs.output)
        self.assertIn("A 0 · 5× Isolated   |   B факт 0 · 3× Cross", out)
        self.assertIn("A 2 · 5× Isolated   |   B факт 0 · 3× Cross   |   B виртуально -2 · 5× Isolated", out)
        self.assertIn("A 2 · 4× Cross   |   B факт 0 · 3× Cross   |   B виртуально -2 · 4× Cross", out)
        self.assertNotIn("SOL", self.bot.margins.virtual)
        self.api.set_leverage.assert_not_called()
        self.assertFalse(self.api.sent)

    def test_simulation_refreshes_flat_settings_and_uses_positions_when_present(self):
        logging.disable(logging.NOTSET)
        with patch("hedge.leverage.time.monotonic", return_value=10) as clock:
            with self.assertLogs("hedge", level="INFO") as logs:
                self.start(live=False)
                self.tick(0, 0)
                self.assertEqual(self.api.read_leverage.call_count, 2)
                self.api.read_leverage.return_value = ISOLATED
                clock.return_value = 31
                self.tick(0, 0)
                self.assertEqual(self.api.read_leverage.call_count, 4)
                self.tick(2, -1)
        out = "\n".join(logs.output)
        self.assertIn("A 0 · 5× Isolated   |   B факт 0 · 5× Isolated", out)
        self.assertIn("A 2 · 5× Isolated   |   B факт -1 · 3× Cross", out)
        self.assertFalse(self.bot.tracks["SOL"].paused)
        self.assertEqual(self.bot.tracks["SOL"].overlay, -2)
        self.api.set_leverage.assert_not_called()
        self.assertFalse(self.api.sent)


class MirrorTests(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.api = FakeGateway()
        self.api.mirror_ids = set()
        self.rows = []
        self.remote = {}
        self.api.source_triggers = Mock(return_value=self.rows)
        self.api.place_trigger = Mock(side_effect=self.place)
        self.api.cancel_trigger = Mock(return_value=self.reply("success"))
        self.api.status = Mock(side_effect=self.status)
        self.api.pairs = lambda dexes: {"": self.api.current}
        self.bot = Engine(self.api, live=True)
        self.api.current = state(), state()
        self.api.dexes = [""]
        self.bot.start()

    def row(self, **changes):
        return dict(coin="SOL", oid=20, side="A", isTrigger=True, reduceOnly=True,
                    isPositionTpsl=True, sz="0.0", orderType="Stop Market", triggerPx="92.125") | changes

    def reply(self, status):
        return {"status": "ok", "response": {"data": {"statuses": [status]}}}

    def place(self, coin, spec, cloid):
        oid = 100 + len(self.remote)
        self.remote[cloid] = [oid, "open"]
        return self.reply({"resting": {"oid": oid}})

    def status(self, cloid):
        oid, status = self.remote[cloid]
        return {"status": "order", "order": {"order": {
            "coin": "SOL", "oid": oid, "cloid": cloid, "isTrigger": True, "reduceOnly": True},
            "status": status}}

    def step(self, a, b):
        self.api.current = state(SOL=a), state(SOL=b)
        self.bot.mirror.next_poll = 0
        self.bot.poll([""])

    def opened(self):
        self.step(2, 0)
        self.step(2, -2)

    def test_mirror_stop_and_take_profit_same_trigger_no_duplicates(self):
        self.rows.extend([self.row(), self.row(oid=21, orderType="Take Profit Market", triggerPx="120")])
        self.opened()
        self.step(2, -2)
        specs = [c.args[1] for c in self.api.place_trigger.call_args_list]
        self.assertEqual([(s.kind, s.price, s.size, s.buy) for s in specs],
                         [("tp", D("92.125"), 2, True), ("sl", 120, 2, True)])

    def test_short_partial_exits_only_and_no_entry_orders(self):
        self.rows.extend([self.row(side="B", isPositionTpsl=False, sz="0.75", orderType="Take Profit Limit"),
                          self.row(oid=21, side="B", isPositionTpsl=False, reduceOnly=False),
                          self.row(oid=22, isTrigger=False), self.row(oid=23)])
        self.step(-2, 0)
        self.step(-2, 2)
        self.api.place_trigger.assert_called_once()
        spec = self.api.place_trigger.call_args.args[1]
        self.assertEqual((spec.kind, spec.size, spec.buy), ("sl", D("0.75"), False))

    def test_price_edit_resize_cancel_and_close(self):
        self.opened()
        self.rows.append(self.row())
        self.step(2, -2)
        self.rows[0]["triggerPx"] = "90"
        self.step(2, -2)
        self.api.cancel_trigger.assert_called_once_with("SOL", 100)
        self.assertEqual(self.api.place_trigger.call_args.args[1].price, 90)
        self.step(1, -2)
        self.step(1, -1)
        self.assertEqual(self.api.place_trigger.call_args.args[1].size, 1)
        self.rows.clear()
        self.step(1, -1)
        self.assertFalse(self.api.mirror_ids)
        self.rows.append(self.row(oid=123))
        self.step(1, -1)
        self.step(0, -1)
        self.step(0, 0)
        self.assertFalse(self.bot.mirror.orders)
        self.assertTrue(self.api.sent[-1].reduce_only)

    def test_timeout_recovered_by_id_never_duplicated(self):
        self.rows.append(self.row())
        def lost(*args):
            self.place(*args)
            raise TimeoutError()
        self.api.place_trigger.side_effect = lost
        self.opened()
        self.step(2, -2)
        self.api.place_trigger.assert_called_once()
        self.assertIn(("SOL", 100), self.api.mirror_ids)
        self.api.source_triggers.side_effect = TimeoutError()
        self.step(2, -2)
        self.api.cancel_trigger.assert_not_called()

    def test_hedge_trigger_first_waits_for_source_then_allows_next_trade(self):
        self.rows.append(self.row())
        self.opened()
        next(iter(self.remote.values()))[1] = "triggered"
        self.step(2, 0)
        self.step(2, 0)
        self.assertEqual(len(self.api.sent), 1)
        self.rows.clear()
        self.step(0, 0)
        self.step(-3, 0)
        self.assertEqual([o.change for o in self.api.sent], [-2, 3])

    def test_unrelated_manual_change_still_pauses(self):
        self.rows.append(self.row())
        self.opened()
        self.step(2, -1)
        self.assertTrue(self.bot.tracks["SOL"].paused)
        self.assertEqual(len(self.api.sent), 1)

    def test_simulation_and_ignore_startup_positions(self):
        self.api.current = state(SOL=3), state()
        self.bot = Engine(self.api)
        self.bot.start()
        self.rows.append(self.row())
        self.step(3, 0)
        self.assertFalse(self.bot.mirror.orders)
        self.step(0, 0)
        self.step(2, 0)
        self.assertEqual(self.bot.mirror.orders["SOL", 20].spec.kind, "tp")
        self.rows.clear()
        self.step(2, 0)
        self.assertFalse(self.bot.mirror.orders)
        self.api.place_trigger.assert_not_called()
        self.api.cancel_trigger.assert_not_called()

    def test_rejected_tp_does_not_suppress_sl(self):
        self.rows.extend([self.row(), self.row(oid=21, orderType="Take Profit Market", triggerPx="120")])
        self.api.place_trigger.side_effect = [self.reply({"error": "rejected"}), self.reply({"resting": {"oid": 55}})]
        self.opened()
        self.assertEqual(set(self.bot.mirror.orders), {("SOL", 21)})
        self.assertEqual(self.bot.mirror.orders["SOL", 21].spec.kind, "sl")

    def test_partial_trigger_and_source_catch_up(self):
        self.rows.append(self.row(isPositionTpsl=False, sz="0.5"))
        self.opened()
        next(iter(self.remote.values()))[1] = "triggered"
        self.step(2, "-1.5")
        self.assertEqual(len(self.api.sent), 1)
        self.rows.clear()
        self.step("1.5", "-1.5")
        self.step(2, "-1.5")
        self.assertEqual([o.change for o in self.api.sent], [-2, D("-0.5")])

    def test_baseline_trigger_covers_new_size_only(self):
        self.api.current = state(), state(SOL="-1.62")
        self.bot = Engine(self.api, live=True)
        self.bot.start()
        self.rows.append(self.row())
        self.step("12.15", "-1.62")
        self.step("12.15", "-13.77")
        self.assertEqual(self.api.place_trigger.call_args.args[1].size, D("12.15"))
        next(iter(self.remote.values()))[1] = "triggered"
        self.step("12.15", "-1.62")
        self.rows.clear()
        self.step(0, "-1.62")
        self.assertEqual(len(self.api.sent), 1)
        self.assertEqual(self.bot.tracks["SOL"].overlay, 0)
        self.assertFalse(self.bot.tracks["SOL"].paused)

    def test_opposing_overlay_has_no_reduce_only_mirror(self):
        self.api.current = state(), state(SOL=4)
        self.bot = Engine(self.api, live=True)
        self.bot.start()
        self.rows.append(self.row())
        self.step(2, 4)
        self.step(2, 2)
        self.api.place_trigger.assert_not_called()
        self.step(0, 2)
        self.step(0, 4)
        self.assertEqual([o.change for o in self.api.sent], [-2, 2])
