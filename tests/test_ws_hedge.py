import unittest
from decimal import Decimal as D
from unittest.mock import Mock

from hedge.engine import Engine
from hedge.hyper import Gateway, now_ms
from hedge.logic import Snapshot
from test_multi import A, SECOND, B, config, sol


class DirectHarness(unittest.TestCase):
    def setUp(self):
        self.start()

    def start(self, a="0.82", second=0, b="-1.62", single=False, paper=False):
        cfg = config(SOURCE_ADDRESS=A) if single else config()
        api = self.api = Gateway(cfg)
        self.addCleanup(api.close)
        api.markets = {"SOL": 2}
        api.dexes = [""]
        api.contracts = {"SOL": {"maxLeverage": 20}}
        api.connected = True
        api.info = Mock(side_effect=AssertionError("unexpected REST"))
        api.send = Mock(side_effect=lambda order, *_: {"status": "ok", "response": {"data": {
            "statuses": [{"filled": {"totalSz": str(abs(order.change))}}]}}})
        self.t = now_ms() - 300
        self.single = single
        api.pairs = Mock(return_value=self.frames(a, second, b))
        self.bot = Engine(api, live=not paper)
        self.bot.start()
        api.market_frame("openOrders", {"user": B, "dex": "", "orders": []})
        api.market_frame("activeAssetData", {"user": B, "coin": "SOL",
                                            "leverage": {"type": "cross", "value": 3}})
        self.book()

    def book(self, qty="10", offset=0):
        self.api.market_frame("bbo", {"coin": "SOL", "time": now_ms()+offset,
                              "bbo": [{"px": "59.95", "sz": qty}, {"px": "59.96", "sz": qty}]})

    def frames(self, a, second, b):
        sizes = (a, b) if self.single else (a, second, b)
        return {"": tuple(Snapshot(self.t, sol(v).positions) for v in sizes)}

    def reconcile(self, a, second, b):
        self.t += 1
        self.api.rest_pairs = Mock(return_value=self.frames(a, second, b))
        self.bot.poll([""], urgent=True)

    def fill(self, start, delta, user=A, tid=None, snapshot=False, dispatch=True):
        self.t += 1
        event = dict(coin="SOL", time=self.t, tid=self.t if tid is None else tid,
                     side="B" if D(delta)>0 else "A", sz=str(abs(D(delta))),
                     startPosition=str(start), px="59.965")
        self.bot.notification((user, [event], snapshot))
        if dispatch:
            self.bot.dispatch_fills()
        return event

    def changes(self):
        return [c.args[0].change for c in self.api.send.call_args_list]


