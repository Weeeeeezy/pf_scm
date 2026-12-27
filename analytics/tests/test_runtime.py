import threading
from unittest.mock import patch

from analytics.runtime import MAX_FAST_EVENTS_PER_MINUTE, Runtime
from analytics.tests.fixtures import CFG, SyncTestCase


class RuntimeTests(SyncTestCase):
    def test_offline_never_starts_collectors(self):
        runtime = Runtime(self.path, CFG, offline=True, stream=True)
        with patch("analytics.runtime.collector.PublicAPI") as api, patch.object(threading.Thread, "start") as start:
            with runtime.running():
                self.assertEqual(runtime.status["stream"], "Офлайн")
                self.assertFalse(runtime.status["syncing"])
            api.assert_not_called()
            start.assert_not_called()

    def test_fast_events_share_one_budget_and_expire_after_a_minute(self):
        runtime = Runtime(self.path, CFG, offline=False, stream=True)
        with patch.object(runtime.stop, "wait", return_value=False), \
                patch("analytics.runtime.time.monotonic", return_value=100) as now:
            for _ in range(MAX_FAST_EVENTS_PER_MINUTE):
                runtime.monitor.pending.update({("A", "retry"), ("A", "fills")})
                self.assertEqual(runtime.fast_events(), {("A", "fills")})
            runtime.monitor.pending.add(("A", "funding"))
            self.assertFalse(runtime.fast_events())
            now.return_value += 60
            runtime.monitor.pending.add(("A", "funding"))
            self.assertEqual(runtime.fast_events(), {("A", "funding")})
