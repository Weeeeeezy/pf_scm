"""Network journal and trading results together on an isolated SQLite database."""
from dataclasses import replace
from decimal import Decimal as D
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from analytics import calculator, database, expenses, sync
from analytics.config import CallReward
from analytics.expenses import core, storage
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


END = BASE + 100_000
B, A, EXCLUDED = CFG.wallets[:3]
A = replace(A, solana="A" * 32)
SOL_KEY = CFG.network, "solana", A.solana
EVM_KEY = CFG.network, "evm", A.address


def send(t, sender, target, amount, fee="0", **extra):
    return dict(time=BASE+t, hash=f"send-{t}", delta=dict(type="send", user=sender, destination=target,
                token="USDC", amount=amount, fee=fee, **extra))


def withdraw(t, fee):
    return dict(time=BASE+t, hash=f"withdraw-{t}", delta=dict(type="withdraw", usdc="50", fee=fee))


class ExpenseReportTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = replace(CFG, wallets=(B, A, replace(EXCLUDED, network_expenses=False)), expenses_from=BASE,
                           call_leader=A.name, call_rewards=(CallReward(A.name, "SOL", BASE+10, (D("1.25"),)),))
        self.api.now = END
        self.api.fill(A.name, 10, 1, 100, ".10")
        self.api.fund(A.name, 20, 1, ".05")
        self.api.fill(A.name, 30, -1, 105, ".20")
        self.book, _ = sync.sync(self.path, self.cfg, self.api)
        with database.connect(self.path) as db:
            for wallet in (B, A):
                for chain in ("core", "evm"):
                    storage.check(db, CFG.network, chain, wallet.address, BASE, END)
            storage.check(db, *SOL_KEY, BASE, END)

    def collect(self, wallet, *items):
        api = SimpleNamespace(url="/info", _public=Mock(return_value=list(items)))
        with database.connect(self.path) as db:
            core.collect(db, self.cfg, api, wallet.address, END)
        api._public.assert_called_once_with("/info", "userNonFundingLedgerUpdates", user=wallet.address,
                                            startTime=BASE, endTime=END)

    def solana(self, tx, t, usdc="-100", vault="100", **overrides):
        data = dict(primary=True, destination=A.address, usdc=usdc, vault=vault, gas="0")
        with database.connect(self.path) as db:
            storage.put(db, *SOL_KEY, tx, BASE+t, {**data, **overrides})

    def report(self, **filters):
        report = calculator.report(self.book, **filters)
        with database.connect(self.path) as db:
            expenses.attach(db, self.cfg, report, **filters)
        return report

    def test_activation_is_part_of_bridge_difference_and_trade_pnl_stays_separate(self):
        deposit = send(2_000, core.PUMP, A.address, "98.75", fee="1")
        internal = send(3_000, A.address, B.address, "10", fee=".11")
        ordinary = send(4_000, "0x" + "f"*40, A.address, "200", fee="1")
        self.collect(A, deposit, internal, ordinary, withdraw(5_000, ".20"))
        self.collect(B, internal)
        self.solana("deposit", 1_000)
        report = self.report()
        self.assertEqual(report["all"]["net"], D("4.75"))
        self.assertEqual(report["rewards"]["netWithRewardsUsd"], D("6"))
        costs = report["expenses"]
        self.assertFalse(costs["partial"])
        self.assertEqual((costs["bridge"], costs["activation"]), (D("1.25"), 1))
        self.assertEqual((costs["transfer"], costs["withdraw"]), (D(".11"), D(".20")))
        self.assertEqual([(r["name"], r["kind"]) for r in costs["rows"]],
                         [("A", "withdraw"), ("A", "transfer"), ("A", "bridge")])
        self.assertEqual(costs["total"], D("1.56"))
        self.assertEqual(costs["totalFees"], D("1.86"))
        self.assertEqual(costs["totalCosts"], D("1.81"))
        self.assertEqual(costs["net"], D("3.19"))
        self.assertEqual(costs["netWithRewardsUsd"], D("4.44"))
        self.assertEqual(costs["costPer1000"], -D("3190") / 205)

    def test_match_before_filtering_dates_and_do_not_assign_network_costs_to_a_ticker(self):
        self.collect(A, send(1_000, A.address, core.PUMP, "80", fee=".03"))
        self.solana("payout", 3_000, "79.80", "-80", destination=None)
        self.collect(B, withdraw(2_000, ".70"))
        self.collect(EXCLUDED, withdraw(1_500, "20"))
        costs = self.report()["expenses"]
        self.assertEqual(costs["skipped"], [EXCLUDED.name])
        self.assertEqual(costs["total"], D(".93"))
        self.assertEqual(self.report(source=A.name)["expenses"]["total"], D(".23"))
        window = self.report(since=BASE+1_000, until=BASE+2_000)["expenses"]
        self.assertEqual((window["bridge"], window["transfer"], window["activation"]), (D(".20"), D(".03"), 0))
        self.assertEqual((window["matched"], window["pending"]), (1, 0))
        self.assertIsNone(window["costPer1000"])
        self.assertNotIn("expenses", self.report(coin="SOL"))
        self.cfg = replace(self.cfg, expenses_from=None)
        self.assertNotIn("expenses", self.report())

    def test_ambiguous_either_way_never_picks_the_nearest_transfer(self):
        self.collect(A, send(2_000, core.PUMP, A.address, "99", fee="1"),
                     send(3_000, core.PUMP, A.address, "99", fee="1"),
                     send(60_000, core.PUMP, A.address, "99", fee="1"))
        self.solana("shared", 1_000)
        self.solana("near", 59_999)
        self.solana("further", 58_000)
        costs = self.report()["expenses"]
        self.assertTrue(costs["partial"])
        self.assertEqual((costs["matched"], costs["pending"]), (0, 3))
        self.assertEqual((costs["total"], costs["activation"]), (0, 0))
        self.assertTrue(all(r["usdc"] is None for r in costs["rows"]))

    def test_equal_deposits_fourteen_seconds_apart_get_distinct_receipts(self):
        self.collect(A, send(2_000, core.PUMP, A.address, "10"), send(16_000, core.PUMP, A.address, "10"))
        for sig, t in (("first", 1_000), ("second", 15_000)):
            self.solana(sig, t, "-10", "10")
        costs = self.report()["expenses"]
        self.assertEqual((costs["matched"], costs["pending"], costs["bridge"]), (2, 0, 0))

    def test_unrelated_receipts_are_ignored_and_a_late_confirmation_resolves_the_charge(self):
        self.collect(A, send(40_000, core.PUMP, A.address, "99", fee="1"))
        self.solana("stale", 1)
        self.solana("another-account", 39_000, destination=B.address)
        self.solana("unrelated", 39_001, primary=False)
        self.solana("wrong-vault", 39_002, vault="101")
        self.solana("wrong-amount", 39_003, "-200", "200")
        self.assertEqual(self.report()["expenses"]["pending"], 1)
        self.solana("confirmed", 38_000)
        costs = self.report()["expenses"]
        self.assertEqual((costs["matched"], costs["pending"], costs["total"]), (1, 0, 1))
        self.assertEqual(costs["rows"][0]["signature"], "confirmed")

    def test_missing_sol_quote_remains_pending_then_converts_once_and_survives_reload(self):
        self.solana("sponsored", 100, primary=False)
        self.solana("paid", 200, primary=False, gas="0.000005")
        api = SimpleNamespace(tls=object())
        with database.connect(self.path) as db, patch.object(expenses.network_prices, "price") as price:
            storage.put(db, *EVM_KEY, "evm-fee", BASE+300, dict(gas=D(".000001"), price=D("70")))
            price.side_effect = [None, D("62.50")]
            expenses._rates(db, self.cfg, SOL_KEY, api, Event())
            missing = self.report()["expenses"]
            self.assertEqual((missing["gas"], missing["pending"]), (D(".000070"), 1))
            self.assertEqual(missing["rows"][1]["amount"], D(".000005"))
            self.assertIsNone(missing["rows"][1]["usdc"])
            expenses._rates(db, self.cfg, SOL_KEY, api, Event())
            expenses._rates(db, self.cfg, SOL_KEY, api, Event())
            self.assertEqual(price.call_count, 2)
            price.assert_called_with("SOL", BASE+200, api.tls)
        self.solana("paid", 200, primary=False, gas="0.000005")
        costs = self.report()["expenses"]
        self.assertEqual((costs["gas"], costs["pending"]), (D(".0003825"), 0))
        self.assertEqual(len(costs["rows"]), 2)

    def test_replay_preserves_distinct_nonces_and_charges_each_sender_only_once(self):
        items = [send(1_000, A.address, B.address, "10", fee=".01", nonce=i) for i in (0, 1)]
        self.collect(A, *items)
        first = self.report()["expenses"]
        database.initialize(self.path)
        self.collect(A, *items)
        self.assertEqual(self.report()["expenses"], first)
        self.assertEqual((len(first["rows"]), first["total"]), (2, D(".02")))

    def test_internal_transfer_and_unconfirmed_native_fee_are_distinct(self):
        internal = dict(time=BASE+1, hash="internal", delta=dict(type="internalTransfer",
            user=A.address, destination=B.address, usdc="100", fee=".12"))
        self.collect(A, internal, send(2, A.address, B.address, "20", fee=".01", feeToken="HYPE"))
        self.collect(B, internal)
        costs = self.report()["expenses"]
        self.assertEqual((costs["transfer"], costs["total"], costs["pending"]), (D(".12"), D(".12"), 1))
        unpriced = costs["rows"][0]
        self.assertEqual((unpriced["symbol"], unpriced["amount"], unpriced["usdc"]), ("HYPE", D(".01"), None))
        with self.assertRaises(ValueError):
            core.parse(send(1, A.address, B.address, "10", nativeTokenFee=".1"), A.address)

    def test_full_page_replays_last_timestamp_without_losing_or_doubling_fees(self):
        first = [dict(time=BASE+t, delta=dict(type="deposit")) for t in range(499)]
        first.append(withdraw(500, ".01"))
        api = SimpleNamespace(url="/info", _public=Mock(side_effect=[first, [first[-1], withdraw(501, ".02")]]))
        with database.connect(self.path) as db:
            core.collect(db, self.cfg, api, A.address, END)
        self.assertEqual([call.kwargs["startTime"] for call in api._public.call_args_list], [BASE, BASE+500])
        self.assertEqual(self.report()["expenses"]["withdraw"], D(".03"))

    def test_warning_keeps_last_successful_cursor_and_unknown_pnl_stays_unknown(self):
        self.book["gaps"] = [(A.name, "SOL")]
        with database.connect(self.path) as db:
            storage.check(db, *SOL_KEY, BASE, END+1_000_000, warning="RPC")
            self.assertEqual(storage.cursor(db, *SOL_KEY, BASE), BASE)
            costs = self.report()["expenses"]
            self.assertTrue(costs["partial"])
            for field in ("net", "netWithRewardsUsd", "costPer1000"):
                self.assertIsNone(costs[field])
            storage.check(db, *SOL_KEY, BASE, END+1_000_000)
            self.assertEqual(storage.cursor(db, *SOL_KEY, BASE), END+100_000)
            self.assertEqual(storage.cursor(db, *SOL_KEY, BASE-1), BASE-1)
        self.assertFalse(self.report()["expenses"]["partial"])
        self.book["asof"] = END + 900_001
        self.assertTrue(self.report()["expenses"]["partial"])
