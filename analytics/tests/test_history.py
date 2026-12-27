import csv
from decimal import Decimal
import io
import unittest

from analytics.calculator.history import export_csv, history_page, ledger


class HistoryTests(unittest.TestCase):
    def test_paging_never_truncates_totals_or_export(self):
        fills = [dict(wallet="A", coin="SOL", uid=str(t), time=t, fee="0.01",
                      builder="0.001", price="3.5", qty="-2") for t in range(60)]
        rows = ledger({"fills": fills}, since=5, until=56)
        page = history_page(rows, "fills", 2)
        self.assertEqual(page["count"], 51)
        self.assertEqual(page["rows"], [fills[5]])
        self.assertEqual(page["amounts"], dict(
            volume=357, fee=Decimal(".51"), builder=Decimal(".051")))
        exported = list(csv.DictReader(io.StringIO(export_csv(rows).decode("utf-8-sig"))))
        self.assertEqual(len(exported), 51)
        self.assertEqual(exported[0]["time"], "55")
        self.assertNotIn("uid", exported[0])
        self.assertEqual(exported[0]["qty"], "-2")

    def test_csv_escapes_text_only(self):
        row = dict(wallet="=A1", coin=" @x", kind="+foo", status="-x", mode="=A2", marginMode="@tag", amount="-0.125")
        exported = export_csv([row]).decode("utf-8-sig")
        self.assertEqual(next(csv.DictReader(io.StringIO(exported))),
                         dict(wallet="'=A1", coin="' @x", kind="'+foo", status="'-x",
                              mode="'=A2", marginMode="'@tag", amount="-0.125"))

    def test_funding_and_orders_keep_their_own_totals(self):
        rows = [{"amount": "0.001"}, {"amount": "-0.0015"}]
        self.assertEqual(history_page(rows, "funding", 1)["amounts"], {"funding": Decimal("-0.0005")})
        self.assertEqual(history_page([], "orders", 1), dict(count=0, rows=[], amounts={}))
        with self.assertRaises(ValueError):
            ledger({}, kind="unknown")
