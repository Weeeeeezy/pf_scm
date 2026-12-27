import unittest
from decimal import Decimal as D

from hedge.config import Config
from hedge.hyper import fresh, parse_book, parse_state, read_markets, signing_route
from hedge.logic import Book, Position, Unsafe, adjustment, limit_price, number, plan


def pos(size):
    return Position(D(size), abs(D(size)) * 100)


def order(source, hedge, decimals=2, bid="99.99", ask="100.01"):
    return plan("SOL", decimals, pos(source), pos(hedge), Book(0, D(bid), D(ask)), D(hedge))


class LogicTests(unittest.TestCase):
    def test_net_target_and_no_order(self):
        self.assertEqual(order("1.2", 0).change, D("-1.2"))
        self.assertEqual(order("-1.2", "0.5").change, D("0.7"))
        self.assertIsNone(order("-1.2", "1.2"))
        self.assertIsNone(order(0, 0))

    def test_all_integer_positions_converge_and_never_cross_zero(self):
        for source in range(-15, 16):
            for hedge in range(-15, 16):
                first = adjustment(D(source), D(hedge), D(hedge))
                after = hedge + first
                self.assertGreaterEqual(after * hedge, 0)
                self.assertLessEqual(abs(after + source), abs(hedge + source))
                self.assertEqual(after + adjustment(D(source), after, after), -source)

    def test_signed_baselines_converge_without_crossing_zero_in_one_order(self):
        for base in range(-5, 6):
            for source in range(-7, 8):
                for current in range(-7, 8):
                    first = current + adjustment(source, current, current - base)
                    self.assertGreaterEqual(current * first, 0)
                    final = first + adjustment(source, first, first - base)
                    self.assertEqual(final, base - source)
                    back = final + adjustment(0, final, final - base)
                    self.assertEqual(back + adjustment(0, back, back - base), base)

    def test_reductions_reversal_and_small_exit(self):
        self.assertTrue(order(1, -2).reduce_only)
        self.assertTrue(order(0, "0.01").reduce_only)
        self.assertEqual(order(3, 2).change, -2)
        self.assertTrue(order(-2, -3).reduce_only)
        self.assertFalse(order(1, 0).reduce_only)

    def test_bounds_and_lot(self):
        with self.assertRaisesRegex(Unsafe, "шага|шагу"):
            order("1.001", 0)
        with self.assertRaisesRegex(Unsafe, "минимума"):
            order("0.05", 0)
        self.assertEqual(order(20000, 0).change, -20000)

    def test_no_percentage_band_on_either_side_or_on_exit(self):
        self.assertEqual(order(1, 0, bid="80", ask="120").price, D("80"))
        self.assertEqual(order(-1, 0, bid="140", ask="141").price, D("141"))
        self.assertEqual(order(0, -2, bid="180", ask="181").price, D("181"))
        self.assertEqual(order(0, 2, bid="64", ask="65").price, D("64"))
        self.assertEqual(order(-2, 0, bid="140", ask="141").change, 2)

    def test_price_reaches_the_required_depth_and_no_further(self):
        raw = {"coin": "SOL", "time": 1, "levels": [
            [{"px": "99", "sz": "0.25"}, {"px": "89", "sz": "1"}, {"px": "75", "sz": "0.1"}],
            [{"px": "101", "sz": "0.3"}, {"px": "111", "sz": "1"}, {"px": "150", "sz": "0.1"}],
        ]}
        book = parse_book(raw, "SOL")
        for size, price in [("0.25", 99), ("1.25", 89), ("2", 75),
                            ("-0.3", 101), ("-1.3", 111), ("-2", 150)]:
            planned = plan("SOL", 2, pos(size), pos(0), book, D(0))
            self.assertEqual(planned.price, price)
            self.assertEqual(planned.change, -D(size))

    def test_malformed_depth_is_rejected(self):
        ask = [{"px": "100", "sz": "3"}]
        for bids in ([], [{"px": "90"}], [{"px":"89","sz":"0"}], [{"px":"101","sz":"1"}],
                     [{"px":"90","sz":"2"},{"px":"91","sz":"1"}]):
            with self.assertRaises(Unsafe):
                parse_book({"coin":"SOL", "time":1, "levels":[bids,ask]}, "SOL")

    def test_price_constraints(self):
        for raw, decimals, down, up in [
            ("0.00312399", 0, "0.003123", "0.003124"),
            ("1234.5678", 2, "1234.5", "1234.6"),
            ("99999.99", 5, "99999", "100000"),
            ("123456.9", 5, "123456", "123457"),
            ("0.100001", 4, "0.10", "0.11"),
        ]:
            self.assertEqual(limit_price(D(raw), decimals, True), D(up))
            self.assertEqual(limit_price(D(raw), decimals, False), D(down))

    def test_bad_account_data_is_not_flat(self):
        data = {"time": 1000, "marginSummary": {}, "assetPositions": []}
        self.assertEqual(parse_state(data, "").positions, {})
        with self.assertRaises(Unsafe):
            parse_state({"time": 1000}, "")
        row = {"type": "oneWay", "position": {"coin": "xyz:XYZ100", "szi": "-2", "positionValue": "250.0"}}
        data["assetPositions"] = [row]
        self.assertEqual(parse_state(data, "xyz").get("xyz:XYZ100").size, -2)
        with self.assertRaises(Unsafe):
            parse_state(data, "")
        data["assetPositions"].append(row)
        with self.assertRaises(Unsafe):
            parse_state(data, "xyz")
        for bad in ("NaN", "inf", "RUB", None, False, [], 1.1):
            with self.assertRaises(Unsafe):
                number(bad)

    def test_timestamps(self):
        fresh(9999, 10000, 9999)
        for stamp in [0, None, 12000, 9998]:
            with self.assertRaises(Unsafe):
                fresh(stamp, 10000, 9999)

    def test_separate_accounts_config(self):
        data = dict(source="0x" + "aa"*20, hedge="0x" + "bb"*20, network="testnet",
                    coins=[])
        self.assertEqual(Config.parse(data | {"max_total_usd": "100"}), Config.parse(data))
        for old_value in (0, 10, 500):
            self.assertEqual(Config.parse(data | {"slippage_bps": old_value}), Config.parse(data))
        for invalid in [dict(source="solanaaddress"), dict(hedge="0x" + "AA"*20),
                        dict(network="other"),
                        dict(coins="SOL"), dict(key="n/a")]:
            with self.assertRaises(Unsafe):
                Config.parse(data | invalid)

    def test_signing_role_and_subaccount(self):
        owner = "0x" + "11"*20
        sub = "0x" + "22"*20
        agent = {"role": "agent", "data": {"user": owner}}
        self.assertEqual(signing_route(owner, {"role": "user"}, agent), (owner, None))
        self.assertEqual(signing_route(sub, {"role": "subAccount", "data": {"master": owner}}, agent), (owner, sub))
        for role in [agent, {"role": "user"}, {"role": "missing"}]:
            with self.assertRaises(Unsafe):
                signing_route(sub, {"role": "user"}, role)

    def test_filter_and_delisting(self):
        meta = [{"universe": [{"name": "SOL", "szDecimals": 2}, {"name": "OLD", "isDelisted": True}]},
                {"universe": [{"name": "xyz:XYZ100", "szDecimals": 3}]}]
        self.assertEqual(read_markets(meta, ()), {"SOL": 2, "xyz:XYZ100": 3})
        self.assertEqual(read_markets(meta, ("SOL",)), {"SOL": 2})
        with self.assertRaises(Unsafe):
            read_markets(meta, ("OLD",))
