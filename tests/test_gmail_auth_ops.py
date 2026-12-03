import os
import tempfile
import unittest
from unittest.mock import patch

from agent.config.schema import NotificationConfig, PushoverConfig
from agent.main import (
    GMAIL_AUTH_OPS_KEY,
    GMAIL_AUTH_OPS_MESSAGE,
    _send_gmail_auth_ops_alert,
)
from agent.notifier.manager import NotificationManager
from agent.state.store import StateStore


class TestGmailAuthOpsAlert(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.state_path = os.path.join(self._tmpdir.name, "state.json")
        self.state = StateStore(self.state_path)
        config = NotificationConfig(
            pushover=PushoverConfig(
                enabled=True,
                user_key="user",
                api_token="token",
                priority=2,
                sound="persistent",
            )
        )
        self.manager = NotificationManager(config)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_sends_light_pushover_once_then_cooldown(self):
        with patch.object(
            self.manager.notifiers["pushover"], "notify", return_value=True
        ) as mock_notify:
            _send_gmail_auth_ops_alert(self.manager, self.state)
            mock_notify.assert_called_once_with(
                GMAIL_AUTH_OPS_MESSAGE,
                priority=0,
                sound="pushover",
            )
            self.assertIn(GMAIL_AUTH_OPS_KEY, self.state.ops_alerts)

            mock_notify.reset_mock()
            _send_gmail_auth_ops_alert(self.manager, self.state)
            mock_notify.assert_not_called()

    def test_does_not_mark_state_when_notify_fails(self):
        with patch.object(
            self.manager.notifiers["pushover"], "notify", return_value=False
        ):
            _send_gmail_auth_ops_alert(self.manager, self.state)
        self.assertNotIn(GMAIL_AUTH_OPS_KEY, self.state.ops_alerts)


if __name__ == "__main__":
    unittest.main()
