"""Offline replays of startup positions, gaps and reconnect races."""
from concurrent.futures import Future
from decimal import Decimal as D
from threading import Event
import unittest
from unittest.mock import Mock, patch

from hedge import recovery
from hedge.logic import Book, Unsafe
from test_inventory import InlinePool
from test_multi import A, SECOND, B
from test_ws_hedge import DirectHarness


def receipt(stamp, tid, start, change):
    size = D(change)
    return dict(coin="SOL", time=stamp, tid=tid, startPosition=str(start),
                side="B" if size > 0 else "A", sz=str(abs(size)), px="60.178")


class ReconnectTests(DirectHarness):
    def setUp(self):
        self.start(a="12.31", b="-14.75")
        self.base = self.t
        self.close = receipt(self.t + 1, 1, "12.31", "-12.31")
        self.entry = receipt(self.t + 2, 2, 0, "8.16")
        self.t += 2
        self.api.info = Mock(return_value=[self.close, self.entry])
        self.api.trade_check = lambda *_: (self.api.rest_pairs.return_value[""], None)
        self.api.quote = lambda _: Book(self.t, D("60.177"), D("60.178"))
        self.inline = patch.object(self.api, "history_pool", InlinePool())
        self.inline.start()
        self.addCleanup(self.inline.stop)

    def gap(self):
        self.api.epoch += 1
        self.bot.notification((None, [], True))

    def test_hidden_reentry_hedges_once_and_returns_to_original_b(self):
        self.gap()
        self.reconcile("8.16", 0, "-14.75")
        self.api.info.assert_called_once_with("userFillsByTime", user=A,
            startTime=self.base + 1, endTime=self.t, aggregateByTime=False)
        self.assertEqual(self.changes(), [D("-8.16")])
        self.assertFalse(self.bot.recovery.windows)
        self.reconcile("8.16", 0, "-22.91")
        self.bot.notification((A, [self.close, self.entry, self.entry], True))
        self.bot.dispatch_fills()
        self.assertEqual(len(self.changes()), 1)
        self.fill("8.16", "-8.16")
        self.reconcile(0, 0, "-14.75")
        self.assertEqual(self.changes(), [D("-8.16"), D("8.16")])
        self.assertEqual(self.bot.tracks["SOL"].overlay, 0)
        self.assertEqual(self.bot.tracks["SOL"].outside, D("-14.75"))

    def test_same_size_hidden_round_trip_and_unordered_same_ms_splits(self):
        self.gap()
        ts = self.t
        self.api.info.return_value = [
            receipt(ts, 3, 0, "12.31"), receipt(ts, 2, "1.52", "-1.52"),
            receipt(ts, 1, "12.31", "-10.79"), receipt(ts, 3, 0, "12.31")]
        self.reconcile("12.31", 0, "-14.75")
        self.assertEqual(self.changes(), [D("-12.31")])

    def test_partial_reduction_readd_below_start(self):
        self.gap()
        self.api.info.return_value = [
            receipt(self.t-1, 1, "12.31", "-12.01"), receipt(self.t, 2, ".30", ".25")]
        self.reconcile(".55", 0, "-14.75")
        self.assertEqual(self.changes(), [D("-.25")])
        self.assertEqual(self.bot.ledger.excluded[A, "SOL"], D(".30"))

    def test_live_ws_close_or_flat_resolves_without_waiting_for_history(self):
        self.gap()
        self.bot.notification((A, [self.close, self.entry], True))
        self.bot.dispatch_fills()
        self.assertFalse(self.changes())
        self.reconcile("8.16", 0, "-14.75")
        self.assertEqual(self.changes(), [D("-8.16")])
        self.api.info.assert_not_called()

    def test_no_startup_lot_no_history_request(self):
        self.start(a=0, b="-1.62")
        self.gap()
        self.reconcile(0, 0, "-1.62")
        self.fill(0, "0.82")
        self.assertEqual(self.changes(), [D("-.82")])
        self.api.info.assert_not_called()

    def test_common_sol_order_waits_for_both_sources(self):
        self.start(a="12.31", second=".82", b="-14.75")
        self.enterContext(patch.object(self.api, "history_pool", Mock()))
        jobs = []

        def enqueue(fn, *args):
            task = Future()
            jobs.append((task, fn, args))
            return task

        self.api.history_pool.submit.side_effect = enqueue
        rows = {A: [receipt(self.t+1, 1, "12.31", "-12.31"), receipt(self.t+2, 2, 0, "8.16")],
                SECOND: [receipt(self.t+3, 3, ".82", "1.65")]}
        self.api.info = Mock(side_effect=lambda method, user, **kw: rows[user])
        self.api.trade_check = lambda *_: (self.api.rest_pairs.return_value[""], None)
        self.api.quote = lambda _: Book(self.t, D("60.177"), D("60.178"))
        self.t += 3
        self.gap()
        self.reconcile("8.16", "2.47", "-14.75")
        self.assertEqual(len(jobs), 2)
        for task, fn, args in reversed(jobs):
            self.assertFalse(self.changes())
            task.set_result(fn(*args))
            self.reconcile("8.16", "2.47", "-14.75")
        self.assertEqual(self.changes(), [D("-9.81")])
        self.reconcile("8.16", "2.47", "-24.56")
        self.assertEqual(self.bot.tracks["SOL"].overlay, D("-9.81"))
        self.assertEqual(self.bot.tracks["SOL"].outside, D("-14.75"))

    def test_single_source_paper_recovery_remains_read_only(self):
        self.start(a="12.31", b="-14.75", single=True, paper=True)
        self.enterContext(patch.object(self.api, "history_pool", InlinePool()))
        self.api.info = Mock(return_value=[receipt(self.t+1, 1, "12.31", "-12.31"),
                                          receipt(self.t+2, 2, 0, "8.16")])
        self.api.quote = lambda _: Book(self.t, D("60.177"), D("60.178"))
        self.t += 2
        self.gap()
        self.reconcile("8.16", 0, "-14.75")
        self.assertEqual(self.bot.tracks["SOL"].overlay, D("-8.16"))
        self.api.send.assert_not_called()

    def test_disconnect_after_known_addition_replays_only_remaining_new_size(self):
        self.fill("12.31", "1.65")
        self.reconcile("13.96", 0, "-16.4")
        self.gap()
        self.api.info.return_value = [receipt(self.t+1, 5, "13.96", "-1.65")]
        self.reconcile("12.31", 0, "-16.4")
        self.assertEqual(self.changes(), [D("-1.65"), D("1.65")])
        self.reconcile("12.31", 0, "-14.75")
        self.assertEqual(self.bot.tracks["SOL"].overlay, 0)

    def test_unconfirmed_history_and_retry_keep_anchor(self):
        self.gap()
        self.api.info.side_effect = [TimeoutError(), [self.entry], [], [self.close, self.entry]]
        for _ in range(3):
            with self.assertLogs("hedge.recovery", level="WARNING"):
                self.reconcile("8.16", 0, "-14.75")
            self.assertFalse(self.changes())
            self.assertIn("SOL", self.bot.recovery.blocked)
            self.assertFalse(self.bot.recovery.ready())
            self.bot.recovery.windows["", A].retry = 0
        self.reconcile("8.16", 0, "-14.75")
        self.assertEqual(self.changes(), [D("-8.16")])
        self.assertEqual({c.kwargs["startTime"] for c in self.api.info.call_args_list},
                         {self.base + 1})

    def test_malformed_or_disconnected_receipts_cannot_free_the_startup_lot(self):
        self.gap()
        for rows in ([self.close, dict(self.entry, px="0")],
                     [self.close, self.entry, dict(self.entry, sz="1")],
                     [self.close, self.entry, receipt(self.t, 7, "100", "-1"),
                      receipt(self.t, 8, "99", "1")]):
            self.api.info.return_value = rows
            self.reconcile("8.16", 0, "-14.75")
            self.assertIn("SOL", self.bot.recovery.blocked)
            self.assertEqual(self.bot.ledger.excluded[A, "SOL"], D("8.16"))
            self.assertFalse(self.changes())
            self.bot.recovery.windows["", A].retry = 0

    def test_new_gap_discards_inflight_job_and_retains_earliest_snapshot(self):
        self.gap()
        delayed = Future()
        delayed.set_running_or_notify_cancel()
        self.api.history_pool = Mock()
        self.api.history_pool.submit.return_value = delayed
        self.reconcile("8.16", 0, "-14.75")
        self.assertFalse(self.changes())
        self.gap()
        delayed.set_result({"SOL": (D("0"), {})})
        self.api.history_pool = InlinePool()
        self.api.info.return_value = [self.close, self.entry, receipt(self.t, 3, "8.16", "-1")]
        self.reconcile("7.16", 0, "-14.75")
        self.assertEqual(self.api.info.call_args.kwargs["startTime"], self.base+1)
        self.assertEqual(self.changes(), [D("-7.16")])

    def test_reconnect_does_not_reset_anchor_to_rest_during_disconnect(self):
        self.api.connected = False
        self.gap()
        self.reconcile("8.16", 0, "-14.75")
        self.assertFalse(self.changes())
        self.api.info.assert_not_called()
        self.gap()
        self.api.connected = True
        self.api.connected_at = self.t + 2
        self.reconcile("8.16", 0, "-14.75")
        self.api.info.assert_not_called()
        self.bot.recovery.windows["", A].retry = 0
        self.reconcile("8.16", 0, "-14.75")
        self.assertEqual(self.changes(), [D("-8.16")])

    def test_slow_history_does_not_block_btc(self):
        self.inline.stop()
        began, release = Event(), Event()
        self.addCleanup(release.set)

        def slow(*args, **kwargs):
            began.set()
            if not release.wait(3):
                raise TimeoutError()
            return [self.close, self.entry]

        self.api.info.side_effect = slow
        self.api.markets["BTC"] = 5
        self.api.contracts["BTC"] = {"maxLeverage": 40}
        self.api.market_frame("activeAssetData", {"user": B, "coin": "BTC",
                              "leverage": {"type": "cross", "value": 5}})
        self.api.market_frame("bbo", {"coin": "BTC", "time": self.t,
                              "bbo": [{"px": "49624", "sz": "1"}, {"px": "49625", "sz": "1"}]})
        self.gap()
        self.reconcile("8.16", 0, "-14.75")
        self.assertTrue(began.wait(1))
        task = self.bot.recovery.windows["", A].task
        self.assertFalse(task.done())
        self.assertFalse(self.changes())
        self.t += 1
        btc = dict(receipt(self.t, 50, 0, "-0.00099"), coin="BTC", px="49624")
        self.bot.notification((SECOND, [btc], False))
        self.bot.dispatch_fills()
        self.assertEqual(self.changes(), [D("0.00099")])
        self.assertFalse(task.done())
        release.set()
        task.result(timeout=2)
        self.assertEqual(self.bot.recovery.ready(), {""})
        self.assertEqual(len(self.changes()), 1)

    def test_newer_exit_during_download_only_hedges_current_remainder(self):
        self.gap()
        delayed = Future()
        self.api.history_pool = Mock()
        self.api.history_pool.submit.return_value = delayed
        self.reconcile("8.16", 0, "-14.75")
        self.fill("8.16", "-1.25")
        self.assertFalse(self.changes())
        fn, *args = self.api.history_pool.submit.call_args.args
        delayed.set_result(fn(*args))
        self.reconcile("6.91", 0, "-14.75")
        self.assertEqual(self.changes(), [D("-6.91")])

    def test_budget_and_non_source_guard(self):
        self.api.recent_weight(900)
        with self.assertRaises(Unsafe):
            self.api.history_page(A, 1, 2)
        with self.assertRaises(Unsafe):
            self.api.history_page(B, 1, 2)
        self.api.info.assert_not_called()


class Pages(unittest.TestCase):
    def test_inclusive_pagination_and_duplicates(self):
        api = Mock(epoch=4)
        a, b, c, d = [receipt(i, j, 0, "1") for j, i in enumerate([1, 2, 2, 3])]
        api.history_page.side_effect = [[a, b, c], [c, b, d], [d]]
        with patch.object(recovery, "PAGE", 3):
            self.assertEqual(list(recovery.history(api, A, 1, 3, 4)), [a, b, c, d])
        self.assertEqual([c.args[1] for c in api.history_page.call_args_list], [1, 2, 3])

    def test_full_millisecond_and_truncated_history_are_not_confirmed(self):
        api = Mock(epoch=2)
        api.history_page.return_value = [receipt(1, j, 0, "1") for j in range(2)]
        with patch.object(recovery, "PAGE", 2), self.assertRaises(Unsafe):
            recovery.history(api, A, 1, 10, 2)
        with patch.object(recovery, "LIMIT", 2), self.assertRaises(Unsafe):
            recovery.history(api, A, 1, 10, 2)
