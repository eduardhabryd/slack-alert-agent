"""Optional link to automation-cockpit.

Alerts matter more than the cockpit: no failure here may stop the agent.
Only counts and fixed phrases are sent, never message or meeting text.
"""

import logging
import os
import platform
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from agent.config.overrides import apply_overrides, describe
from agent.config.schema import AppConfig

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10


@dataclass
class RunReport:
    """What one run found, for the cockpit."""

    message: str = "started"
    metrics: Dict[str, Any] = field(default_factory=dict)
    problems: List[str] = field(default_factory=list)


class CockpitClient:
    def __init__(self, url: str, token: str, worker_id: str = "slack-alert-agent"):
        self.url = url.rstrip("/")
        self.worker_id = worker_id
        # True once remote settings were fetched and applied in this run.
        self.synced = False
        self.problem: Optional[str] = None
        # Id of a test alert requested in the cockpit, if any.
        self.ping_id: Optional[int] = None
        self.headers = {"Authorization": f"Bearer {token}"}

    @classmethod
    def from_env(cls) -> Optional["CockpitClient"]:
        """Return a client, or None when the cockpit is not configured."""
        url = os.getenv("COCKPIT_URL", "").strip()
        token = os.getenv("COCKPIT_API_TOKEN", "").strip()
        if not url or not token:
            return None
        try:
            parsed = urlparse(url)
        except ValueError:
            logger.error("COCKPIT_URL is not a valid URL; cockpit is disabled.")
            return None
        if parsed.scheme != "https" and parsed.hostname not in (
            "localhost",
            "127.0.0.1",
        ):
            logger.error("COCKPIT_URL must use https; cockpit is disabled.")
            return None
        return cls(url, token)

    def _call(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        response = requests.request(
            method,
            f"{self.url}/api{path}",
            json=body,
            headers=self.headers,
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}")
        return response.json()

    def sync(self, config: AppConfig) -> Tuple[AppConfig, bool]:
        """Return (config, paused) with remote settings applied.

        Falls back to the given config if the cockpit is down.
        """
        result = (config, False)
        try:
            remote = self._call("GET", f"/workers/{self.worker_id}/desired-config")
            self.ping_id = remote.get("ping_id")
            saved = remote.get("saved") or {}
            try:
                result = apply_overrides(config, saved)
                self.synced = True
            except ValueError as e:
                logger.error(f"Saved cockpit settings ignored: {e}")
                self.problem = "Saved settings no longer fit the repo defaults"

            intent_id = remote.get("intent_id")
            if intent_id is None:
                return result
            ok, message = True, "applied"
            try:
                result = apply_overrides(config, {**saved, **remote["desired"]})
                self.synced, self.problem = True, None
            except ValueError as e:
                ok, message = False, f"rejected: {e}"
            logger.info(f"Cockpit change #{intent_id}: {message}")
            self._call(
                "POST",
                "/apply-result",
                {
                    "intent_id": intent_id,
                    "worker_id": self.worker_id,
                    "ok": ok,
                    "message": message,
                    "applied": remote["desired"] if ok else {},
                },
            )
            if not ok:
                # The cockpit UI shows events, not the result of a change.
                self.send_event(f"Settings change {message}")
        except Exception as e:
            logger.warning(f"Cockpit sync failed ({type(e).__name__}); continuing.")
        return result

    def report(self, config: AppConfig, paused: bool, report: RunReport) -> None:
        """Send the heartbeat for this run."""
        message = report.message
        if report.problems:
            message = "; ".join(report.problems)
        try:
            self._call(
                "POST",
                "/heartbeat",
                {
                    "worker_id": self.worker_id,
                    "kind": "cron_agent",
                    "mode": "live",
                    "health": "degraded" if report.problems else "ok",
                    "host": (
                        "github-actions"
                        if os.getenv("GITHUB_ACTIONS")
                        else platform.node()
                    ),
                    "metrics": report.metrics,
                    "observed_config": describe(config, paused),
                    "message": message,
                },
            )
        except Exception as e:
            logger.warning(f"Cockpit heartbeat failed ({type(e).__name__}).")

    def finish_ping(self, ok: bool, message: str) -> None:
        """Tell the cockpit how the requested test alert went."""
        try:
            self._call(
                "POST",
                "/ping-result",
                {
                    "ping_id": self.ping_id,
                    "worker_id": self.worker_id,
                    "ok": ok,
                    "message": message,
                },
            )
        except Exception as e:
            logger.warning(f"Cockpit ping result failed ({type(e).__name__}).")

    def send_event(self, title: str) -> bool:
        """Add an entry to the cockpit log. Returns True on success."""
        try:
            self._call(
                "POST",
                "/events",
                {"worker_id": self.worker_id, "level": "error", "title": title},
            )
            return True
        except Exception as e:
            logger.warning(f"Cockpit event failed ({type(e).__name__}).")
            return False
