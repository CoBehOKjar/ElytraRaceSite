"""Продакшен-настройки со сборкой статики во временном каталоге теста."""

from config.settings import *  # noqa: F403

STATIC_ROOT = DATA_DIR / "staticfiles"  # noqa: F405
