from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from analytics.config import load_config
from analytics.matcher import book_settings


class DepositConfigTests(unittest.TestCase):
    def load(self, settings="", hedge="", source="", observer=""):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text(f"""network = "mainnet"
call_leader = "A"
{settings}
[hedge]
name = "B"
address = "0x{'1' * 40}"
{hedge}
[[sources]]
name = "A"
address = "0x{'2' * 40}"
{source}
[[call_observers]]
name = "outside"
address = "0x{'3' * 40}"
{observer}
""", encoding="utf-8")
            return load_config(path)

    def test_expense_settings_do_not_enable_or_exclude_deposits(self):
        cfg = self.load("expenses_from = 2026-12-27T00:00:00Z", source="network_expenses = false")
        self.assertIsNone(cfg.deposits_from)
        self.assertFalse(any(w.exclude_from_deposits for w in cfg.wallets))

    def test_deposits_are_independent_of_expenses_and_trading_cache(self):
        base = self.load()
        cfg = self.load("deposits_from = 1970-01-01T03:00:01.234+03:00",
                        hedge="exclude_from_deposits = false", source="exclude_from_deposits = true")
        self.assertEqual(cfg.deposits_from, 1234)
        self.assertIsNone(cfg.expenses_from)
        self.assertTrue(all(w.network_expenses for w in cfg.wallets))
        self.assertEqual([w.name for w in cfg.wallets if w.exclude_from_deposits], ["A"])
        self.assertEqual(cfg.scope, base.scope)
        self.assertEqual(book_settings(cfg, {}, []), book_settings(base, {}, []))

    def test_deposit_start_requires_timezone_and_millisecond_precision(self):
        for value in ("2026-12-27", "2026-12-27T00:00:00", "2026-12-27T00:00:00.000123Z",
                      '"2026-12-27T00:00:00Z"', "1234"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "deposits_from"):
                self.load(f"deposits_from = {value}")

    def test_exclusion_requires_a_boolean_on_an_owned_account(self):
        for role in ("hedge", "source"):
            for value in ("1", '"false"'):
                with self.subTest(role=role, value=value), self.assertRaisesRegex(ValueError, "exclude_from_deposits"):
                    self.load(**{role: f"exclude_from_deposits = {value}"})
        with self.assertRaises(ValueError):
            self.load(observer="exclude_from_deposits = false")
