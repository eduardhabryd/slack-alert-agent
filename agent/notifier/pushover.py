import requests
import logging
from typing import Optional
from agent.notifier.base import Notifier
from agent.config.schema import PushoverConfig

logger = logging.getLogger(__name__)


class PushoverNotifier(Notifier):
    def __init__(self, config: PushoverConfig):
        self.config = config
        self.url = "https://api.pushover.net/1/messages.json"

    def notify(
        self,
        message: str,
        *,
        priority: Optional[int] = None,
        sound: Optional[str] = None,
    ) -> bool:
        if not self.config.enabled:
            logger.info("Pushover disabled by config.")
            return True  # Not an failure, just skipped.

        if not self.config.user_key or not self.config.api_token:
            logger.error("Pushover user_key or api_token missing.")
            return False

        if priority is None:
            effective_priority = self.config.priority
        else:
            effective_priority = priority
        if sound is None:
            effective_sound = self.config.sound
        else:
            effective_sound = sound

        payload = {
            "token": self.config.api_token,
            "user": self.config.user_key,
            "message": message,
            "priority": effective_priority,
            "sound": effective_sound,
        }
        # Emergency priority requires retry/expire; omit for light alerts.
        if effective_priority == 2:
            payload["retry"] = self.config.retry
            payload["expire"] = self.config.expire

        try:
            logger.info(
                "Sending Pushover notification (Priority: %s)...",
                effective_priority,
            )
            response = requests.post(self.url, data=payload, timeout=10)

            if response.status_code == 200:
                logger.info("Pushover notification sent successfully.")
                return True
            logger.error(
                "Failed to send Pushover. Status: %s, Body: %s",
                response.status_code,
                response.text,
            )
            return False
        except Exception as e:
            logger.exception("Error making request to Pushover: %s", e)
            return False
