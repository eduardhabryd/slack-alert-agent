import unittest
from unittest.mock import MagicMock, patch

from agent.config.schema import PushoverConfig
from agent.notifier.pushover import PushoverNotifier


class TestPushoverNotifier(unittest.TestCase):
    def setUp(self):
        self.config = PushoverConfig(
            enabled=True,
            user_key="user",
            api_token="token",
            priority=2,
            retry=30,
            expire=7200,
            sound="persistent",
        )
        self.notifier = PushoverNotifier(self.config)

    @patch("agent.notifier.pushover.requests.post")
    def test_priority_0_omits_retry_expire(self, mock_post):
        mock_post.return_value = MagicMock(status_code=200)
        ok = self.notifier.notify("ops", priority=0, sound="pushover")
        self.assertTrue(ok)
        payload = mock_post.call_args.kwargs["data"]
        self.assertEqual(payload["priority"], 0)
        self.assertEqual(payload["sound"], "pushover")
        self.assertNotIn("retry", payload)
        self.assertNotIn("expire", payload)

    @patch("agent.notifier.pushover.requests.post")
    def test_priority_2_includes_retry_expire(self, mock_post):
        mock_post.return_value = MagicMock(status_code=200)
        self.assertTrue(self.notifier.notify("urgent"))
        payload = mock_post.call_args.kwargs["data"]
        self.assertEqual(payload["priority"], 2)
        self.assertEqual(payload["retry"], 30)
        self.assertEqual(payload["expire"], 7200)
        self.assertEqual(payload["sound"], "persistent")


if __name__ == "__main__":
    unittest.main()
