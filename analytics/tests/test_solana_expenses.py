"""Synthetic finalized Solana transactions and a temporary network journal."""
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import Mock, call

from analytics import database
from analytics.expenses import solana, storage
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


OWNER, ATA, SPONSOR = "owner", "owner-usdc", "sponsor"
KEY = CFG.network, "solana", OWNER
END = BASE + 3000
# DepositForSwap, 1 USDC to 0xAbAb...Ab. The instruction is base58 on the wire.
DEPOSIT = ("21SsFeFug1cgUaYMAkPAMSpmoUgJbLW3sbfd1bj3ri4CTUGGzXmXYqMBhqpKhzX7Aa7GqMPCi4yvn4hSyqbdr8Uv"
           "R4m4QMVYZrJyHSgTPXdZdZbzva3tT1YNPpv8W7m4afh1uH6HjViKmcyaa6C67wzd2ZzyKszZ1hYFL7tk7djPpeC5PUgrK")


def entry(signature, seconds=0):
    return dict(signature=signature, blockTime=BASE // 1000 + seconds)


def balances(user, vault, other=0):
    return [dict(accountIndex=i, owner=owner, mint=solana.USDC, uiTokenAmount=dict(amount=str(amount)))
            for i, (owner, amount) in enumerate(((OWNER, user), (solana.VAULT, vault), ("other", other)), 1)]


def tx(signature, seconds=0, payer=SPONSOR, payout=False):
    keys = [payer, ATA, "vault-usdc", "other-usdc"]
    if payout:
        # AdminDebit credits an ATA without referencing its owner in the message.
        instructions = [dict(programId=solana.PUMP, accounts=["vault-usdc", account])
                        for account in (ATA, "other-usdc")]
        before, after = balances(0, 1_000_000), balances(999_550, 0, 450)
    else:
        if payer != OWNER:
            keys.append(OWNER)
        instructions = [dict(programId=solana.PUMP, accounts=[OWNER, ATA, "vault-usdc"], data=DEPOSIT)]
        before, after = balances(1_000_000, 0), balances(0, 1_000_000)
    message = dict(accountKeys=[dict(pubkey=k) for k in keys], instructions=instructions)
    return dict(version=1, blockTime=BASE // 1000 + seconds,
                transaction=dict(signatures=[signature], message=message),
                meta=dict(fee=22000, err=None, preTokenBalances=before, postTokenBalances=after))


class SolanaTests(SyncTestCase):
    def collect(self, *responses, end=END):
        rpc = Mock(side_effect=[dict(value=[dict(pubkey=ATA)]), *responses])
        with database.connect(self.path) as db:
            solana.collect(db, replace(CFG, expenses_from=BASE), rpc, OWNER, end)
        return rpc

    def state(self):
        with database.connect(self.path) as db:
            row = db.execute("SELECT through_ms,warning FROM expense_checks WHERE network=? "
                             "AND chain=? AND address=?", KEY).fetchone()
            return (tuple(row) if row else None, list(storage.receipts(db, *KEY, BASE)))

    def test_owner_and_ata_share_one_deposit_but_only_ata_sees_payout(self):
        owner = [entry("deposit"), entry("old", -1)]
        ata = [entry("future", 4), entry("payout", 3), entry("deposit")]
        rpc = self.collect(owner, ata, tx("deposit"), tx("payout", 3, payout=True))
        opts = dict(encoding="jsonParsed", commitment="finalized", maxSupportedTransactionVersion=1)
        self.assertEqual(rpc.call_args_list, [
            call("getTokenAccountsByOwner", [OWNER, {"mint": solana.USDC},
                 dict(encoding="jsonParsed", commitment="finalized")]),
            call("getSignaturesForAddress", [OWNER, dict(commitment="finalized", limit=500)]),
            call("getSignaturesForAddress", [ATA, dict(commitment="finalized", limit=500)]),
            call("getTransaction", ["deposit", opts]), call("getTransaction", ["payout", opts])])
        first = self.state()
        self.assertEqual(first, ((END, None), [
            dict(tx="deposit", time=BASE, gas="0", sponsor=True, usdc="-1", vault="1",
                 destination="0x" + "ab"*20, primary=True),
            dict(tx="payout", time=END, gas="0", sponsor=True, usdc="0.99955", vault="-1",
                 destination=None, primary=True)]))
        self.collect(owner, ata)  # Reopened database, no second getTransaction.
        self.assertEqual(self.state(), first)

    def test_secondary_credit_cannot_be_matched_as_a_withdrawal(self):
        payout = tx("payout", payout=True)
        secondary = solana.receipt(payout, "other")
        self.assertEqual(secondary["usdc"], D("0.00045"))
        self.assertFalse(secondary["primary"])

    def test_failure_charges_only_the_payer_and_never_credits_usdc(self):
        for payer, fee in ((OWNER, D("0.000022")), (SPONSOR, D(0))):
            failed = tx("failed", payer=payer)
            failed["meta"]["err"] = {"InstructionError": [0, "InvalidArgument"]}
            self.assertEqual(solana.receipt(failed, OWNER),
                             dict(gas=fee, sponsor=payer != OWNER, usdc=D(0)))

    def test_non_pump_transfer_is_only_gas(self):
        transfer = tx("ordinary", payer=OWNER)
        transfer["transaction"]["message"]["instructions"][0]["programId"] = "token"
        self.assertEqual(solana.receipt(transfer, OWNER), dict(gas=D("0.000022"), sponsor=False, usdc=D(0)))

    def test_partial_failure_retries_missing_signature_without_advancing_cursor(self):
        self.collect([], [], end=BASE)
        history = [entry("later", 2), entry("first", 1)]
        with self.assertRaises(TimeoutError):
            self.collect(history, [], tx("first", 1), TimeoutError())
        self.assertEqual(self.state()[0], (BASE, None))
        with database.connect(self.path) as db:
            storage.check(db, *KEY, BASE, END, warning="timeout")
        check, saved = self.state()
        self.assertEqual(check, (BASE, "timeout"))
        self.assertEqual([r["tx"] for r in saved], ["first"])
        self.collect(history, [], tx("later", 2))
        check, saved = self.state()
        self.assertEqual(check, (END, None))
        self.assertEqual([r["tx"] for r in saved], ["first", "later"])

    def test_incomplete_or_mismatched_results_do_not_confirm_a_window(self):
        for result in (tx("wrong"), tx("deposit", 1), dict(tx("deposit"), meta=None)):
            with self.assertRaises(ValueError):
                self.collect([entry("deposit")], [], result)
            self.assertEqual(self.state(), (None, []))
        for page in (None, [dict(signature="missing-time", blockTime=None)]):
            with self.assertRaises(ValueError):
                self.collect([], page)
            self.assertEqual(self.state(), (None, []))

    def test_pagination_reaches_start_and_rejects_repeated_pages(self):
        page = [entry(str(i), 1) for i in range(500)]
        tokens = dict(value=[dict(pubkey=ATA)])
        rpc = Mock(side_effect=[tokens, [], page, [entry("start"), entry("old", -1)]])
        found = solana.signatures(rpc, OWNER, BASE)
        self.assertEqual(len(found), 501)
        self.assertEqual(found["start"], BASE)
        self.assertEqual(rpc.call_args.args[1][1]["before"], "499")
        with self.assertRaises(ValueError):
            self.collect([], page, page)
        self.assertEqual(self.state(), (None, []))

    def test_journal_deduplicates_per_wallet_and_rechecks_overlapping_windows(self):
        with database.connect(self.path) as db:
            storage.put(db, *KEY, "shared", BASE, dict(gas=D("0.000005")))
            storage.put(db, *KEY, "shared", BASE, dict(gas=D(0)))
            storage.put(db, CFG.network, "solana", SPONSOR, "shared", BASE, dict(gas=D(0)))
            self.assertEqual([r["gas"] for r in storage.receipts(db, *KEY, BASE)], ["0.000005"])
            other = storage.receipts(db, CFG.network, "solana", SPONSOR, BASE)
            self.assertEqual([r["gas"] for r in other], ["0"])
            self.assertEqual(list(storage.receipts(db, *KEY, BASE+1)), [])
            storage.check(db, *KEY, BASE, BASE + 1_800_000)
            storage.check(db, *KEY, BASE, END)
            self.assertEqual(storage.cursor(db, *KEY, BASE), BASE + 900_000)
            self.assertEqual(storage.cursor(db, *KEY, BASE-1000), BASE-1000)
