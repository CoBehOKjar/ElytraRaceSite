"""Настройки для pytest: локальный режим без внешних секретов."""

import os
import tempfile

os.environ.setdefault("DJANGO_DEBUG", "1")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="elytrarace-test-"))

from config.settings import *  # noqa: E402, F403

# Манифест статики требует collectstatic, в тестах он не нужен.
STORAGES = {
    **STORAGES,  # noqa: F405
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Тестовое Discord-приложение: запросы к Discord в тестах подменяются.
SOCIALACCOUNT_PROVIDERS = {
    "discord": {
        "SCOPE": ["identify"],
        "APPS": [{"client_id": "test-client-id", "secret": "test-client-secret"}],
    }
}

# Для одновременных запросов нужны файловые блокировки SQLite и WAL.
_test_db_dir = tempfile.TemporaryDirectory(prefix="elytrarace-db-")
DATABASES["default"]["TEST"] = {  # noqa: F405
    "NAME": os.path.join(_test_db_dir.name, "test.sqlite3"),
}
