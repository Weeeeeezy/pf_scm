import unittest
from unittest.mock import Mock
from decimal import Decimal as D

from hedge.config import env_config
from hedge.engine import Engine
from hedge.hyper import AccountStreams, Gateway, now_ms
from hedge.logic import Leverage, Position, Snapshot, Unsafe
from test_engine import FakeGateway, CROSS, ISOLATED


A, SECOND, B = ("0x" + c * 40 for c in "abc")


def config(**kwargs):
    return env_config(dict({"SOURCE_ADDRESS": A + ", " + SECOND, "HEDGE_ADDRESS": B,
                            "NETWORK": "testnet"}, **kwargs))


def sol(size, leverage=CROSS):
    return Snapshot(now_ms(), {"SOL": Position(D(size), abs(D(size)) * 100, leverage)}
                    if size else {})


class MultiTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeGateway()
        self.api.config = config()
        self.api.dexes = [""]
        self.api.pairs = lambda dexes: {"": self.api.current}
        self.api.set_leverage = Mock()
        self.engine = Engine(self.api, live=True)

    def start(self, a=0, second=0, b=0):
        self.api.current = sol(a), sol(second), sol(b)
        self.engine.start()

    def tick(self, a, second, b, setting=CROSS):
        self.api.current = sol(a, ISOLATED), sol(second), sol(b, setting)
        self.engine.poll([""])

    def changes(self):
        return [o.change for o in self.api.sent]

    def test_config(self):
        self.assertEqual(config().sources, (A, SECOND))
        self.assertEqual(config(SOURCE_ADDRESS=A).margin_mode, "cross")
        for invalid in [A + "," + B, A + "," + A.upper().replace("0X", "0x"),
                        A + ",", ",".join(f"0x{i:040x}" for i in range(1, 11))]:
            with self.assertRaises(Unsafe):
                config(SOURCE_ADDRESS=invalid)
        with self.assertRaises(Unsafe):
            config(HEDGE_MARGIN_MODE="mirror")

    def test_startup_exclusions_are_independent_and_b_is_preserved(self):
        self.start(4, 0, -2)
        self.tick(7, 1, -2)
        self.tick(7, 1, -6)
        self.tick(2, 1, -6)
        self.tick(0, 1, -3)
        self.tick(2, 1, -3)
        self.tick(2, 1, -5)
        self.tick(0, 0, -5)
        self.tick(0, 0, -2)
        self.assertEqual(self.changes(), [-4, 3, -2, 3])
        self.assertEqual(self.engine.tracks["SOL"].overlay, 0)
        self.api.set_leverage.assert_not_called()

    def test_offset_then_reverse_then_close(self):
        self.engine.mirror.poll = Mock()
        self.start()
        self.tick(3, -3, 0)
        self.tick(3, -1, 0)
        self.tick(3, -1, -2)
        self.tick(0, -1, -2)
        self.tick(0, -1, 0)
        self.tick(0, -1, 1)
        self.tick(0, 0, 1)
        self.assertEqual(self.changes(), [-2, 2, 1, -1])
        self.assertEqual([o.reduce_only for o in self.api.sent], [False, True, False, True])
        self.engine.mirror.poll.assert_not_called()

    def test_old_reversal_and_same_side_reentry(self):
        self.start(3, 2)
        self.engine.group.started["", SECOND] -= 10
        self.engine.since[""] -= 10
        fill = {"coin": "SOL", "time": now_ms(), "startPosition": "0",
                "side": "B", "sz": "1", "px": "60", "tid": 42}
        self.engine.notification((SECOND, [fill, fill], False))
        self.tick(3, 1, 0)
        self.tick(-2, 1, -1)
        self.assertEqual(self.changes(), [-1, 1])

    def test_switch_only_flat_preserves_b_leverage_and_waits(self):
        self.start()
        self.api.read_leverage = Mock(return_value=Leverage("isolated", 7))
        self.tick(2, 1, 0)
        self.tick(2, 1, 0)
        self.api.set_leverage.assert_called_once_with("SOL", Leverage("cross", 7))
        self.assertFalse(self.changes())
        self.api.read_leverage.return_value = Leverage("cross", 7)
        self.tick(2, 1, 0)
        self.assertEqual(self.changes(), [-3])
        self.api.read_leverage.assert_called_with(B, "SOL")

    def test_source_setting_changes_alone_do_not_change_b(self):
        self.start()
        self.tick(1, 1, 0)
        self.tick(1, 1, -2)
        self.api.current = sol(1, Leverage("cross", 9)), sol(1, ISOLATED), sol(-2)
        self.engine.poll([""])
        self.assertEqual(self.changes(), [-2])
        self.api.set_leverage.assert_not_called()

    def test_flat_unknown_leverage_and_cross_disabled_are_blocked(self):
        self.start()
        self.api.read_leverage = Mock(return_value=None)
        self.tick(1, 1, 0)
        self.api.read_leverage.return_value = CROSS
        self.api.validate_leverage = Mock(side_effect=Unsafe("onlyIsolated"))
        self.tick(1, 1, 0)
        self.assertFalse(self.changes())
        self.api.set_leverage.assert_not_called()

    def test_old_positions_on_both_wallets_do_not_cancel_exclusions(self):
        self.start(2, -2)
        self.tick(4, -4, 0)
        self.assertFalse(self.changes())
        self.tick(0, -5, 0)
        self.tick(1, -5, 3)
        self.assertEqual(self.changes(), [3, -1])

    def test_existing_isolated_overlay_preserves_settings_and_original_lot(self):
        self.start(b="-1.62")
        self.api.read_leverage = Mock(side_effect=AssertionError("B already open"))
        self.api.validate_leverage = Mock(side_effect=Unsafe("onlyIsolated"))
        self.tick("0.82", 0, "-1.62", ISOLATED)
        self.tick("0.82", 0, "-2.44", ISOLATED)
        self.tick(0, 0, "-2.44", ISOLATED)
        self.tick(0, 0, "-1.62", ISOLATED)
        self.assertEqual(self.changes(), [D("-0.82"), D("0.82")])
        self.assertEqual(self.engine.tracks["SOL"].overlay, 0)
        self.api.set_leverage.assert_not_called()
        self.api.validate_leverage.assert_not_called()

    def test_reversal_requires_confirmed_cross_only_after_flat(self):
        self.start(b=-1)
        self.api.read_leverage = Mock(return_value=ISOLATED)
        self.tick(-3, 0, -1, ISOLATED)
        self.assertTrue(self.api.sent[0].reduce_only)
        self.api.set_leverage.assert_not_called()
        self.tick(-3, 0, 0)
        self.api.set_leverage.assert_called_once_with("SOL", Leverage("cross", 5))
        self.assertEqual(self.changes(), [1])
        self.api.read_leverage.return_value = Leverage("cross", 5)
        self.tick(-3, 0, 0)
        self.assertEqual(self.changes(), [1, 2])

    def test_paper_reversal_from_isolated_keeps_virtual_cross(self):
        self.engine = Engine(self.api, live=False)
        self.start(b=-1)
        for _ in range(3):
            self.tick(-3, 0, -1, ISOLATED)
        self.assertEqual(self.engine.tracks["SOL"].expected, 2)
        self.assertEqual(self.engine.margins.virtual["SOL"], Leverage("cross", 5))
        self.api.set_leverage.assert_not_called()

    def test_incomplete_stale_or_changed_source_blocks_order(self):
        self.start()
        self.api.current = sol(1), sol(0)
        self.engine.poll([""])
        self.api.current = sol(1), Snapshot(now_ms()-6000, {}), sol(0)
        self.engine.poll([""])
        self.api.recheck = lambda coin: (sol(1), sol(-1), sol(0))
        self.tick(1, 1, 0)
        self.assertFalse(self.changes())

    def test_paper_handles_multiple_sources_without_writes(self):
        self.engine = Engine(self.api, live=False)
        self.start()
        self.tick(1, 3, 0)
        self.tick(1, 2, 0)
        self.assertEqual(self.engine.tracks["SOL"].overlay, -3)
        self.assertEqual(self.engine.margins.virtual["SOL"], CROSS)
        self.api.set_leverage.assert_not_called()
        self.assertFalse(self.changes())

    def test_ws_and_rest_order_by_config(self):
        cfg = config()
        api = Gateway(cfg)
        self.addCleanup(api.close)
        api.streams = AccountStreams(cfg, [""])
        api.listen = Mock()
        for user in (B, SECOND, A):
            if user == A:
                with self.assertRaises(Unsafe):
                    api.streams.pairs([""], timeout=0)
            api.streams.receive({"user": user, "clearinghouseStates": [
                ["", {"time": now_ms(), "assetPositions": [], "marginSummary": {}}]]})
        self.assertEqual(api.pairs([""])[""], tuple(api.streams.frames[u][""] for u in (A, SECOND, B)))
        api.state = lambda user, dex: user
        self.assertEqual(api.rest_pairs([""])[""], (A, SECOND, B))
