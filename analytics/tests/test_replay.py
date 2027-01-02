"""The offline CLI and dashboard must agree across restarts and config changes."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import sys
from unittest.mock import patch

from analytics import __main__ as cli
from analytics import calculator, database, matcher, sync
from analytics.config import load_config
from analytics.tests.fixtures import BASE, CFG, SyncTestCase, observed


class OfflineReplayTests(SyncTestCase):
    def test_cached_and_rebuilt_dashboard_match_after_restart(self):
        cfg = replace(CFG, call_leader="A")
        sync.sync(self.path, cfg, observed())
        database.initialize(self.path)
        with database.connect(self.path) as db:
            rebuilt = matcher.build(cfg, database.journal(db, cfg))
            with patch.object(database, "build", side_effect=AssertionError("unexpected cache miss")):
                cached = database.load_book(db, cfg)

        for filters in ({}, {"coin": "SOL"}, {"source": "A2"}, {"since": BASE + 8_000_000}):
            with self.subTest(filters=filters):
                # Compare the public payload, including row order and Decimal precision.
                expected = calculator.report(rebuilt, **filters)
                actual = calculator.report(cached, **filters)
                self.assertEqual(json.loads(database.encode(actual)), json.loads(database.encode(expected)))

    def test_legacy_config_replays_existing_journal_in_offline_cli(self):
        sync.sync(self.path, CFG, observed())
        path = self.path.with_name("legacy.toml")
        accounts = "\n".join(
            f'{"[hedge]" if w.hedge else "[[sources]]"}\nname = "{w.name}"\naddress = "{w.address}"'
            for w in CFG.wallets
        )
        path.write_text('network = "mainnet"\ncall_leader = "A"\n' + accounts, encoding="utf-8")
        cfg = load_config(path)
        with database.connect(self.path) as db:
            dashboard = calculator.report(matcher.build(cfg, database.journal(db, cfg)))
        output = StringIO()
        argv = ["analytics", "report", "--db", str(self.path), "--config", str(path)]
        with patch.object(sys, "argv", argv), redirect_stdout(output):
            self.assertEqual(cli.main(), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["records"]["fills"], 24)
        self.assertEqual(report["calls"]["leader"], "A")
        self.assertEqual(report["calls"]["groups"][0]["followers"], ["A1", "A2"])
        self.assertNotIn("rows", report["calls"])
        self.assertNotIn("rows", report["calls"]["groups"][0])
        for key in ("all", "callPositions", "mirrored", "other"):
            self.assertEqual(report[key], json.loads(database.encode(dashboard[key])))
