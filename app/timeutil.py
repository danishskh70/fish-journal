"""Business-day helpers. The shop's 'today' follows BUSINESS_TZ, not the server clock,
so a server running in UTC does not roll to the next day at 05:30 AM India time."""
import datetime as dt
from zoneinfo import ZoneInfo

from .config import settings


def business_tz() -> ZoneInfo:
    return ZoneInfo(settings.business_tz)


def today() -> dt.date:
    return dt.datetime.now(business_tz()).date()


def utcnow() -> dt.datetime:
    """Naive UTC timestamp (what every DateTime column stores)."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
