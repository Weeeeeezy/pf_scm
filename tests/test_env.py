import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hedge.__main__ import main
from hedge.config import agent_key, default_mode, load_config, setup
from hedge.logic import Unsafe


class EnvTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.env = Path(root.name) / ".env"
        self.old = Path(root.name) / "settings.toml"
        for obj in (patch("hedge.config.ENV_FILE", self.env),
                    patch("hedge.config.SETTINGS", self.old), patch("builtins.print")):
            obj.start()
            self.addCleanup(obj.stop)
        self.source = "0x" + "12" * 20
        self.hedge = "0x" + "34" * 20
        self.old.write_text(f'network = "testnet"\nsource = "{self.source}"\nhedge = "{self.hedge}"\n'
                            'coins = ["SOL", "xyz:XYZ100"]\nmax_total_usd = "500.25"\n')

    def test_setup_roundtrip(self):
        original = self.old.read_bytes()
        cfg = load_config()
        self.assertEqual(default_mode(), "demo")
        setup()
        self.assertEqual(default_mode(), "watch")
        self.assertEqual(load_config(), cfg)
        self.assertEqual(agent_key(cfg), "")
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.old.read_bytes(), original)
        self.assertNotIn("slippage", self.env.read_text())
        self.assertNotIn("MAX_TOTAL_USD", self.env.read_text())

    def test_first_setup_without_old_config(self):
        self.old.unlink()
        setup()
        self.assertEqual(default_mode(), "watch")
        with self.assertRaises(Unsafe):
            load_config()

    def test_existing_file_is_never_overwritten(self):
        self.env.write_text("MODE=demo\n")
        setup()
        self.assertEqual(self.env.read_text(), "MODE=demo\n")
        with self.assertRaises(Unsafe):
            load_config()

    def test_env_overrides_toml_and_supports_quotes_comments_and_filters(self):
        self.env.write_text(f'NETWORK = "mainnet" # comment\nSOURCE_ADDRESS={self.source}\n'
                            f"HEDGE_ADDRESS='{self.hedge}'\nCOINS=SOL,BTC xyz:ABC\n")
        self.assertEqual(default_mode(), "watch")
        cfg = load_config()
        self.assertEqual(cfg.network, "mainnet")
        self.assertEqual(cfg.coins, ("SOL", "BTC", "xyz:ABC"))
        self.assertNotIn("MAX_TOTAL_USD", self.env.read_text())
        for value in ("0", "100"):
            old = self.env.read_text()
            self.env.write_text(old + f"MAX_TOTAL_USD={value}\n")
            self.assertEqual(load_config(), cfg)
            self.env.write_text(old)

    def test_bad_settings_do_not_leak_or_fall_back(self):
        for value in ["MODE=wrong", "MODE=live\nMODE=watch", 'MODE="watch', "BAD=secret", "secret"]:
            self.env.write_text(value)
            with self.assertRaises(Unsafe) as err:
                default_mode()
            self.assertNotIn("secret", str(err.exception))

    def test_key_separate_from_public_config_and_private_permissions(self):
        setup()
        cfg = load_config()
        self.env.write_text(self.env.read_text().replace("HL_API_PRIVATE_KEY=", "HL_API_PRIVATE_KEY=secret"))
        self.assertEqual(agent_key(cfg), "secret")
        self.assertNotIn("secret", repr(load_config()))
        self.env.chmod(0o644)
        with self.assertRaises(Unsafe):
            agent_key(cfg)
        self.env.chmod(0o600)
        self.env.write_text(self.env.read_text().replace("testnet", "mainnet"))
        with self.assertRaises(Unsafe):
            agent_key(cfg)

    def test_cli_mode_has_priority_without_changing_file(self):
        self.env.write_text("MODE=live\n")
        with patch("hedge.__main__.execute") as execute:
            with patch("sys.argv", ["hedge", "watch"]):
                self.assertEqual(main(), 0)
                execute.assert_called_once_with("watch")
            with patch("sys.argv", ["hedge"]):
                self.assertEqual(main(), 0)
                execute.assert_called_with("live")

    def test_live_decline_does_not_read_key_or_authorize(self):
        from hedge.__main__ import execute
        with (patch("hedge.__main__.Gateway") as gateway,
              patch("hedge.__main__.session_lock"), patch("hedge.__main__.Engine") as engine,
              patch("sys.stdin.isatty", return_value=True),
              patch("builtins.input", return_value="no"), patch("hedge.__main__.agent_key") as key):
            execute("live")
            key.assert_not_called()
            gateway.return_value.authorize.assert_not_called()
            gateway.return_value.close.assert_called_once()
            engine.return_value.run.assert_not_called()

    def test_watch_never_reads_key_or_authorizes(self):
        from hedge.__main__ import execute
        with (patch("hedge.__main__.Gateway") as gateway,
              patch("hedge.__main__.Engine") as engine, patch("hedge.__main__.agent_key") as key):
            execute("watch")
            key.assert_not_called()
            gateway.return_value.authorize.assert_not_called()
            engine.assert_called_once_with(gateway.return_value, live=False)
            engine.return_value.run.assert_called_once()
