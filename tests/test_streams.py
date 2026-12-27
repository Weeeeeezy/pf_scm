import unittest
from unittest.mock import Mock, patch

from eth_account import Account
from hyperliquid.api import API

from hedge.config import Config
from hedge.engine import Engine
from hedge.hyper import AccountStreams, Gateway, now_ms
from hedge.logic import Unsafe


class StreamsTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config("0x" + "10"*20, "0x" + "20"*20, "testnet", ())
        self.api = Gateway(self.cfg)
        self.addCleanup(self.api.close)
        self.dexes = [""] + [f"d{i}" for i in range(1, 225)]
        self.api.dexes = self.dexes
        self.api.markets = {"SOL": 2, "d1:XYZ": 3}
        self.streams = self.api.streams = AccountStreams(self.cfg, self.dexes)
        self.api.listen = Mock()
        self.api.info = Mock(side_effect=AssertionError("Unexpected REST call"))

    def frame(self, user, age=0):
        stamp = now_ms() - age
        rows = [[d, {"time": stamp, "assetPositions": [], "marginSummary": {}}] for d in self.dexes]
        return {"user": user, "clearinghouseStates": rows}

    def both(self):
        for user in self.streams.users:
            self.streams.receive(self.frame(user))

    def test_all_225_venues_two_frames_preserve_old_positions(self):
        a = self.frame(self.cfg.source)
        a["clearinghouseStates"][1][1]["assetPositions"] = [
            {"type": "oneWay", "position": {"coin": "d1:XYZ", "szi": "2", "positionValue": "50"}}]
        self.streams.receive(a)
        b = self.frame(self.cfg.hedge)
        b["clearinghouseStates"] = dict(b["clearinghouseStates"])
        self.streams.receive(b)
        engine = Engine(self.api, live=True)
        with self.assertLogs("hedge", level="INFO"):
            engine.start()
            engine.poll(self.dexes)
        self.assertTrue(engine.ready)
        self.assertEqual(len(engine.last), 225)
        self.assertEqual(engine.tracks["d1:XYZ"].old_source, 2)
        self.api.info.assert_not_called()

    def test_incomplete_duplicate_wrong_account_or_stale_frames(self):
        self.streams.receive(self.frame(self.cfg.source))
        for action in ("missing", "duplicate", "unknown", "stale"):
            b = self.frame(self.cfg.hedge)
            rows = b["clearinghouseStates"]
            if action == "missing":
                rows.pop()
            elif action == "duplicate":
                rows.append(rows[1])
            elif action == "unknown":
                b["user"] = "0x" + "30"*20
            else:
                rows[-1][1]["time"] -= 6000
            with self.assertRaises(Unsafe):
                self.streams.receive(b)
            with self.assertRaises(Unsafe):
                self.streams.pairs(self.dexes, timeout=0)

    def test_disconnect_cannot_mix_sessions_or_reuse_old_data(self):
        self.both()
        self.streams.clear()
        self.streams.receive(self.frame(self.cfg.source))
        with self.assertRaises(Unsafe):
            self.streams.pairs(self.dexes, timeout=0)
        self.streams.receive(self.frame(self.cfg.hedge, age=3000))
        with self.assertRaises(Unsafe):
            self.streams.pairs(self.dexes, timeout=0)
        self.both()
        with patch("hedge.hyper.now_ms", return_value=now_ms()+6000), self.assertRaises(Unsafe):
            self.streams.pairs(self.dexes, timeout=0)

    def test_fill_ahead_of_batch_only_defers_one_venue(self):
        self.both()
        engine = Engine(self.api, live=True)
        with self.assertLogs("hedge", level="INFO"):
            engine.start()
            engine.due = dict.fromkeys(self.dexes, 123)
            engine.after["d1"][0] += 100
            engine.poll(self.dexes)
        self.assertEqual([d for d in engine.due if engine.due[d] == 0], ["d1"])
        self.assertEqual(self.api.info.call_count, 0)

    def test_fast_poll_and_preflight_read_rest_even_while_stream_is_active(self):
        self.both()
        def response(name, **args):
            if name == "openOrders":
                return []
            self.assertEqual(name, "clearinghouseState")
            return {"time": now_ms(), "assetPositions": [], "marginSummary": {}}
        self.api.info.side_effect = response
        self.api.pairs([""])
        self.api.recheck("d1:XYZ")
        self.assertEqual(self.api.info.call_count, 5)
        self.assertEqual({c.kwargs["user"] for c in self.api.info.call_args_list}, set(self.streams.users))

    def test_wide_sdk_handles_inactive_slots_and_checks_names(self):
        agent = Account.create()
        venues = [None, {"name": "inactive"}] + [{"name": f"d{i}"} for i in range(1, 6)]
        metas = [{"universe": [{"name": "SOL", "szDecimals": 2}]}, {"universe": []}]
        for i in range(1, 6):
            metas.append({"universe": [
                {"name": f"d{i}:OLD", "szDecimals": 3, "isDelisted": True},
                {"name": f"d{i}:XYZ", "szDecimals": 3}]})

        def query(name, **kw):
            if name == "userRole":
                if kw["user"] == agent.address:
                    return {"role": "agent", "data": {"user": self.cfg.hedge}}
                return {"role": "user"}
            return {"perpDexs": venues, "allPerpMetas": metas}[name]

        self.api.info.side_effect = query
        with patch.object(API, "post", side_effect=AssertionError("Unexpected SDK request")), \
                self.assertLogs("hedge", level="INFO"):
            self.api.prepare()
            self.api.authorize(agent.key.hex())
            self.assertEqual(self.api.exchange.info.name_to_asset("d1:XYZ"), 120001)
            self.assertEqual(self.api.exchange.info.name_to_asset("d5:XYZ"), 160001)
            venues[2], venues[3] = venues[3], venues[2]
            with self.assertRaises(Unsafe):
                self.api.load_builder_markets(self.api.exchange.info)

    def test_one_late_account_frame_does_not_drop_next_fill(self):
        import json
        fill = {"coin": "SOL", "time": now_ms(), "tid": 123, "side": "B",
                "startPosition": "0", "sz": "1", "px": "60"}
        late = {"channel": "allDexsClearinghouseState", "data": self.frame(self.cfg.source, 5500)}
        trade = {"channel": "userFills", "data": {"user": self.cfg.source, "fills": [fill]}}
        packets = iter((late, trade))

        def receive(timeout):
            packet = next(packets)
            if packet is trade:
                self.api.stop.set()
            return json.dumps(packet)

        with (patch("hedge.hyper.connect") as connect,
              patch.object(self.api.stop, "wait", side_effect=lambda _: self.api.stop.set())):
            connect.return_value.__enter__.return_value.recv.side_effect = receive
            self.api._listen()
        self.assertEqual(self.api.events.get_nowait(), (self.cfg.source, [fill], False))
        self.assertFalse(self.streams.frames)
