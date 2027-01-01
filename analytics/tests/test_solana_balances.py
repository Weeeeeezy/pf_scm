"""Offline confirmed token-account responses. No RPC, transaction history or trading activity."""
from dataclasses import replace
from decimal import Decimal as D
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from analytics import database, live, solana_balances as balances
from analytics.expenses import solana
from analytics.runtime import Runtime
from analytics.tests.fixtures import CFG, SyncTestCase


OWNER, SECOND = "A" * 44, "B" * 44
CONFIG = replace(CFG, wallets=(
    replace(CFG.wallets[0], solana=OWNER, network_expenses=False),
    replace(CFG.wallets[1], solana=SECOND), *CFG.wallets[2:],
))


def account(amount="1000000", key="C" * 44, owner=OWNER, mint=solana.USDC, decimals=6, state="initialized"):
    info = dict(owner=owner, mint=mint, state=state,
                tokenAmount=dict(amount=amount, decimals=decimals, uiAmount=123.456))
    data = dict(program="spl-token", parsed=dict(type="account", info=info))
    return dict(pubkey=key, account=dict(owner=balances.TOKEN_PROGRAM, executable=False, data=data))


def response(*rows, slot=100):
    return dict(context=dict(slot=slot), value=list(rows))


class TokenAccounts(TestCase):
    def test_confirmed_usdc_including_secondary_accounts_uses_exact_raw_units(self):
        rpc = Mock(return_value=response(account("9007199254740993"),
                                         account("9", key="D" * 44, state="frozen")))
        self.assertEqual(balances.read_balance(rpc, OWNER), (100, D("9007199254.741002")))
        rpc.assert_called_once_with("getTokenAccountsByOwner", [
            OWNER, {"mint": solana.USDC}, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        self.assertEqual(balances.read_balance(Mock(return_value=response()), OWNER), (100, D(0)))

    def test_missing_result_duplicate_or_invalid_row_rejects_the_entire_snapshot(self):
        wrong_program = account()
        wrong_program["account"]["owner"] = "D" * 44
        wrong_type = account()
        wrong_type["account"]["data"]["parsed"]["type"] = "mint"
        invalid = [None, {}, dict(value=[]), dict(context=dict(slot=3), value=None),
                   response(slot=0), response(slot=True), response(account(), account()),
                   response(account(), {}), response(wrong_program), response(wrong_type),
                   response(account(key="")), response(account(owner=SECOND)), response(account(mint=SECOND)),
                   response(account(decimals=9)), response(account(decimals=6.0)), response(account(state="unknown"))]
        invalid.extend(response(account(value)) for value in
                       [None, 0, False, "", "1.5", "1e6", "-1", "NaN", str(2**64)])
        for result in invalid:
            with self.subTest(result=result), self.assertRaises(ValueError):
                balances.read_balance(Mock(return_value=result), OWNER)

    def test_error_or_replay_preserves_the_last_value_and_time_until_a_newer_slot(self):
        feed = balances.SolanaBalances(CONFIG)
        rpc = Mock(side_effect=[TimeoutError(), response(account()), response(account(), slot=101),
                                response(account("2"), slot=100), response(account("2"), slot=101),
                                TimeoutError(), response(slot=102), response(account(mint=SECOND), slot=103)])
        with patch("analytics.solana_balances.time", return_value=123) as clock, \
                patch("analytics.solana_balances.monotonic", return_value=5), \
                self.assertLogs("uvicorn.error", level="WARNING"):
            feed._refresh(rpc, OWNER)
            self.assertEqual(feed.current(OWNER, 5), dict(solanaAddress=OWNER, solanaBalance=None,
                                                         solanaTime=None, solanaFresh=False))
            feed._refresh(rpc, OWNER)
            feed._refresh(rpc, OWNER)
            self.assertEqual(feed.current(OWNER, 5)["solanaBalance"], D("1"))
            self.assertTrue(feed.current(OWNER, 5)["solanaFresh"])
            self.assertFalse(feed.current(OWNER, 5 + balances.MAX_AGE)["solanaFresh"])
            clock.return_value = 456
            for _ in range(3):
                feed._refresh(rpc, OWNER)
                self.assertEqual(feed.current(OWNER, 5), dict(solanaAddress=OWNER, solanaBalance=D("1"),
                                                             solanaTime=123000, solanaFresh=False))
            feed._refresh(rpc, OWNER)
            self.assertEqual(feed.current(OWNER, 5)["solanaBalance"], D(0))
            self.assertTrue(feed.current(OWNER, 5)["solanaFresh"])
            feed._refresh(rpc, OWNER)
            self.assertEqual(feed.current(OWNER, 5), dict(solanaAddress=OWNER, solanaBalance=D(0),
                                                         solanaTime=456000, solanaFresh=False))

    def test_poll_spreads_requests_reuses_rpc_continues_after_failure_and_closes(self):
        feed = balances.SolanaBalances(CONFIG)
        stop, api = Event(), Mock()
        with patch("analytics.solana_balances.solana.RPC") as rpc, \
                patch("analytics.solana_balances.monotonic", return_value=50), \
                patch.object(stop, "wait", side_effect=[False, True]) as wait, \
                self.assertLogs("uvicorn.error", level="WARNING"):
            rpc.return_value.side_effect = [TimeoutError(), response(account("125", owner=SECOND))]
            feed.poll(api, stop)
            rpc.assert_called_once_with(api.tls, stop)
            rpc.return_value.close.assert_called_once_with()
            self.assertEqual([item.args[1][0] for item in rpc.return_value.call_args_list], [OWNER, SECOND])
            self.assertEqual(wait.call_args_list, [call(balances.POLL_INTERVAL / 2)] * 2)
            self.assertFalse(feed.current(OWNER, 50)["solanaFresh"])
            self.assertEqual(feed.current(SECOND, 50)["solanaBalance"], D("0.000125"))

    def test_no_mainnet_rpc_for_testnet_missing_addresses_or_stopped_feed(self):
        with patch("analytics.solana_balances.solana.RPC") as rpc:
            for cfg in (replace(CONFIG, network="testnet"), CFG):
                feed = balances.SolanaBalances(cfg)
                feed.poll(Mock(), Event())
                self.assertIsNone(feed.current(OWNER, 1)["solanaAddress"])
            stop = Event()
            stop.set()
            balances.SolanaBalances(CONFIG).poll(Mock(), stop)
            rpc.assert_not_called()


class SolanaMonitor(SyncTestCase):
    def test_balances_are_independent_of_collateral_expenses_and_position_freshness(self):
        monitor = live.Monitor(self.path, CONFIG, Event())
        monitor.balances["B"] = live.Balance("unifiedAccount", D("51.5"))
        monitor.solana._refresh(Mock(return_value=response(account("12345"))), OWNER)
        current = monitor.current()
        rows = {r["name"]: r for r in current["accounts"]}
        self.assertEqual(rows["B"]["balance"], D("51.5"))
        self.assertEqual(rows["B"]["solanaBalance"], D("0.012345"))
        self.assertTrue(rows["B"]["solanaFresh"])
        self.assertFalse(current["fresh"])
        self.assertEqual(rows["A"]["solanaAddress"], SECOND)
        self.assertIsNone(rows["A"]["solanaBalance"])
        self.assertIsNone(rows["A1"]["solanaAddress"])
        self.assertFalse(rows["A1"]["solanaFresh"])
        self.assertFalse(monitor.drain())
        with database.connect(self.path) as db:
            self.assertIsNone(database.report_time(db, CONFIG))
        restart = live.Monitor(self.path, CONFIG, Event())
        self.assertIsNone(restart.current()["accounts"][0]["solanaBalance"])

    def test_runtime_uses_a_separate_thread_only_online_with_mainnet_owners(self):
        for cfg, offline, enabled in ((CONFIG, False, True), (CONFIG, True, False),
                                      (CFG, False, False), (replace(CONFIG, network="testnet"), False, False)):
            runtime = Runtime(self.path, cfg, offline=offline, stream=False)
            with patch("analytics.runtime.collector.PublicAPI") as api, patch("analytics.runtime.threading.Thread") as thread:
                thread.return_value.is_alive.return_value = False
                with runtime.running():
                    targets = [item.kwargs for item in thread.call_args_list
                               if item.kwargs["target"] == runtime.monitor.solana.poll]
                    expected = [dict(target=runtime.monitor.solana.poll, args=(api.return_value, runtime.stop),
                                     daemon=True)] if enabled else []
                    self.assertEqual(targets, expected)
            if enabled:
                self.assertTrue(runtime.stop.is_set())
