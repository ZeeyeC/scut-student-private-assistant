"""Current time in the active profile's IANA time zone."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class TimeUnavailable(RuntimeError):
    pass


def current_time(timezone: str) -> dict:
    try:
        timestamp = datetime.now(ZoneInfo(timezone))
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise TimeUnavailable("本机时间查询失败，请检查设置中的时区。") from exc
    today = timestamp.date()
    return {
        "datetime": timestamp.isoformat(timespec="seconds"),
        "timezone": timezone,
        "is_dst": bool(timestamp.dst()),
        "source": "local-clock",
        "today": today.isoformat(),
        "yesterday": (today - timedelta(days=1)).isoformat(),
        "tomorrow": (today + timedelta(days=1)).isoformat(),
    }
