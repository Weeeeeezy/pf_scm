"""Pure wire-format tests. No network, configuration or database needed."""
from decimal import Decimal as D
import unittest

from analytics.deposits.classify import core_deposit, solana_deposit
from analytics.expenses import core, solana


ADDRESS, OTHER = "0x" + "ab"*20, "0x" + "cd"*20
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


def send(**overrides):
    delta = dict(type="send", user=OTHER, destination=ADDRESS, token="USDC", amount="110", fee="1")
    return dict(delta={**delta, **overrides})


class CoreDeposits(unittest.TestCase):
    def test_incoming_send_uses_amount_not_rounded_value_or_sender_fee(self):
        tx = send(user=OTHER.upper(), destination=ADDRESS.upper(), amount="535.98000057", usdcValue="535.98")
        self.assertEqual(core_deposit(tx, ADDRESS), dict(amount=D("535.98000057"), sender=OTHER))
        self.assertEqual(core_deposit(send(), ADDRESS), dict(amount=D("110"), sender=OTHER))

    def test_native_deposit_has_no_invented_counterparty(self):
        deposit = dict(delta=dict(type="deposit", usdc="0.010000"))
        self.assertEqual(core_deposit(deposit, ADDRESS), dict(amount=D(".01"), sender=""))
        self.assertIsNone(core_deposit(dict(delta=dict(type="deposit", usdc="0.009999")), ADDRESS))

    def test_outgoing_self_bridge_rewards_and_invalid_data_are_excluded(self):
        cases = [None, {}, send(user=ADDRESS, destination=OTHER), send(destination=OTHER),
                 send(user=ADDRESS, sourceDex="spot", destinationDex=""), send(user=core.PUMP.upper()),
                 send(token="USDT"), send(user=""), send(user=None), send(type="withdraw"),
                 send(type="rewards"), send(type="internalTransfer"), send(type="subAccountTransfer")]
        cases.extend(send(amount=x) for x in ("0", "0.00999999", "-10", "NaN", "Infinity", "", None))
        for item in cases:
            with self.subTest(item=item):
                self.assertIsNone(core_deposit(item, ADDRESS))


def balance(index, owner, raw):
    return dict(accountIndex=index, owner=owner, mint=solana.USDC,
                uiTokenAmount=dict(amount=str(raw), decimals=6, uiAmount=None))


def spl(raw=1_000_001, checked=False, sender="sender"):
    info = dict(source="source-ata", destination="target-ata", authority="delegate")
    if checked:
        info.update(mint=solana.USDC, tokenAmount=dict(amount=str(raw), decimals=6))
    else:
        info.update(amount=str(raw))
    transfer = dict(programId=TOKEN, parsed=dict(type="transferChecked" if checked else "transfer", info=info))
    keys = [dict(pubkey=k) for k in ("sponsor", "source-ata", "target-ata", "other-ata")]
    msg = dict(accountKeys=keys, instructions=[transfer])
    meta = dict(err=None, preTokenBalances=[balance(1, sender, 200+raw), balance(2, "owner", 100)],
                postTokenBalances=[balance(2, "owner", 100+raw), balance(1, sender, 200)])
    return dict(transaction=dict(message=msg, signatures=["signature"]), meta=meta)


class SolanaDeposits(unittest.TestCase):
    def test_raw_balance_delta_with_sponsor_delegate_and_setup_instructions(self):
        for checked in (False, True):
            tx = spl(checked=checked)
            instructions = tx["transaction"]["message"]["instructions"]
            instructions[:0] = [dict(programId=p) for p in (
                "11111111111111111111111111111111", "ComputeBudget111111111111111111111111111111",
                "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL", "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr")]
            self.assertEqual(solana_deposit(tx, "owner"), dict(amount=D("1.000001"), sender="sender"))
            self.assertIsNone(solana_deposit(tx, "sender"))

    def test_new_token_account_at_exact_threshold(self):
        tx = spl(raw=10_000, checked=True)
        tx["meta"]["preTokenBalances"].pop()
        tx["meta"]["postTokenBalances"][0] = balance(2, "owner", 10_000)
        self.assertEqual(solana_deposit(tx, "owner"), dict(amount=D(".01"), sender="sender"))
        self.assertIsNone(solana_deposit(spl(raw=9_999), "owner"))
        self.assertIsNone(solana_deposit(spl(sender="owner"), "owner"))
        self.assertIsNone(solana_deposit(spl(sender=solana.VAULT), "owner"))

    def test_failed_program_reward_swap_and_bridge_transfers_are_excluded(self):
        failed = spl()
        failed["meta"]["err"] = {"InstructionError": [0, "InvalidArgument"]}
        self.assertIsNone(solana_deposit(failed, "owner"))
        for program in (solana.PUMP, "3fRrz-reward", "pfeeU-reward", "swap"):
            tx = spl()
            tx["transaction"]["message"]["instructions"].append(dict(programId=program))
            self.assertIsNone(solana_deposit(tx, "owner"))
        tx = spl()
        instructions = tx["transaction"]["message"]["instructions"]
        tx["meta"]["innerInstructions"] = [dict(index=0, instructions=instructions.copy())]
        instructions[:] = [dict(programId=solana.PUMP)]
        self.assertIsNone(solana_deposit(tx, "owner"))

    def test_unbalanced_wrong_mint_and_missing_sender_do_not_guess_a_credit(self):
        for change in (dict(owner="someone-else"), dict(mint="USDT"), dict(accountIndex=-1),
                       dict(accountIndex=100), dict(uiTokenAmount=dict(amount="2", decimals=6))):
            tx = spl()
            tx["meta"]["postTokenBalances"][0].update(change)
            self.assertIsNone(solana_deposit(tx, "owner"))
        for info in (dict(mint="USDT"), dict(source="other-ata"), dict(destination="other-ata"),
                     dict(tokenAmount=dict(amount="10", decimals=6))):
            tx = spl(checked=True)
            tx["transaction"]["message"]["instructions"][0]["parsed"]["info"].update(info)
            self.assertIsNone(solana_deposit(tx, "owner"))
        tx = spl()
        tx["meta"]["preTokenBalances"][0].pop("owner")
        for invalid in (tx, None, {}, dict(meta=None, transaction={})):
            self.assertIsNone(solana_deposit(invalid, "owner"))

    def test_multiple_movements_are_not_a_single_direct_deposit(self):
        tx = spl()
        tx["meta"]["postTokenBalances"].append(balance(3, "other", 1))
        self.assertIsNone(solana_deposit(tx, "owner"))
        tx = spl()
        tx["transaction"]["message"]["instructions"] *= 2
        self.assertIsNone(solana_deposit(tx, "owner"))
