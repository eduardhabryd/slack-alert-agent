import json
import os
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set

logger = logging.getLogger(__name__)

STATE_FILE = "state.json"


class StateStore:
    def __init__(self, file_path: str = STATE_FILE):
        self.file_path = file_path
        self.processed_ids: Set[str] = set()
        self.ops_alerts: Dict[str, str] = {}
        self.vacation: Optional[Dict[str, str]] = None
        self.load()

    def load(self):
        """Load state from JSON file."""
        if not os.path.exists(self.file_path):
            logger.info("No state file found. Starting fresh.")
            return

        try:
            with open(self.file_path, "r") as f:
                data = json.load(f)
                self.processed_ids = set(data.get("processed_ids", []))
                self.vacation = data.get("vacation")
                raw_ops = data.get("ops_alerts", {})
                if isinstance(raw_ops, dict):
                    self.ops_alerts = dict(raw_ops)
                else:
                    self.ops_alerts = {}
            logger.info(
                "Loaded %s processed IDs and %s ops alert timestamps.",
                len(self.processed_ids),
                len(self.ops_alerts),
            )
        except Exception as e:
            logger.error(f"Failed to load state: {e}")

    def save(self):
        """Save state to JSON file."""
        try:
            data = {
                "processed_ids": list(self.processed_ids),
                "ops_alerts": self.ops_alerts,
                "vacation": self.vacation,
            }
            with open(self.file_path, "w") as f:
                json.dump(data, f, indent=2)
            logger.info("State saved.")
        except Exception as e:
            logger.error(f"Failed to save state: {e}")

    def is_processed(self, email_id: str) -> bool:
        return email_id in self.processed_ids

    def add_processed(self, email_ids: List[str]):
        if not email_ids:
            return
        self.processed_ids.update(email_ids)
        self.save()

    def should_send_ops_alert(
        self,
        key: str,
        cooldown_hours: int = 24,
    ) -> bool:
        """Return True if no alert for key within cooldown_hours."""
        raw = self.ops_alerts.get(key)
        if not raw:
            return True
        try:
            last_sent = datetime.fromisoformat(raw)
            if last_sent.tzinfo is None:
                last_sent = last_sent.replace(tzinfo=timezone.utc)
        except ValueError:
            logger.warning(
                "Bad ops_alerts timestamp for %r: %r",
                key,
                raw,
            )
            return True
        elapsed = datetime.now(timezone.utc) - last_sent
        return elapsed >= timedelta(hours=cooldown_hours)

    def mark_ops_alert_sent(self, key: str):
        """Record that an ops alert was sent now (UTC) and persist."""
        self.ops_alerts[key] = datetime.now(timezone.utc).isoformat()
        self.save()
