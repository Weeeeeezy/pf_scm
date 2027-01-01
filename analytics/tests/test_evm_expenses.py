"""Offline HyperEVM RPC and Blockscout responses, including failure and restart."""
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
import json
from unittest.mock import patch

from analytics import database
from analytics.expenses import evm, storage
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


ADDRESS = CFG.wallets[0].address
KEY = CFG.network, "evm", ADDRESS
TX = "0x" + "a" * 64
FAILED = "0x" + "b" * 64
BLOCK = "0x" + "c" * 64
END = BASE + 9000


def reply(**data):
    return BytesIO(json.dumps(data).encode())


def page(*txs, more=None):
    return reply(items=[dict(hash=tx, block_number=123) for tx in txs], next_page_params=more)


def transaction(tx=TX, nonce=0):
    return reply(result={"hash": tx, "from": ADDRESS, "nonce": hex(nonce), "blockHash": BLOCK})


def block(stamp=BASE):
    return reply(result=dict(hash=BLOCK, timestamp=hex(stamp // 1000)))


def receipt(tx=TX, **overrides):
    fields = {"transactionHash": tx, "from": ADDRESS, "blockHash": BLOCK,
              "gasUsed": hex(21000), "effectiveGasPrice": hex(1000000001), "status": "0x1"}
    return reply(result={**fields, **overrides})


class HyperEVMTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = replace(CFG, expenses_from=BASE)
        self.api.tls = object()
        self.open = self.enterContext(patch.object(evm, "urlopen"))

    def collect(self, *responses, end=END):
        self.open.side_effect = responses
        with database.connect(self.path) as db:
            evm.collect(db, self.cfg, self.api, ADDRESS, end)

    def state(self):
        with database.connect(self.path) as db:
            row = db.execute("SELECT through_ms FROM expense_checks").fetchone()
            return (row[0] if row else None, list(storage.receipts(db, *KEY, BASE)))

    def test_zero_nonce_confirms_each_account_without_explorer(self):
        self.open.side_effect = [reply(result="0x0") for _ in range(11)]
        with database.connect(self.path) as db:
            for i in range(11):
                address = f"0x{i+1:040x}"
                evm.collect(db, self.cfg, self.api, address, END)
                call = self.open.call_args
                self.assertIs(call.kwargs["context"], self.api.tls)
                self.assertEqual(call.args[0].full_url, evm.RPC)
                self.assertEqual(json.loads(call.args[0].data), dict(jsonrpc="2.0", id=1,
                    method="eth_getTransactionCount", params=[address, "latest"]))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM expense_checks WHERE chain='evm' "
                                        "AND through_ms=? AND warning IS NULL", (END,)).fetchone()[0], 11)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM expense_receipts").fetchone()[0], 0)

    def test_incomplete_or_invalid_history_does_not_confirm_zero(self):
        self.collect(reply(result="0x0"), end=BASE)
        for responses in ([TimeoutError()], [reply(error={"code": -1})], [reply(result=None)],
                          [reply(result="0x")], [reply(result="0x1"), page()],
                          [reply(result="0x2"), page(TX), transaction()],
                          [reply(result="0x1"), reply(items=[dict(hash=TX, block_number=None)])],
                          [reply(result="0x1"), page(more={"index": 1}), page(more={"index": 1})],
                          [reply(result="0x1"), page(TX), transaction(), block(0)]):
            with self.subTest(responses=responses), self.assertRaises(ValueError):
                self.collect(*responses)
            self.assertEqual(self.state(), (BASE, []))

    def test_verified_fees_include_reverts_and_survive_restart_once(self):
        self.collect(reply(result="0x2"), page(FAILED, more={"index": 1, "block_number": None}),
                     transaction(FAILED, 1), block(END), receipt(FAILED, status="0x0", gasUsed="0x1"),
                     page(FAILED, TX), transaction(), block(), receipt())
        first = self.state()
        self.assertEqual(first[0], END)
        self.assertEqual([(r["tx"], r["time"], Decimal(r["gas"])) for r in first[1]], [
            (TX, BASE, Decimal("0.000021000000021")),
            (FAILED, END, Decimal("0.000000001000000001"))])
        self.assertIn("filter=from&index=1", self.open.call_args_list[5].args[0].full_url)
        self.collect(reply(result="0x2"), page(FAILED, TX), transaction(FAILED, 1), transaction())
        self.assertEqual(self.state(), first)

    def test_only_confirmed_transactions_in_the_window_are_charged(self):
        self.collect(reply(result="0x3"), page(FAILED, TX), transaction(FAILED, 2), block(END+1000),
                     transaction(TX, 1), block(BASE-1000))
        self.assertEqual(self.state(), (END, []))

    def test_bad_receipt_is_not_saved(self):
        for response in (reply(result=None), receipt(FAILED), receipt(**{"from": CFG.wallets[1].address}),
                         receipt(blockHash=FAILED), receipt(effectiveGasPrice=None), receipt(gasUsed="-1")):
            with self.assertRaises(ValueError):
                self.collect(reply(result="0x1"), page(TX), transaction(), block(), response)
            self.assertEqual(self.state(), (None, []))

    def test_incomplete_page_can_be_replayed_without_duplication(self):
        with self.assertRaises(ValueError):
            self.collect(reply(result="0x2"), page(FAILED), transaction(FAILED, 1), block(END),
                         receipt(FAILED, status="0x0"))
        self.assertIsNone(self.state()[0])
        self.collect(reply(result="0x2"), page(FAILED, TX), transaction(FAILED, 1),
                     transaction(), block(), receipt())
        self.assertEqual(self.state()[0], END)
        self.assertEqual(len(self.state()[1]), 2)
