import logging
import sys
import os

# Add project root to sys.path to allow running directly
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.cockpit.client import CockpitClient, RunReport
from agent.config.loader import load_config
from agent.config.schema import AppConfig, VacationConfig
from agent.time.window import TimeWindow
from agent.mail.gmail_client import GmailAuthError, GmailClient
from agent.mail.filters import MeetFilter
from agent.notifier.manager import NotificationManager
from agent.notifier.pushover import PushoverNotifier
from agent.state.store import StateStore
from agent.logs.setup import setup_logging
from agent.slack.client import SlackSessionClient

logger = logging.getLogger(__name__)

TEST_ALERT_MESSAGE = "Test from automation-cockpit: alerts reach this phone."
GMAIL_AUTH_OPS_KEY = "gmail_auth"
GMAIL_AUTH_OPS_MESSAGE = (
    "CRITICAL: Gmail OAuth refresh token expired/revoked. "
    "Renew GMAIL_REFRESH_TOKEN (generate_token.py)."
)


def _send_gmail_auth_ops_alert(
    notifier_manager: NotificationManager, state: StateStore
) -> None:
    """Light Pushover for stale Gmail OAuth, at most once per 24h."""
    if not state.should_send_ops_alert(GMAIL_AUTH_OPS_KEY, cooldown_hours=24):
        logger.info("Gmail auth ops alert suppressed (cooldown < 24h).")
        return

    pushover = notifier_manager.notifiers.get("pushover")
    if pushover is None:
        logger.error("Pushover notifier missing; cannot send Gmail auth ops alert.")
        return

    sent = pushover.notify(
        GMAIL_AUTH_OPS_MESSAGE,
        priority=0,
        sound="pushover",
    )
    if sent:
        state.mark_ops_alert_sent(GMAIL_AUTH_OPS_KEY)
        logger.info("Gmail auth ops alert sent (light Pushover).")
    else:
        logger.error("Failed to send Gmail auth ops alert via Pushover.")


def main():
    # 1. Load Config
    try:
        config = load_config()
    except Exception as e:
        # Fallback logging if config load fails
        logging.basicConfig(level=logging.INFO)
        logging.critical(f"Failed to load config: {e}")
        sys.exit(1)

    # 2. Setup Logging
    setup_logging(config.logging)
    logger.info("Agent starting...")

    # 3. Take remote settings from the cockpit, if one is configured
    cockpit = CockpitClient.from_env()
    paused = False
    if cockpit:
        config, paused = cockpit.sync(config)
        _remember_vacation(cockpit, config)
        if cockpit.ping_id is not None:
            _send_test_alert(cockpit, config)

    report = RunReport()
    if cockpit and cockpit.problem:
        report.problems.append(cockpit.problem)
    try:
        if paused:
            logger.info("Paused from the cockpit. Exiting.")
            report.message = "paused"
            return
        _run(config, report)
    finally:
        if cockpit:
            _send_problem_events(cockpit, report)
            cockpit.report(config, paused, report)


def _remember_vacation(cockpit: CockpitClient, config: AppConfig) -> None:
    """Keep the vacation dates, so a cockpit outage does not ring on vacation."""
    try:
        state = StateStore()
        if cockpit.synced:
            current = config.vacation
            dates = current.model_dump(mode="json") if current else None
            if dates != state.vacation:
                state.vacation = dates
                state.save()
        elif state.vacation:
            config.vacation = VacationConfig(**state.vacation)
    except Exception as e:
        logger.warning(f"Could not restore vacation dates ({type(e).__name__}).")


def _send_test_alert(cockpit: CockpitClient, config: AppConfig) -> None:
    """Send the test alert asked for in the cockpit, even off hours or paused."""
    try:
        pushover = PushoverNotifier(config.notifications.pushover)
        state = StateStore()
        key = f"ping:{cockpit.ping_id}"
        if not pushover.config.enabled:
            ok, message = False, "Pushover is turned off in config.yaml"
        elif not state.should_send_ops_alert(key):
            ok, message = True, "sent"  # sent before, but the report got lost
        else:
            # High, not emergency: a test should ring once, not until confirmed.
            ok = pushover.notify(TEST_ALERT_MESSAGE, priority=1)
            message = "sent" if ok else "Pushover did not accept the message"
            if ok:
                state.mark_ops_alert_sent(key)
        cockpit.finish_ping(ok, message)
    except Exception as e:
        logger.warning(f"Test alert failed ({type(e).__name__}).")


def _send_problem_events(cockpit: CockpitClient, report: RunReport) -> None:
    """Log each problem in the cockpit at most once per 24h."""
    if not report.problems:
        return
    state = StateStore()
    for problem in report.problems:
        key = f"cockpit_event:{problem}"
        if state.should_send_ops_alert(key) and cockpit.send_event(problem):
            state.mark_ops_alert_sent(key)


