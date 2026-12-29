"""Settings that may be changed remotely from automation-cockpit."""

from datetime import date, datetime
from typing import Dict, Mapping, Tuple

from agent.config.schema import AppConfig, VacationConfig


def _bool(value: str) -> bool:
    if value not in ("true", "false"):
        raise ValueError(f"expected true or false, got {value!r}")
    return value == "true"


def _time(value: str) -> str:
    datetime.strptime(value, "%H:%M")
    return value


def _days(value: str) -> list:
    days = [int(d) for d in value.split(",")]
    if not all(0 <= d <= 6 for d in days):
        raise ValueError(f"days must be 0-6, got {value!r}")
    return days


def apply_overrides(
    config: AppConfig, overrides: Mapping[str, str]
) -> Tuple[AppConfig, bool]:
    """Return (new config, paused). Raises ValueError if any value is unusable.

    An empty value means "use the default". The given config is not modified.
    """
    config = config.model_copy(deep=True)
    hours = config.working_hours
    pushover = config.notifications.pushover
    paused = False
    vacation = _vacation_dates(config)

    for key, value in overrides.items():
        if value == "":
            continue
        if key == "AGENT_PAUSED":
            paused = _bool(value)
        elif key == "WORKING_HOURS_START":
            hours.start = _time(value)
        elif key == "WORKING_HOURS_END":
            hours.end = _time(value)
        elif key == "WORKING_HOURS_DAYS":
            hours.days = _days(value)
        elif key in vacation:
            vacation[key] = date.fromisoformat(value).isoformat()
        elif key == "MEET_ENABLED":
            config.meet.enabled = _bool(value)
        elif key == "PUSHOVER_PRIORITY":
            if value not in ("0", "1", "2"):
                raise ValueError(f"priority must be 0-2, got {value!r}")
            pushover.priority = int(value)
        elif key == "PUSHOVER_SOUND":
            pushover.sound = value
        else:
            raise ValueError(f"unknown setting {key}")

    # An inverted window would silently mute every alert.
    if overrides and _time_key(hours.start) >= _time_key(hours.end):
        raise ValueError(f"start {hours.start} must be before end {hours.end}")

    first, last = vacation["VACATION_START"], vacation["VACATION_END"]
    if bool(first) != bool(last):
        raise ValueError("vacation needs both dates")
    if first > last:
        raise ValueError("vacation start is after its end")
    if first:
        config.vacation = VacationConfig(start=first, end=last)
    return config, paused


def _vacation_dates(config: AppConfig) -> Dict[str, str]:
    vacation = config.vacation
    return {
        "VACATION_START": vacation.start.isoformat() if vacation else "",
        "VACATION_END": vacation.end.isoformat() if vacation else "",
    }


def _time_key(value: str) -> datetime:
    return datetime.strptime(value, "%H:%M")


def describe(config: AppConfig, paused: bool) -> Dict[str, str]:
    """The settings in force, in the same format the cockpit sends them."""
    hours = config.working_hours
    pushover = config.notifications.pushover
    return {
        "AGENT_PAUSED": str(paused).lower(),
        **_vacation_dates(config),
        "WORKING_HOURS_START": _time_key(hours.start).strftime("%H:%M"),
        "WORKING_HOURS_END": _time_key(hours.end).strftime("%H:%M"),
        "WORKING_HOURS_DAYS": ",".join(str(d) for d in hours.days),
        "MEET_ENABLED": str(config.meet.enabled).lower(),
        "PUSHOVER_PRIORITY": str(pushover.priority),
        "PUSHOVER_SOUND": pushover.sound,
    }
