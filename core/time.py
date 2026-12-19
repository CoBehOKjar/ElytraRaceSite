"""Время событий хранится целым числом: UNIX timestamp в секундах."""

import time
from functools import cache
from zoneinfo import available_timezones


def now_ts() -> int:
    """Текущее время, UNIX timestamp в секундах."""
    return int(time.time())


@cache
def supported_timezones() -> frozenset[str]:
    return frozenset(available_timezones())


def valid_timezone(name: str) -> bool:
    return len(name) <= 64 and name in supported_timezones()