def _run(config: AppConfig, report: RunReport) -> None:
    if TimeWindow.is_vacation(config.vacation, config.working_hours.timezone):
        # No dates here: Actions logs of a public repo are public.
        logger.info("On vacation. Exiting.")
        report.message = f"on vacation until {config.vacation.end}"
        return

    # Check Time Window
    if not TimeWindow.is_working_hours(config.working_hours):
        logger.info("Outside working hours. Exiting.")
        report.message = "outside working hours"
        sys.exit(0)

    # 4. Initialize Components
    try:
        notifier_manager = NotificationManager(config.notifications)
        state = (
            StateStore()
        )  # State might not be needed for API mode if we just want current status, but useful for dedup logic if we want to add it later.
        # For now, API mode alerts on count > 0.

        messages_to_notify = []

        # --- 4a. Slack API Check ---
        if config.slack and config.slack.token:
            logger.info("Checking Slack API...")
            try:
                slack_client = SlackSessionClient(
                    token=config.slack.token,
                    cookie=config.slack.cookie,
                    workspace_url=config.slack.workspace_url,
                )

                result = slack_client.get_unread_count()
                unread_count = result["unread_count"]
                logger.info(f"Unread Slack messages: {unread_count}")
                report.metrics["unread_slack"] = unread_count

                if unread_count > 0:
                    messages_to_notify.append(
                        f"You have {unread_count} unread Slack messages."
                    )
            except PermissionError:
                logger.critical("Slack session token expired!")
                report.problems.append("Slack session token expired")
                messages_to_notify.append("CRITICAL: Slack session token expired.")
            except Exception as e:
                logger.error(f"Slack check failed: {e}")
                report.problems.append("Slack check failed")

        # --- 4b. Google Meet Check ---
        if config.meet and config.meet.enabled:
            logger.info("Checking Gmail for Meet invitations...")
            try:
                gmail = GmailClient()
                gmail.connect()

                meet_filter = MeetFilter(config.meet)

                # Fetching ALL emails from the configured sender (persistent alert mode)
                emails = gmail.get_emails(
                    sender_filter=config.meet.sender, only_unread=False
                )
                meet_notifications = meet_filter.filter_and_parse(emails)
                report.metrics["meet_events"] = len(meet_notifications)

                if meet_notifications:
                    count = len(meet_notifications)
                    logger.info(f"Found {count} Meet notifications.")
                    # Create a summary message
                    titles = [n.title for n in meet_notifications[:3]]  # First 3
                    msg = f"Found {count} Google Meet events: " + ", ".join(titles)
                    messages_to_notify.append(msg)
                else:
                    logger.info("No Meet notifications found.")
            except GmailAuthError as e:
                logger.error(f"Meet check failed (Gmail auth): {e}")
                report.problems.append("Gmail sign-in expired")
                _send_gmail_auth_ops_alert(notifier_manager, state)
            except Exception as e:
                logger.error(f"Meet check failed: {e}")
                report.problems.append("Meet check failed")

        # --- 5. Notify ---
        if messages_to_notify:
            logger.info("Alerts triggered. Sending notifications...")
            full_message = "\n".join(messages_to_notify)

            # If we utilize the configured message from config, we might override it or append to it.
            # config.notifications.telegram.call.message is usually static.
            # Let's try to use the dynamic message if the notifier supports it,
            # but for safety (CallMeBot limitation might be length), we keep it short or combine.

            # Note: The original code used config.notifications.telegram.call.message.
            # We should probably pass the specific message to the notifier if possible.
            # The NotificationManager.notify(message) signature accepts a string.

            if notifier_manager.notify(full_message):
                logger.info("Notifications sent successfully.")
                report.message = "alert sent"
            else:
                logger.error("Failed to notify.")
                report.problems.append("Alert could not be delivered")
                sys.exit(1)
        else:
            logger.info("No alerts needed.")
            report.message = "nothing new"

        # Persist state so Actions cache always has a state.json to save
        state.save()

    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        report.problems.append("Agent crashed, see the run log")
        # Attempt to send a critical alert via Pushover if possible
        try:
            # We need to initialize notifier just for this if not already done,
            # but usually it dies before loop. If it dies inside loop, notifier_manager exists.
            # Safety check:
            if "notifier_manager" in locals():
                notifier_manager.notify(f"CRITICAL AGENT ERROR: {e}")
            else:
                # Try to load minimal config to send alert?
                # Or just rely on logs. For now, let's try to reuse if available.
                pass
        except:
            pass

        sys.exit(1)


if __name__ == "__main__":
    main()
