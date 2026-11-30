from datetime import datetime
from zoneinfo import ZoneInfo

INDIA = ZoneInfo('Asia/Kolkata')


def india_time(value):
    """Aware datetime (or its ISO string) in India time. The server and database use UTC, so use this before printing."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(INDIA)
