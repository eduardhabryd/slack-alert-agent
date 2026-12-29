import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import requests

from agent import main as agent_main
from agent.cockpit.client import CockpitClient, RunReport
from agent.config.overrides import apply_overrides, describe
from agent.config.schema import AppConfig, NotificationConfig, VacationConfig
from agent.notifier.manager import NotificationManager
from agent.state.store import StateStore
from agent.time.window import TimeWindow


def reply(body, status=200):
    return MagicMock(status_code=status, json=lambda: body)


class TestOverrides(unittest.TestCase):
    def test_applies_values_without_touching_the_original(self):
        base = AppConfig()
        values = {
            "AGENT_PAUSED": "true",
            "VACATION_START": "2027-01-05",
            "VACATION_END": "2027-01-12",
            "WORKING_HOURS_START": "10:00",
            "WORKING_HOURS_END": "19:30",
            "WORKING_HOURS_DAYS": "0,6",
            "MEET_ENABLED": "false",
            "PUSHOVER_PRIORITY": "2",
            "PUSHOVER_SOUND": "siren",
        }
        config, paused = apply_overrides(base, values)
        self.assertEqual(describe(config, paused), values)
        self.assertEqual(base, AppConfig())

    def test_empty_value_keeps_default(self):
        config, _ = apply_overrides(AppConfig(), {"WORKING_HOURS_START": ""})
        self.assertEqual(config, AppConfig())

    def test_rejects_bad_values(self):
        for bad in (
            {"WORKING_HOURS_START": "25:00"},
            {"WORKING_HOURS_START": "18:00"},  # after the default 17:00 end
            {"WORKING_HOURS_DAYS": "7"},
            {"MEET_ENABLED": "yes"},
            {"SLACK_TOKEN": "x"},
            {"VACATION_START": "2027-01-05"},
            {"VACATION_START": "2027-01-05", "VACATION_END": "2027-01-04"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                apply_overrides(AppConfig(), bad)


class TestClient(unittest.TestCase):
    def setUp(self):
        self.client = CockpitClient("https://cockpit.test", "t")

    def test_from_env(self):
        def client(url):
            env = {"COCKPIT_URL": url, "COCKPIT_API_TOKEN": "t"}
            with patch.dict(os.environ, env):
                return CockpitClient.from_env()

        self.assertIsNone(client(""))
        self.assertIsNone(client("http://1.2.3.4"))
        self.assertIsNone(client("https://[bad"))
        self.assertIsNotNone(client("https://cockpit.test"))
        self.assertIsNotNone(client("http://127.0.0.1:8080"))

    @patch("agent.cockpit.client.requests.request")
    def test_pending_change_applied_on_top_of_saved(self, request):
        request.side_effect = [
            reply(
                {
                    "intent_id": 5,
                    "saved": {"MEET_ENABLED": "false"},
                    "desired": {"PUSHOVER_SOUND": "siren"},
                }
            ),
            reply({}),
        ]
        config, _ = self.client.sync(AppConfig())
        self.assertFalse(config.meet.enabled)
        self.assertEqual(config.notifications.pushover.sound, "siren")
        self.assertTrue(request.call_args.kwargs["json"]["ok"])

    @patch("agent.cockpit.client.requests.request")
    def test_bad_change_rejected_and_saved_kept(self, request):
        request.side_effect = [
            reply(
                {
                    "intent_id": 5,
                    "saved": {"MEET_ENABLED": "false"},
                    "desired": {"WORKING_HOURS_DAYS": "9"},
                }
            ),
            reply({}),
            reply({}),
        ]
        config, _ = self.client.sync(AppConfig())
        self.assertFalse(config.meet.enabled)
        self.assertFalse(request.call_args_list[1].kwargs["json"]["ok"])
        self.assertIn("rejected", request.call_args_list[2].kwargs["json"]["title"])
        self.assertTrue(self.client.synced)

    @patch("agent.cockpit.client.requests.request")
    def test_unusable_saved_settings_do_not_count_as_synced(self, request):
        # 18:00 was saved when the repo default end was later than 17:00.
        saved = {"WORKING_HOURS_START": "18:00", "VACATION_START": "2027-01-05"}
        saved["VACATION_END"] = "2027-01-06"
        request.return_value = reply({"intent_id": None, "saved": saved})
        config, _ = self.client.sync(AppConfig())
        self.assertEqual(config, AppConfig())
        self.assertFalse(self.client.synced)  # so remembered dates are kept
        self.assertIsNotNone(self.client.problem)

    def test_cockpit_failure_never_raises(self):
        for failure in (
            {"side_effect": requests.ConnectionError()},
            {"return_value": reply({}, 500)},
            {"return_value": reply(["not", "a", "dict"])},
        ):
            with patch("agent.cockpit.client.requests.request", **failure):
                config, paused = self.client.sync(AppConfig())
                self.assertEqual((config, paused), (AppConfig(), False))
        with patch(
            "agent.cockpit.client.requests.request",
            side_effect=requests.Timeout(),
        ):
            self.client.report(AppConfig(), False, RunReport())
            self.assertFalse(self.client.send_event("x"))


class TestNotificationManager(unittest.TestCase):
    def test_disabled_channel_does_not_hide_a_failure(self):
        config = NotificationConfig()
        config.telegram.call.enabled = False
        config.pushover.enabled = True
        config.strategy.order = ["telegram_call", "pushover"]
        for stop_after_success in (True, False):
            config.strategy.stop_after_success = stop_after_success
            manager = NotificationManager(config)
            for delivered in (True, False):
                with patch.object(
                    manager.notifiers["pushover"], "notify", return_value=delivered
                ):
                    self.assertEqual(manager.notify("x"), delivered)


class TestTestAlert(unittest.TestCase):
    def send(self, tmp, enabled=True, delivered=True):
        path = os.path.join(tmp, "state.json")
        config = AppConfig()
        config.notifications.pushover.enabled = enabled
        cockpit = MagicMock(ping_id=7)
        with patch.object(
            agent_main, "StateStore", side_effect=lambda: StateStore(path)
        ), patch(
            "agent.notifier.pushover.PushoverNotifier.notify", return_value=delivered
        ) as notify:
            agent_main._send_test_alert(cockpit, config)
        return notify, cockpit.finish_ping.call_args.args[0]

    def test_sent_once_even_if_the_report_got_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            notify, ok = self.send(tmp)
            self.assertTrue(ok)
            self.assertEqual(notify.call_args.kwargs["priority"], 1)
            notify, ok = self.send(tmp)
            self.assertTrue(ok)
            notify.assert_not_called()

    def test_failure_is_reported(self):
        for case in ({"enabled": False}, {"delivered": False}):
            with tempfile.TemporaryDirectory() as tmp:
                self.assertFalse(self.send(tmp, **case)[1])


class TestVacation(unittest.TestCase):
    def test_both_dates_included_in_agent_timezone(self):
        vacation = VacationConfig(start="2027-01-05", end="2027-01-06")
        for utc, expected in (
            ("2027-01-04T21:59", False),  # Kyiv is UTC+2 in winter
            ("2027-01-04T22:01", True),
            ("2027-01-06T21:59", True),
            ("2027-01-06T22:01", False),
        ):
            now = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)
            with patch("agent.time.window.datetime") as clock:
                clock.now.side_effect = now.astimezone
                self.assertEqual(
                    TimeWindow.is_vacation(vacation, "Europe/Kyiv"), expected, utc
                )
        self.assertFalse(TimeWindow.is_vacation(None, "Europe/Kyiv"))

    def test_dates_survive_cockpit_outage_until_cleared(self):
        vacation = VacationConfig(start="2027-01-05", end="2027-01-06")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            with patch.object(
                agent_main, "StateStore", side_effect=lambda: StateStore(path)
            ):

                def after(synced, value):
                    config = AppConfig(vacation=value)
                    agent_main._remember_vacation(MagicMock(synced=synced), config)
                    return config.vacation

                after(True, vacation)
                self.assertEqual(after(False, None), vacation)
                after(True, None)
                self.assertIsNone(after(False, None))


class TestMain(unittest.TestCase):
    def setUp(self):
        # Keep the real state.json out of these tests.
        remember = patch.object(agent_main, "_remember_vacation")
        remember.start()
        self.addCleanup(remember.stop)

    def test_vacation_reports_and_stays_quiet(self):
        with patch.object(agent_main.TimeWindow, "is_vacation", return_value=True):
            config = AppConfig(vacation={"start": "2027-01-05", "end": "2027-01-06"})
            report = RunReport()
            with patch.object(agent_main, "NotificationManager") as notifier:
                agent_main._run(config, report)
        notifier.assert_not_called()
        self.assertEqual(report.message, "on vacation until 2027-01-06")

    def run_main(self, paused, in_hours=True):
        cockpit = MagicMock(problem=None, ping_id=None)
        cockpit.sync.return_value = (AppConfig(), paused)
        with patch.object(agent_main, "load_config", return_value=AppConfig()), (
            patch.object(agent_main.CockpitClient, "from_env", return_value=cockpit)
        ), patch.object(
            agent_main.TimeWindow, "is_working_hours", return_value=in_hours
        ), patch.object(
            agent_main, "NotificationManager"
        ) as notifier:
            try:
                agent_main.main()
            except SystemExit as e:
                self.assertEqual(e.code, 0)
        notifier.assert_not_called()
        return cockpit.report.call_args.args[2].message

    def test_paused_and_off_hours_still_report(self):
        self.assertEqual(self.run_main(paused=True), "paused")
        self.assertEqual(
            self.run_main(paused=False, in_hours=False), "outside working hours"
        )


if __name__ == "__main__":
    unittest.main()
