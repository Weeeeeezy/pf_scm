"""Offline HyperCore and Solana deposit scans against a temporary journal."""
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import Mock, patch

from analytics import database, deposits
from analytics.expenses import storage
from analytics.tests.fixtures import BASE, CFG, SyncTestCase
from analytics.tests.test_deposit_classify import OTHER, send, spl


HEDGE = CFG.wallets[0]
SOURCE = replace(CFG.wallets[1], solana="owner", network_expenses=False)
ARCHIVE = replace(CFG.wallets[2], solana="archived", exclude_from_deposits=True)
CONFIG = replace(CFG, wallets=(HEDGE, SOURCE, ARCHIVE), deposits_from=BASE)
END = BASE + 5_000


class DepositTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.ledger = []
        self.transactions = {}
        self.api = Mock()
        self.api._public.side_effect = lambda *args, user, **kw: self.ledger if user == SOURCE.address else []
        factory = patch("analytics.deposits.solana.RPC")
        self.rpc = factory.start().return_value
        self.addCleanup(factory.stop)
        self.rpc.side_effect = self.solana

    def transfer(self, sig, seconds, sender="sender"):
        tx = spl(sender=sender)
        tx["transaction"]["signatures"] = [sig]
        tx["blockTime"] = BASE // 1000 + seconds
        self.transactions[sig] = tx

    def solana(self, method, params):
        if method == "getTokenAccountsByOwner":
            return dict(value=[dict(pubkey="target-ata")])
        if method == "getSignaturesForAddress":
            # The owner and its token account both reference the same transfers.
            return [dict(signature=sig, blockTime=tx["blockTime"]) for sig, tx in self.transactions.items()]
        self.assertEqual(method, "getTransaction")
        return self.transactions[params[0]]

    def report(self, cfg=CONFIG, end=END):
        with database.connect(self.path) as db:
            return deposits.report(db, cfg, end)

    def test_disabled_has_no_network_or_report(self):
        for cfg in (replace(CONFIG, network="testnet"), replace(CONFIG, deposits_from=None)):
            deposits.refresh(self.path, cfg, self.api, END)
            self.assertIsNone(self.report(cfg))
        self.api._public.assert_not_called()
        self.rpc.assert_not_called()

    def test_repeated_scans_count_each_external_credit_once(self):
        def credit(tx, sender):
            return dict(hash=tx, time=BASE, **send(destination=SOURCE.address, user=sender,
                                                    amount="11.12345678", nonce=7))
        self.ledger = [credit("in", OTHER), credit("in", OTHER), credit("move", HEDGE.address),
                       credit("old", ARCHIVE.address)]
        self.transfer("external", 1)
        self.transfer("internal", 2, ARCHIVE.solana)
        for _ in range(2):
            deposits.refresh(self.path, CONFIG, self.api, END)
            result = self.report()
            self.assertFalse(result["partial"])
            self.assertEqual((result["start"], result["through"]), (BASE, END))
            self.assertEqual((result["amount"], result["count"]), (D("12.12345778"), 2))
            empty, source = result["accounts"]
            self.assertEqual((empty["name"], empty["amount"], empty["count"]), ("B", D(0), 0))
            self.assertEqual(source["rows"], [
                dict(chain="solana", tx="external", time=BASE+1000, sender="sender", amount=D("1.000001")),
                dict(chain="core", tx="in", time=BASE, sender=OTHER, amount=D("11.12345678")),
            ])
        self.assertNotIn(ARCHIVE.address, [c.kwargs["user"] for c in self.api._public.call_args_list])
        fetched = [c.args[1][0] for c in self.rpc.call_args_list if c.args[0] == "getTransaction"]
        self.assertCountEqual(fetched, ["external", "internal"])
        self.assertEqual(self.report(end=BASE)["amount"], D("11.12345678"))
        self.assertEqual(self.report(replace(CONFIG, deposits_from=BASE+1))["amount"], D("1.000001"))

    def test_internal_transfer_moves_principal_once_without_subtracting_fees(self):
        stamp = BASE + 2_000
        move = dict(hash="move", time=stamp, **send(user=HEDGE.address, destination=SOURCE.address,
                                                   amount="500", fee="1", nonce=42))
        credit = dict(hash="in", time=BASE, **send(destination=HEDGE.address, amount="1000"))
        archived = dict(hash="old", time=stamp, **send(user=ARCHIVE.address, destination=SOURCE.address))
        # Both ledgers include the same send. The recipient page also overlaps the next scan.
        history = {HEDGE.address: [credit, move], SOURCE.address: [move, move, archived]}
        self.api._public.side_effect = lambda *args, user, **kw: history[user]
        for _ in range(2):
            deposits.refresh(self.path, CONFIG, self.api, END)
            result = self.report()
            self.assertEqual(result["transfers"], [
                dict(chain="core", tx="move", time=stamp, sender=HEDGE.name, recipient=SOURCE.name,
                     amount=D("500")),
            ])
            self.assertEqual((result["amount"], result["count"]), (D("1000"), 1))
            hedge, source = result["accounts"]
            self.assertEqual((hedge["transferDelta"], source["transferDelta"]), (D("-500"), D("500")))
            self.assertEqual((hedge["amount"], hedge["count"], hedge["netAmount"]), (D("1000"), 1, D("500")))
            self.assertEqual((source["amount"], source["count"], source["rows"]), (D(0), 0, []))
            self.assertEqual(source["netAmount"], D("500"))
            self.assertEqual(sum(a["netAmount"] for a in result["accounts"]), result["amount"])

        before = self.report(end=stamp-1)
        self.assertEqual(before["transfers"], [])
        self.assertEqual([a["netAmount"] for a in before["accounts"]], [D("1000"), D(0)])
        exact = self.report(replace(CONFIG, deposits_from=stamp), end=stamp)
        self.assertEqual([a["netAmount"] for a in exact["accounts"]], [D("-500"), D("500")])
        self.assertEqual(self.report(replace(CONFIG, deposits_from=stamp+1))["transfers"], [])

    def test_solana_internal_transfer_uses_owner_names_and_skips_excluded_wallets(self):
        hedge = replace(HEDGE, solana="sender")
        cfg = replace(CONFIG, wallets=(hedge, SOURCE, ARCHIVE))
        self.transfer("move", 1)
        self.transfer("old", 2, ARCHIVE.solana)
        deposits.refresh(self.path, cfg, self.api, END)
        result = self.report(cfg)
        self.assertEqual(result["transfers"], [
            dict(chain="solana", tx="move", time=BASE+1000, sender=HEDGE.name, recipient=SOURCE.name,
                 amount=D("1.000001")),
        ])
        self.assertEqual((result["amount"], result["count"]), (D(0), 0))
        self.assertEqual([a["netAmount"] for a in result["accounts"]], [D("-1.000001"), D("1.000001")])
        excluded = self.report(replace(cfg, wallets=(hedge, replace(SOURCE, exclude_from_deposits=True), ARCHIVE)))
        self.assertEqual(excluded["transfers"], [])
        self.assertEqual([a["netAmount"] for a in excluded["accounts"]], [D(0)])

    def test_ownership_and_coverage_follow_addresses_not_names(self):
        self.transfer("internal", 1, ARCHIVE.solana)
        deposits.refresh(self.path, CONFIG, self.api, END)
        self.assertEqual(self.report()["amount"], D(0))
        # Removing the owner from the config entirely reclassifies the saved transfer.
        self.assertEqual(self.report(replace(CONFIG, wallets=(HEDGE, SOURCE)))["amount"], D("1.000001"))
        changed = replace(CONFIG, wallets=(HEDGE, replace(SOURCE, solana="another")))
        result = self.report(changed)
        self.assertTrue(result["partial"])
        self.assertIsNone(result["amount"])
        self.assertIsNone(result["accounts"][1]["amount"])
        self.assertEqual(result["accounts"][0]["amount"], D(0))

    def test_incomplete_first_scan_does_not_publish_a_partial_sum_or_zero(self):
        self.ledger = [dict(hash="credit", time=BASE, **send(destination=SOURCE.address))]
        self.rpc.side_effect = TimeoutError()
        with self.assertLogs("uvicorn.error", level="WARNING"):
            deposits.refresh(self.path, CONFIG, self.api, END)
        result = self.report()
        self.assertTrue(result["partial"])
        self.assertIsNone(result["amount"])
        self.assertEqual(result["transfers"], [])
        self.assertTrue(all(a["netAmount"] is None and a["transferDelta"] is None for a in result["accounts"]))
        source = result["accounts"][1]
        self.assertTrue(source["partial"])
        self.assertIsNone(source["amount"])
        self.assertEqual(source["rows"], [])

    def test_failed_scan_keeps_only_verified_rows_until_recovery(self):
        self.transfer("old", 1)
        deposits.refresh(self.path, CONFIG, self.api, END)
        self.transfer("new", 6)
        self.transfer("missing", 7)
        missing = self.transactions["missing"]
        meta = missing.pop("meta")
        later = END + 3_000
        with self.assertLogs("uvicorn.error", level="WARNING"):
            deposits.refresh(self.path, CONFIG, self.api, later)
        result = self.report(end=later)
        self.assertTrue(result["partial"])
        self.assertEqual((result["amount"], result["through"]), (D("1.000001"), END))
        missing["meta"] = meta
        deposits.refresh(self.path, CONFIG, self.api, later)
        recovered = self.report(end=later)
        self.assertFalse(recovered["partial"])
        self.assertEqual((recovered["amount"], recovered["count"]), (D("3.000003"), 3))

    def test_known_bridge_on_fee_payer_is_not_fetched_again(self):
        self.transfer("external", 1)
        with database.connect(self.path) as db:
            storage.put(db, "mainnet", "solana", "payer", "bridge", BASE, dict(vault="5"))
            storage.put(db, "mainnet", "solana", SOURCE.solana, "bridge", BASE, dict(gas="0"))
            storage.put(db, "mainnet", "solana", SOURCE.solana, "external", BASE+1000, dict(gas="0"))
            storage.check(db, "mainnet", "solana", SOURCE.solana, BASE, END)
        deposits.refresh(self.path, CONFIG, self.api, END)
        self.rpc.assert_called_once()
        method, params = self.rpc.call_args.args
        self.assertEqual((method, params[0]), ("getTransaction", "external"))
        self.assertEqual(self.report()["amount"], D("1.000001"))

    def test_slow_solana_holds_new_core_deposits_until_all_wallets_are_verified(self):
        deposits.refresh(self.path, CONFIG, self.api, END)
        later = END + 3_000
        with database.connect(self.path) as db:
            for wallet in (HEDGE, SOURCE):
                key = CONFIG.network, "deposit-v1:core", wallet.address
                storage.put(db, *key, "credit", END+1000, dict(amount="25", sender=OTHER))
                storage.check(db, *key, BASE, later)
            storage.put(db, CONFIG.network, "deposit-v1:core", SOURCE.address, "move", END+2000,
                        dict(amount="10", sender=HEDGE.address))
        result = self.report(end=later)
        self.assertEqual((result["amount"], result["through"]), (D(0), END))
        self.assertEqual(result["transfers"], [])
        self.assertTrue(all(not a["rows"] and a["through"] == END for a in result["accounts"]))
        deposits.refresh(self.path, CONFIG, self.api, later)
        final = self.report(end=later)
        self.assertEqual(final["amount"], D("50"))
        self.assertEqual([a["netAmount"] for a in final["accounts"]], [D("15"), D("35")])
