"""Проверки каркаса (задача 1.1): главная страница, SQLite в WAL, общий кэш в базе."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import connections
from django.db.utils import ConnectionHandler
from django.test import Client
from django.urls import reverse

BASE_DIR = Path(__file__).resolve().parent.parent


@pytest.mark.django_db
def test_home_page_opens(client: Client) -> None:
    response = client.get(reverse("home"))
    assert response.status_code == 200
    assert response["Content-Language"] == "ru"
    overlay = "img/misc/site-logo-easter-egg.png"
    assert response.text.count(overlay) == 1
    assert "js/home-scratch.js" in response.text
    assert '<canvas data-image="' in response.text
    login = client.get(reverse("account_login")).text
    assert overlay not in login and "js/home-scratch.js" not in login


def test_database_settings() -> None:
    db = settings.DATABASES["default"]
    assert db["ENGINE"] == "django.db.backends.sqlite3"
    assert db["OPTIONS"]["transaction_mode"] == "IMMEDIATE"
    assert db["OPTIONS"]["timeout"] == 20


def test_file_database_uses_wal(tmp_path: Path, django_db_blocker) -> None:  # noqa: ANN001
    db_file = tmp_path / "db.sqlite3"
    handler = ConnectionHandler({"default": {**settings.DATABASES["default"], "NAME": db_file}})
    connection = handler["default"]
    try:
        with django_db_blocker.unblock(), connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode")
            assert cursor.fetchone()[0] == "wal"
            cursor.execute("PRAGMA synchronous")
            assert cursor.fetchone()[0] == 1  # NORMAL
    finally:
        connection.close()
    assert db_file.exists()


def test_cache_is_shared_database_cache() -> None:
    assert settings.CACHES["default"]["BACKEND"] == "django.core.cache.backends.db.DatabaseCache"


@pytest.mark.django_db
def test_cache_table_works() -> None:
    call_command("createcachetable", verbosity=0)
    table = settings.CACHES["default"]["LOCATION"]
    assert table in connections["default"].introspection.table_names()
    cache.set("probe", 42)
    assert cache.get("probe") == 42


def test_migrate_creates_database_in_data_dir(tmp_path: Path) -> None:
    """Запуск как в контейнере: база и таблица кэша появляются в DATA_DIR."""
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_DEBUG": "0",
        "DJANGO_SECRET_KEY": "test-secret-key-for-subprocess-only",
        "DJANGO_ALLOWED_HOSTS": "example.test",
        "DATA_DIR": str(tmp_path),
    }
    for command in (["migrate", "--noinput"], ["createcachetable"]):
        subprocess.run(  # noqa: S603
            [sys.executable, "manage.py", *command],
            cwd=BASE_DIR,
            env=env,
            check=True,
            capture_output=True,
        )
    db_file = tmp_path / "db.sqlite3"
    assert db_file.exists()
    with sqlite3.connect(db_file) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert "cache_table" in tables
    assert mode == "wal"


def test_production_requires_secret_key(tmp_path: Path) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DJANGO_SECRET_KEY", "DJANGO_DEBUG"}
    }
    env |= {"DJANGO_SETTINGS_MODULE": "config.settings", "DATA_DIR": str(tmp_path)}
    result = subprocess.run(  # noqa: S603
        [sys.executable, "manage.py", "check"],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "DJANGO_SECRET_KEY is required" in result.stderr


def test_gunicorn_access_log_has_no_query_string() -> None:
    """В строке запроса бывают одноразовые коды OAuth: в журнал попадает только путь."""
    config: dict[str, object] = {}
    exec((BASE_DIR / "gunicorn.conf.py").read_text(), config)  # noqa: S102
    log_format = str(config["access_log_format"])
    assert "%(U)s" in log_format
    for unsafe in ("%(r)s", "%(q)s", "%(f)s", "%({"):
        assert unsafe not in log_format
