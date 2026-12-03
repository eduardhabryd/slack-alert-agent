import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent.state.store import StateStore


class TestStateStoreOpsAlerts(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.state_path = os.path.join(self._tmpdir.name, "state.json")

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_should_send_when_no_prior_alert(self):
        store = StateStore(self.state_path)
        ok = store.should_send_ops_alert("gmail_auth")
        self.assertTrue(ok)

    def test_cooldown_suppresses_within_24h(self):
        store = StateStore(self.state_path)
        store.mark_ops_alert_sent("gmail_auth")
        ok = store.should_send_ops_alert("gmail_auth")
        self.assertFalse(ok)

    def test_cooldown_allows_after_24h(self):
        store = StateStore(self.state_path)
        old = datetime.now(timezone.utc) - timedelta(hours=25)
        store.ops_alerts["gmail_auth"] = old.isoformat()
        store.save()

        reloaded = StateStore(self.state_path)
        self.assertTrue(
            reloaded.should_send_ops_alert(
                "gmail_auth",
                cooldown_hours=24,
            )
        )

    def test_load_backward_compatible_without_ops_alerts(self):
        Path(self.state_path).write_text(
            '{"processed_ids": ["a1"]}',
            encoding="utf-8",
        )
        store = StateStore(self.state_path)
        self.assertEqual(store.processed_ids, {"a1"})
        self.assertEqual(store.ops_alerts, {})
        self.assertTrue(store.should_send_ops_alert("gmail_auth"))

    def test_invalid_timestamp_treated_as_expired(self):
        store = StateStore(self.state_path)
        store.ops_alerts["gmail_auth"] = "not-a-timestamp"
        self.assertTrue(store.should_send_ops_alert("gmail_auth"))


if __name__ == "__main__":
    unittest.main()
