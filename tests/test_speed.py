import unittest
from decimal import Decimal as D
from unittest.mock import Mock, patch

from hedge.engine import Engine
from hedge.hyper import AccountStreams, Gateway, now_ms
from hedge.logic import Book, Snapshot, Unsafe
from test_engine import FakeGateway
from test_multi import SECOND, config, sol


NO_MATCH = {"status": "ok", "response": {"data": {"statuses": [
    {"error": "Order could not immediately match against any resting orders. asset=5"}]}}}


class SpeedTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeGateway()
        self.api.config = config()
        self.api.dexes = [""]
        self.api.current = sol(0), sol(0), sol(0)
        self.api.pairs = Mock(side_effect=lambda due: {"": self.api.current})
        self.api.rest_pairs = Mock(side_effect=lambda due: {"": self.api.current})
        self.engine = Engine(self.api, live=True)
        self.engine.start()

    def event(self):
        self.engine.since[""] = now_ms() - 100
        self.engine.ledger.started["", SECOND] = self.engine.since[""]
        self.engine.notification((SECOND, [{"coin": "SOL", "time": now_ms()}], False))

    def test_second_wallet_fill_bypasses_ws_and_joins_burst(self):
        self.event()
        self.event()
        self.api.current = sol(0), sol(2), sol(0)
        due = self.engine.fast_due(float("inf"), {})
        self.assertEqual(due, [""])
        self.assertFalse(self.engine.fast)
        self.engine.poll(due, urgent=True)
        self.api.rest_pairs.assert_called_once_with([""])
        self.api.pairs.assert_called_once()
        self.assertEqual(self.api.sent[0].change, -2)

    def test_quote_after_recheck_and_new_fill_prevents_submission(self):
        events = []
        self.api.current = sol(2), sol(0), sol(0)
        self.api.recheck = lambda coin: events.append("positions") or self.api.current

        def quote(coin):
            events.append("book")
            self.api.events.put((SECOND, [{"coin": coin, "time": now_ms()+50}], False))
            return Book(now_ms(), D("99"), D("100"))

        self.api.quote = quote
        self.engine.poll([""])
        self.assertEqual(events, ["positions", "book"])
        self.assertFalse(self.api.sent)
        self.assertIn("", self.engine.fast)

    def test_retry_schedule_and_changed_target_on_exit(self):
        self.api.current = sol(1), sol(0), sol(0)
        self.engine.poll([""])
        self.api.current = sol(1), sol(0), sol(-1)
        self.engine.poll([""])
        self.api.current = sol(0), sol(0), sol(-1)
        self.engine.fast.clear()
        self.api.responses = [NO_MATCH, NO_MATCH]
        with patch("hedge.engine.time.monotonic", return_value=10) as clock:
            self.engine.poll([""])
            self.assertTrue(self.api.sent[-1].reduce_only)
            self.assertAlmostEqual(self.engine.fast[""], 10.15)
            self.assertFalse(self.engine.fast_due(10.1, {}))
            clock.return_value = 10.16
            self.engine.poll(self.engine.fast_due(10.16, {}), urgent=True)
            self.assertAlmostEqual(self.engine.fast[""], 10.51)
            clock.return_value = 10.52
            self.api.current = sol("0.5"), sol(0), sol(-1)
            self.engine.poll(self.engine.fast_due(10.52, {}), urgent=True)
            self.assertEqual([o.change for o in self.api.sent], [-1, 1, 1, D("0.5")])
            self.assertAlmostEqual(self.engine.fast[""], 10.64)

    def test_unknown_and_margin_errors_never_use_fast_retry(self):
        self.api.current = sol(1), sol(0), sol(0)
        self.api.responses = [{"status": "err", "response": "Insufficient margin"}, TimeoutError()]
        self.engine.poll([""])
        self.assertFalse(self.engine.fast)
        self.api.current = sol(2), sol(0), sol(0)
        self.engine.poll([""])
        self.assertFalse(self.engine.fast)
        self.engine.poll([""])
        self.assertIn("SOL", self.engine.pending)
        self.assertEqual(len(self.api.sent), 2)

    def test_one_warning_and_recovery_for_stale_sequence(self):
        self.api.current = sol(1), Snapshot(now_ms() - 6000, {}), sol(0)
        with self.assertLogs("hedge.engine", level="INFO") as logs:
            for _ in range(4):
                self.engine.poll([""])
            self.assertFalse(self.api.sent)
            self.api.current = sol(1), sol(0), sol(0)
            self.engine.poll([""])
        self.assertEqual(sum("Жду свежие" in x for x in logs.output), 1)
        self.assertEqual(sum("ожидание" in x for x in logs.output), 1)

    def test_buffer_can_be_disabled_and_old_book_never_used(self):
        self.engine.cfg = config(IOC_BUFFER_BPS="0")
        self.api.current = sol(1), sol(0), sol(0)
        self.api.book = Book(now_ms()-2000, D("90"), D("91"))
        self.engine.poll([""])
        self.assertFalse(self.api.sent)
        self.api.book = Book(now_ms(), D("90"), D("91"))
        self.engine.poll([""])
        self.assertEqual(self.api.sent[0].price, 90)
        for value in ("-1", "21", "nan", "5.1"):
            with self.assertRaises(Unsafe):
                config(IOC_BUFFER_BPS=value)

    def test_rolling_budget_disables_extra_requests_then_recovers(self):
        api = Gateway(config())
        self.addCleanup(api.close)
        self.api.fast_available = api.fast_available
        with patch("hedge.hyper.time.monotonic", return_value=100) as clock:
            api.recent_weight(1000)
            self.event()
            self.assertFalse(self.engine.fast_due(100, {}))
            self.assertEqual(self.engine.due[""], 0)
            clock.return_value = 161
            self.event()
            self.assertEqual(self.engine.fast_due(161, {}), [""])

    def test_stream_gap_does_not_block_new_fill(self):
        api = Gateway(config())
        self.addCleanup(api.close)
        api.listen = Mock()
        api.streams = AccountStreams(api.config, [""])
        api.markets = {"SOL": 2}
        self.engine.api = api
        api.rest_pairs = Mock(return_value={"": (sol(0), sol(0), sol(0))})
        with patch.object(api.streams, "pairs", wraps=api.streams.pairs) as read:
            self.engine.poll([""])
            read.assert_called_once_with([""], timeout=0)
        self.event()
        api.rest_pairs.return_value = {"": (sol(0), sol(0), sol(0))}
        self.engine.poll(self.engine.fast_due(float("inf"), {}), urgent=True)
        api.rest_pairs.assert_called_once_with([""])

    def test_repeated_missing_ws_frames_schedule_periodic_rest(self):
        api = Gateway(config())
        self.addCleanup(api.close)
        api.listen = Mock()
        api.streams = AccountStreams(api.config, [""])
        api.markets = {"SOL": 2}
        self.engine.api = api
        api.rest_pairs = Mock(return_value={"": (sol(0), sol(0), sol(0))})
        with patch("hedge.engine.time.monotonic", return_value=100) as clock:
            for t in range(100, 111):
                clock.return_value = t
                self.engine.poll([""])
                due = self.engine.fast_due(t, {})
                if due:
                    self.engine.poll(due, urgent=True)
        self.assertGreaterEqual(api.rest_pairs.call_count, 2)
        self.assertLessEqual(api.rest_pairs.call_count, 6)

    def test_bad_status_does_not_abort_reconciliation(self):
        self.api.current = sol(1), sol(0), sol(0)
        self.api.responses = [TimeoutError()]
        self.engine.poll([""])
        pending = self.engine.pending["SOL"]
        pending.expires = now_ms() - 2000
        self.api.lookup = {"status": "order", "order": {"status": None, "order": {
            "cloid": pending.cloid, "coin": "SOL", "side": "A", "origSz": "1"}}}
        self.engine.poll([""])
        self.assertTrue(self.engine.tracks["SOL"].paused)
        self.assertEqual(len(self.api.sent), 1)

    def test_mixed_reply_must_not_be_retried_as_a_rejection(self):
        self.api.current = sol(1), sol(0), sol(0)
        self.api.responses = [{"status": "ok", "response": {"data": {"statuses": [
            {"error": "rejected", "filled": {"totalSz": "1"}}]}}}]
        self.engine.poll([""])
        self.assertIn("SOL", self.engine.pending)
        self.assertNotIn("SOL", self.engine.next_try)

    def test_status_timeout_retries_only_id_then_resolves(self):
        self.api.current = sol(1), sol(0), sol(0)
        self.api.responses = [TimeoutError()]
        self.engine.poll([""])
        pending = self.engine.pending["SOL"]
        pending.expires = now_ms() - 2000
        self.api.status = Mock(side_effect=[TimeoutError(), {"status": "order", "order": {
            "status": "filled", "order": {"cloid": pending.cloid, "coin": "SOL",
                                         "side": "A", "origSz": "1"}}}])
        self.engine.poll([""])
        self.assertEqual(self.api.status.call_count, 1)
        self.assertTrue(self.engine.pending)
        self.api.current = sol(1), sol(0), sol(-1)
        pending.retry_status_at = 0
        self.engine.poll([""])
        self.assertEqual(self.api.status.call_count, 2)
        self.assertFalse(self.engine.pending)
        self.assertEqual(len(self.api.sent), 1)

    def test_status_persistent_transport_error_stops_retries(self):
        self.api.current = sol(1), sol(0), sol(0)
        self.api.responses = [TimeoutError()]
        self.engine.poll([""])
        pending = self.engine.pending["SOL"]
        pending.expires = now_ms() - 2000
        self.api.status = Mock(side_effect=TimeoutError())
        for _ in range(4):
            pending.retry_status_at = 0
            self.engine.poll([""])
        self.assertEqual(self.api.status.call_count, 3)
        self.assertTrue(self.engine.tracks["SOL"].paused)
        self.assertEqual(len(self.api.sent), 1)

    def test_same_frame_settles_later_coin_before_increasing_earlier_one(self):
        from test_engine import state
        self.api.markets = {"SOL": 2, "ETH": 4}
        self.api.current = sol(1), sol(0), sol(0)
        self.engine.poll([""])
        self.api.current = state(SOL=1, ETH=2), sol(0), sol(-1)
        self.engine.poll([""])
        self.assertEqual([o.coin for o in self.api.sent], ["SOL", "ETH"])
