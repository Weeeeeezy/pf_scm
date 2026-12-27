import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from eth_account import Account
from hyperliquid.api import API

from hedge.__main__ import session_lock
from hedge.config import Config
from hedge.engine import Engine
from hedge.hyper import Gateway, now_ms, parse_leverage, parse_state
from hedge.logic import Leverage, Order, Unsafe


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config("0x" + "12" * 20, "0x" + "34" * 20, "testnet", (), margin_mode="mirror")
        self.gateway = Gateway(self.cfg)
        self.addCleanup(self.gateway.close)
        self.agent = Account.create()
        self.master = self.cfg.hedge
        self.received = []
        self.orders = []
        mock = patch.object(API, "post", side_effect=self.route)
        mock.start()
        self.addCleanup(mock.stop)

    def route(self, path, data):
        if path == "/exchange":
            # Capture the SDK output locally. No signed message leaves the test.
            self.received.append(data)
            return {"status": "ok", "response": {"type": "default"}}
        self.assertEqual(path, "/info")
        name = data["type"]
        core = {"universe": [{"name": "BTC", "szDecimals": 5},
                             {"name": "SOL", "szDecimals": 2, "maxLeverage": 10}]}
        builder = {"universe": [{"name": "xyz:XYZ100", "szDecimals": 3, "maxLeverage": 5,
                                 "marginMode": "strictIsolated"}]}
        if name == "activeAssetData":
            return {"user": data["user"], "coin": data["coin"],
                    "leverage": {"type": "isolated", "value": 2, "rawUsd": "123.40"}}
        if name == "userRole":
            if data["user"].lower() == self.agent.address.lower():
                return {"role": "agent", "data": {"user": self.master}}
            if data["user"] == self.cfg.hedge and self.master != self.cfg.hedge:
                return {"role": "subAccount", "data": {"master": self.master}}
            return {"role": "user"}
        if name == "allPerpMetas":
            return [core, builder]
        if name == "perpDexs":
            return [None, {"name": "xyz"}]
        if name == "meta" and data["dex"] == "xyz":
            return builder
        if name == "l2Book":
            return {"coin": data["coin"], "time": now_ms(), "levels": [[{"px": "99.9", "sz": "2"}], [{"px": "100.1", "sz": "3"}]]}
        if name == "clearinghouseState":
            return {"time": now_ms(), "assetPositions": [], "marginSummary": {}}
        if name == "openOrders":
            self.assertEqual(data["user"], self.cfg.hedge)
            return self.orders
        self.fail(f"Unexpected API request {name}")

    def test_real_sdk_serialization_and_signing_offline(self):
        api = self.gateway
        api.prepare()
        api.authorize(self.agent.key.hex())
        cloid = "0x" + "a1" * 16
        expires = now_ms() + 5000
        api.send(Order("SOL", Decimal("-1.25"), Decimal("99.9"), False), cloid, expires)
        payload, = self.received
        self.assertIsNone(payload["vaultAddress"])
        self.assertEqual(payload["expiresAfter"], expires)
        self.assertEqual(set(payload["signature"]), {"r", "s", "v"})
        self.assertEqual(payload["action"], {"type": "order", "grouping": "na", "orders": [{
            "a": 1, "b": False, "p": "99.9", "s": "1.25", "r": False,
            "t": {"limit": {"tif": "Ioc"}}, "c": cloid}]})

    def test_subaccount_and_builder_dex(self):
        self.master = "0x" + "cd"*20
        api = self.gateway
        api.prepare()
        api.authorize(self.agent.key.hex())
        api.send(Order("xyz:XYZ100", Decimal("1.123"), Decimal(100), True),
                 "0x" + "da" * 16, now_ms() + 5000)
        payload, = self.received
        self.assertEqual(payload["vaultAddress"], self.cfg.hedge)
        order, = payload["action"]["orders"]
        self.assertEqual(order["a"], 110000)
        self.assertTrue(order["r"])
        self.assertTrue(order["b"])

    def test_engine_through_sdk_sends_setting_before_opposite_order_offline(self):
        api = self.gateway
        api.prepare()
        api.authorize(self.agent.key.hex())
        engine = Engine(api, live=True)
        engine.start()
        source_setting = {"type": "cross", "value": 4}
        hedge_setting = {"type": "isolated", "value": 2}
        hedge_size = 0

        def venue(path, data):
            # The API transport is mocked for both reads and signed actions.
            reply = self.route(path, data)
            if path == "/exchange" and data["action"]["type"] == "order":
                status = {"filled": {"totalSz": "2"}}
                return {"status": "ok", "response": {"type": "order", "data": {"statuses": [status]}}}
            if data.get("type") == "activeAssetData":
                self.assertEqual(data["user"], self.cfg.hedge)
                reply["leverage"] = hedge_setting
            if data.get("type") == "clearinghouseState":
                source = data["user"] == self.cfg.source
                if source or hedge_size:
                    pos = {"coin": "SOL", "szi": "2" if source else str(hedge_size),
                           "positionValue": "200", "leverage": source_setting if source else hedge_setting}
                    reply["assetPositions"] = [{"type": "oneWay", "position": pos}]
            return reply

        with patch.object(API, "post", side_effect=venue), self.assertLogs("hedge", level="INFO"):
            engine.update("", *api.pairs([""])[""])
            engine.update("", *api.pairs([""])[""])
            self.assertEqual([r["action"]["type"] for r in self.received], ["updateLeverage"])
            hedge_setting = source_setting.copy()
            engine.update("", *api.pairs([""])[""])
            hedge_size = -2
            engine.update("", *api.pairs([""])[""])
            source_setting = {"type": "cross", "value": 5}
            engine.update("", *api.pairs([""])[""])
        actions = [r["action"] for r in self.received]
        self.assertEqual([a["type"] for a in actions], ["updateLeverage", "order", "updateLeverage"])
        self.assertEqual([actions[0]["leverage"], actions[2]["leverage"]], [4, 5])
        self.assertTrue(actions[0]["isCross"])
        self.assertFalse(actions[1]["orders"][0]["b"])
        self.assertEqual(actions[1]["orders"][0]["s"], "2")
        self.assertEqual(engine.tracks["SOL"].expected, -2)

    def test_real_sdk_sets_cross_and_isolated_only_on_hedge(self):
        self.master = "0x" + "cd" * 20
        api = self.gateway
        api.prepare()
        with self.assertRaises(Unsafe):
            api.set_leverage("SOL", Leverage("cross", 4))
        api.authorize(self.agent.key.hex())
        api.exchange.set_expires_after(123)
        earliest = now_ms() + 5000
        api.set_leverage("SOL", Leverage("cross", 4))
        api.set_leverage("xyz:XYZ100", Leverage("isolated", 3))
        self.assertEqual([p["action"] for p in self.received], [
            {"type": "updateLeverage", "asset": 1, "isCross": True, "leverage": 4},
            {"type": "updateLeverage", "asset": 110000, "isCross": False, "leverage": 3},
        ])
        for payload in self.received:
            self.assertEqual(payload["vaultAddress"], self.cfg.hedge)
            self.assertGreaterEqual(payload["expiresAfter"], earliest)
            self.assertEqual(set(payload["signature"]), {"r", "s", "v"})

    def test_restricted_mode_unknown_max_and_exchange_rejection(self):
        api = self.gateway
        api.prepare()
        api.authorize(self.agent.key.hex())
        for coin, value in [("SOL", 11), ("xyz:XYZ100", 3), ("BTC", 2)]:
            with self.assertRaises(Unsafe):
                api.set_leverage(coin, Leverage("cross", value))
        self.assertFalse(self.received)
        for reply in [{"status": "err", "response": "insufficient margin"},
                      {"status": "ok"}, None]:
            with patch.object(api.exchange, "update_leverage", return_value=reply), self.assertRaises(Unsafe):
                api.set_leverage("SOL", Leverage("isolated", 4))

    def test_flat_settings_are_checked_for_address_coin_and_content(self):
        api = self.gateway
        self.assertEqual(api.read_leverage(self.cfg.hedge, "SOL"), Leverage("isolated", 2))
        ok = {"coin": "SOL", "user": self.cfg.hedge, "leverage": {"type": "cross", "value": 4}}
        for change in [{"user": self.cfg.source}, {"coin": "ETH"}, {"leverage": None}]:
            with patch.object(api, "info", return_value=ok | change), self.assertRaises(Unsafe):
                api.read_leverage(self.cfg.hedge, "SOL")

    def test_state_preserves_exposure_even_if_leverage_is_unavailable(self):
        lev = {"type": "isolated", "value": 5, "rawUsd": "16"}
        row = {"coin": "SOL", "szi": "-2", "positionValue": "200", "leverage": lev}
        raw = {"time": now_ms(), "marginSummary": {}, "assetPositions": [{"type": "oneWay", "position": row}]}
        self.assertEqual(parse_state(raw, "").get("SOL").leverage, Leverage("isolated", 5))
        for bad in [None, {}, {"type": "unknown", "value": 3}, {"type": "cross", "value": True},
                    {"type": "isolated", "value": 0}, {"type": "cross", "value": "5"}]:
            self.assertIsNone(parse_leverage(bad))
            row["leverage"] = bad
            pos = parse_state(raw, "").get("SOL")
            self.assertIsNone(pos.leverage)
            self.assertEqual((pos.size, pos.value), (-2, 200))

    def test_unapproved_agent_blocked(self):
        self.gateway.prepare()
        with self.assertRaises(Unsafe):
            self.gateway.authorize(Account.create().key.hex())
        self.assertFalse(self.received)
        self.assertIsNone(self.gateway.exchange)

    def test_resting_orders_block_trade(self):
        self.orders = [{"coin": "SOL"}]
        with self.assertRaises(Unsafe):
            self.gateway.recheck("SOL")
        self.assertFalse(self.received)

    def test_local_instance_lock(self):
        with tempfile.TemporaryDirectory() as root, patch.object(Path, "home", return_value=Path(root)):
            with session_lock(self.cfg):
                with self.assertRaises(Unsafe), session_lock(self.cfg):
                    pass
            with session_lock(self.cfg):
                pass

    def test_sdk_trigger_payload_recheck_and_cancel_scope(self):
        from hedge.mirror import Trigger
        api = self.gateway
        api.prepare()
        api.authorize(self.agent.key.hex())
        cloid = "0x" + "bc" * 16
        api.place_trigger("SOL", Trigger("tp", Decimal("92.125"), Decimal("2.02"), True), cloid)
        order, = self.received[0]["action"]["orders"]
        self.assertEqual(order["t"], {"trigger": {"triggerPx": "92.125", "isMarket": True, "tpsl": "tp"}})
        self.assertEqual((order["r"], order["b"], order["s"], order["c"]), (True, True, "2.02", cloid))
        self.orders = [{"coin": "SOL", "oid": 44}]
        api.mirror_ids.add(("SOL", 44))
        api.recheck("SOL")
        self.orders.append({"coin": "SOL", "oid": 45})
        with self.assertRaises(Unsafe):
            api.recheck("SOL")
        with self.assertRaises(Unsafe):
            api.cancel_trigger("SOL", 45)
        api.cancel_trigger("SOL", 44)
        self.assertEqual(self.received[-1]["action"]["cancels"], [{"a": 1, "o": 44}])

    def test_source_trigger_read_is_scoped_and_fails_closed(self):
        with patch.object(self.gateway, "info", return_value=[]) as read:
            self.assertEqual(self.gateway.source_triggers("xyz"), [])
            read.assert_called_once_with("frontendOpenOrders", user=self.cfg.source, dex="xyz")
        for reply in (None, [{"coin": "SOL"}], [{"coin": "SOL", "isTrigger": True}]):
            with patch.object(self.gateway, "info", return_value=reply), self.assertRaises(Unsafe):
                self.gateway.source_triggers("")

    def test_account_error_identifies_network_and_field_before_authorization(self):
        for roles, message in [
            (["missing"], "SOURCE_ADDRESS.*testnet.*missing"),
            (["user", "missing"], "HEDGE_ADDRESS.*testnet.*missing"),
            (["agent"], "SOURCE_ADDRESS.*API-агент"),
        ]:
            with patch.object(self.gateway, "info", side_effect=[{"role": r} for r in roles]):
                with self.assertRaisesRegex(Unsafe, message):
                    self.gateway.prepare()
            self.assertIsNone(self.gateway.exchange)
            self.assertFalse(self.received)

    def test_preexisting_fixed_protection_is_not_a_blocking_order(self):
        api = self.gateway
        api.outside_positions = {"SOL": (Decimal("-1.62"), now_ms())}
        fixed = dict(coin="SOL", oid=4, side="B", isTrigger=True, isPositionTpsl=False,
                     reduceOnly=True, orderType="Stop Market", sz="1.62", timestamp=1)
        original = api.info
        def read(name, **params):
            if name == "frontendOpenOrders":
                return self.orders
            return original(name, **params)
        with patch.object(api, "info", side_effect=read):
            self.orders = [fixed, fixed | {"oid": 5, "orderType": "Take Profit Market"}]
            api.recheck("SOL")
            for change in [dict(reduceOnly=False), dict(side="A"), dict(isPositionTpsl=True),
                           dict(sz="2"), dict(timestamp=now_ms()+10000)]:
                self.orders = [fixed | change]
                with self.assertRaises(Unsafe):
                    api.recheck("SOL")
            with self.assertRaises(Unsafe):
                api.cancel_trigger("SOL", 4)
