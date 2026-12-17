"""Время событий хранится целым числом: UNIX timestamp в секундах."""

import time


def now_ts() -> int:
    """Текущее время, UNIX timestamp в секундах."""
    return int(time.time())