class DirectHedgeTests(DirectHarness):
    def test_add_close_new_then_old_volume(self):
        event = self.fill("0.82", "1.65")
        self.api.info.assert_not_called()
        self.assertEqual(self.changes(), [D("-1.65")])
        self.bot.notification((A, [event], False))
        self.bot.dispatch_fills()
        self.reconcile("2.47", 0, "-3.27")
        self.fill("2.47", "-0.65")
        self.reconcile("1.82", 0, "-2.62")
        self.fill("1.82", "-1.2")
        self.reconcile("0.62", 0, "-1.62")
        self.fill("0.62", "-0.62")
        self.assertEqual(self.changes(), [D("-1.65"), D("0.65"), 1])
        self.assertTrue(self.api.send.call_args.args[0].reduce_only)
        self.api.info.assert_not_called()

    def test_readd_below_original_after_reducing_old(self):
        self.fill("0.82", "-0.52")
        self.assertFalse(self.changes())
        self.fill("0.30", "0.25")
        self.assertEqual(self.changes(), [D("-0.25")])

    def test_single_source_short_add(self):
        self.start(a=-2, b=0, single=True)
        self.fill(-2, -1)
        self.assertEqual(self.changes(), [1])
        self.reconcile(-3, 0, 1)
        self.fill(-3, 3)
        self.assertEqual(self.changes(), [1, -1])

    def test_reversal_hedges_only_new_side(self):
        self.fill("0.82", "-1.82")
        self.assertEqual(self.changes(), [1])

    def test_same_timestamp_partial_fills_and_other_wallet_net(self):
        first = self.fill("0.82", 1, dispatch=False)
        self.t -= 1
        self.fill("1.82", 2, tid=123, dispatch=False)
        self.bot.notification((A, [first], False))
        self.fill(0, -1, user=SECOND)
        self.assertEqual(self.changes(), [-2])

    def test_pending_never_doubled(self):
        self.api.send.side_effect = TimeoutError()
        self.fill("0.82", 1)
        self.fill("1.82", 2)
        self.assertEqual(self.changes(), [-1])
        self.assertIn("SOL", self.bot.pending)

    def test_gap_snapshot_disconnect_and_queued_events_force_recheck(self):
        self.fill("1.82", 1)
        self.assertFalse(self.changes())
        self.start()
        self.fill("0.82", 1, snapshot=True)
        self.assertFalse(self.changes())
        self.start()
        self.bot.notification((None, [], True))
        self.fill("0.82", 1)
        self.assertFalse(self.changes())
        self.start()
        self.api.events.put((None, [], True))
        self.fill("0.82", 1)
        self.assertFalse(self.changes())

    def test_stale_or_shallow_book_and_external_order(self):
        self.book(offset=-2000)
        self.fill("0.82", 1)
        self.book(qty="0.1")
        self.fill("1.82", 1)
        self.book()
        self.api.market_frame("openOrders", {"user": B, "dex": "", "orders": [
            {"coin": "SOL", "oid": 1}]})
        self.fill("2.82", 1)
        self.assertFalse(self.changes())
        self.assertIn("", self.bot.fast)

    def test_full_depth_when_top_is_too_small(self):
        self.book(qty="0.1")
        self.api.market_frame("l2Book", {"coin": "SOL", "time": now_ms(), "levels": [
            [{"px": "59.95", "sz": "0.1"}, {"px": "59.91", "sz": "2"}],
            [{"px": "59.96", "sz": "2"}]]})
        self.fill("0.82", 1)
        self.assertEqual(self.changes(), [-1])
        self.assertLess(self.api.send.call_args.args[0].price, D("59.91"))

    def test_paper_direct_fill_never_sends(self):
        self.start(paper=True)
        self.fill("0.82", 1)
        self.assertEqual(self.bot.tracks["SOL"].overlay, -1)
        self.api.send.assert_not_called()

    def test_new_flat_position_requires_known_cross(self):
        self.start(a=0, b=0)
        self.api.market_frame("activeAssetData", {"user": B, "coin": "SOL",
                              "leverage": {"type": "isolated", "value": 3}})
        self.fill(0, 1)
        self.assertFalse(self.changes())
        self.api.info.assert_not_called()

    def test_real_loop_dispatches_before_rest(self):
        class StopLoop(BaseException):
            pass

        self.api.listen = Mock()
        self.bot.start = Mock()
        self.api.events.put((A, [dict(coin="SOL", time=self.t+1, startPosition="0.82",
                                      side="B", px="60", sz="1.65", tid=456)], False))

        def after_send(due):
            self.assertEqual(self.changes(), [D("-1.65")])
            raise StopLoop()

        self.api.rest_pairs = after_send
        with self.assertRaises(StopLoop):
            self.bot.run()
        self.api.info.assert_not_called()

    def test_reconnect_requires_rest_before_fast_dispatch(self):
        self.api.epoch += 1
        self.bot.notification((None, [], True))
        event = self.fill("0.82", "-0.32")
        self.api.info = Mock(return_value=[event])
        self.assertFalse(self.changes())
        self.reconcile("0.50", 0, "-1.62")
        if self.bot.recovery.windows:
            self.bot.recovery.windows["", A].task.result(timeout=2)
            self.reconcile("0.50", 0, "-1.62")
        self.assertFalse(self.bot.recovery.blocked)
        self.assertFalse(self.changes())
        self.fill("0.50", "0.25")
        self.assertEqual(self.changes(), [D("-0.25")])

    def test_old_lot_shrinks_on_replayed_close_without_direct_order(self):
        self.fill("0.82", "-0.62", snapshot=True)
        self.assertFalse(self.changes())
        self.reconcile("0.20", 0, "-1.62")
        self.fill("0.20", "0.30")
        self.assertEqual(self.changes(), [D("-0.30")])

    def test_incomplete_fill_cannot_make_startup_position_tradeable(self):
        self.api.trade_check = lambda *args: (self.frames("0.82", 0, "-1.62")[""], None)
        self.api.quote = lambda coin: self.api.cache["bbo", coin][1]
        for bad in [dict(), dict(sz="0.82", side="B", px="NaN"), dict(sz="-1", side="B", px="60")]:
            self.t += 1
            msg = dict(coin="SOL", time=self.t, tid=self.t, startPosition="0", **bad)
            self.bot.notification((A, [msg], False))
            self.reconcile("0.82", 0, "-1.62")
            self.assertFalse(self.changes())
            self.assertEqual(self.bot.ledger.excluded[A, "SOL"], D("0.82"))

    def test_newer_account_frame_prevents_fast_trade_with_wrong_b(self):
        from hedge.hyper import AccountStreams
        self.api.streams = AccountStreams(self.api.config, [""])
        self.t += 10
        for user, frame in zip(self.api.streams.users, self.frames("0.82", 0, "2")[""]):
            self.api.streams.frames[user] = {"": frame}
        # An external update reversed B. A sale would now have to be reduce-only.
        self.fill("0.82", 1)
        self.assertFalse(self.changes())
        self.assertIn("", self.bot.fast)

    def test_newer_contradictory_other_wallet_prevents_fast_trade(self):
        from hedge.hyper import AccountStreams
        self.api.streams = AccountStreams(self.api.config, [""])
        self.t += 10
        for user, frame in zip(self.api.streams.users, self.frames("0.82", -1, "-1.62")[""]):
            self.api.streams.frames[user] = {"": frame}
        self.fill("0.82", 1)
        self.assertFalse(self.changes())

    def test_matching_newer_frame_keeps_direct_route(self):
        from hedge.hyper import AccountStreams
        self.api.streams = AccountStreams(self.api.config, [""])
        self.t += 10
        for user, frame in zip(self.api.streams.users, self.frames("0.82", 0, "-1.62")[""]):
            self.api.streams.frames[user] = {"": frame}
        self.fill("0.82", 1)
        self.assertEqual(self.changes(), [-1])

    def test_same_ms_snapshot_before_fill_is_not_a_close(self):
        self.fill("0.82", 1)
        frames = self.frames("0.82", 0, "-2.62")[""]
        self.api.rest_pairs = Mock(return_value={"": frames})
        self.api.trade_check = lambda *args: (frames, None)
        self.api.quote = lambda coin: self.api.cache["bbo", coin][1]
        self.bot.poll([""], urgent=True)
        self.assertEqual(self.changes(), [-1])
        self.reconcile("1.82", 0, "-2.62")
        self.assertEqual(self.changes(), [-1])
        self.assertEqual(self.bot.tracks["SOL"].overlay, -1)

    def test_disconnect_while_quoting_never_submits_old_decision(self):
        self.t += 5
        frames = self.frames("1.82", 0, "-1.62")[""]
        self.api.rest_pairs = Mock(return_value={"": frames})
        self.api.trade_check = lambda *args: (frames, None)

        def disconnect(coin):
            self.api.epoch += 1
            self.api.connected = False
            self.api.events.put((None, [], True))
            return self.api.cache["bbo", coin][1]

        self.api.quote = disconnect
        self.bot.poll([""], urgent=True)
        self.assertFalse(self.changes())
        self.assertIn("", self.bot.resync)

    def test_invalid_entry_in_batch_inhibits_direct_trade(self):
        self.fill("0.82", 1, dispatch=False)
        self.bot.notification((A, [{"coin": "SOL", "side": "A"}], False))
        self.bot.dispatch_fills()
        self.assertFalse(self.changes())
        self.assertIn("", self.bot.fast)

    def test_immediate_rest_after_ws_no_match_preserves_retry(self):
        from unittest.mock import patch
        from test_speed import NO_MATCH
        self.api.send.side_effect = [NO_MATCH]
        with patch("hedge.engine.time.monotonic", return_value=100):
            self.fill("0.82", 1)
            # The fill scheduled an immediate REST read. It may beat the retry deadline.
            due = self.bot.fast_due(100, {})
            if due:
                self.reconcile("1.82", 0, "-1.62")
            self.assertEqual(len(self.changes()), 1)
            self.assertAlmostEqual(self.bot.fast[""], 100.15)

    def test_prior_snapshot_does_not_mutate_startup_baseline(self):
        self.bot.notification((A, [dict(coin="SOL", tid=16, time=self.t-1, side="B",
                                        startPosition="0", px="60", sz="0.82")], True))
        self.reconcile("0.82", 0, "-1.62")
        self.assertEqual(self.bot.ledger.excluded[A, "SOL"], D("0.82"))
        self.assertFalse(self.changes())

    def test_replay_of_malformed_message_does_not_hide_valid_fill(self):
        self.t += 1
        msg = dict(coin="SOL", tid=16, time=self.t, side="B", startPosition="0.82", px="60", sz="1")
        self.bot.notification((A, [msg | {"px": ""}], False))
        self.bot.notification((A, [msg], False))
        self.assertEqual(self.bot.ledger.updates[A, "SOL"][1].size, D("1.82"))
        self.assertFalse(self.changes())

    def test_wrong_market_order_on_b_never_counts_as_an_empty_book(self):
        from hedge.logic import Unsafe
        for bad in ({"coin": ""}, {"coin": None}, None):
            with self.assertRaises(Unsafe):
                self.api.check_orders("SOL", [bad])
