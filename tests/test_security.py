"""Проверка сайта за HTTPS-прокси и общего лимита реальных процессов Gunicorn."""

import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import django
import httpx
import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.checks import Tags, run_checks
from django.core.management import call_command
from django.test import Client
from django.urls import URLResolver, get_resolver


@pytest.mark.parametrize(
    ("hosts", "origins", "errors"),
    [
        ([], [], {"core.E001", "core.E002"}),
        (["*"], ["https://race.test"], {"core.E001"}),
        (["race.test"], ["http://race.test"], {"core.E002"}),
        (["race.test"], ["https://race.test/path"], {"core.E002"}),
        (["race.test"], ["https://race.test"], set()),
    ],
)
def test_deploy_checks(settings, hosts: list[str], origins: list[str], errors: set[str]) -> None:
    settings.ALLOWED_HOSTS = hosts
    settings.CSRF_TRUSTED_ORIGINS = origins
    issues = run_checks(tags=[Tags.security], include_deployment_checks=True)
    assert {issue.id for issue in issues if issue.id.startswith("core.")} == errors


def test_site_views_require_csrf() -> None:
    assert "django.middleware.csrf.CsrfViewMiddleware" in settings.MIDDLEWARE
    pending = list(get_resolver().url_patterns)
    while pending:
        route = pending.pop()
        if isinstance(route, URLResolver):
            pending.extend(route.url_patterns)
        elif route.callback.__module__.split(".")[0] in {
            "accounts",
            "teams",
            "seasons",
            "core",
            "scores",
        }:
            assert not getattr(route.callback, "csrf_exempt", False), route.name


def test_api_routes_require_key_permissions_and_throttle() -> None:
    from api.access import ApiKeyPermission, ApiKeyThrottle
    from api.authentication import ApiKeyAuthentication
    from api.urls import urlpatterns

    for route in urlpatterns:
        view = route.callback.cls(**route.callback.initkwargs)
        assert [type(auth) for auth in view.get_authenticators()] == [ApiKeyAuthentication]
        assert [type(permission) for permission in view.get_permissions()] == [ApiKeyPermission]
        assert [type(throttle) for throttle in view.get_throttles()] == [ApiKeyThrottle]


def test_production_gunicorn() -> None:
    # Не используем основную БД, .env, действующие сессии и ключи.
    with tempfile.TemporaryDirectory(prefix="elytra-web-") as directory:
        subprocess.run(  # noqa: S603
            [sys.executable, "-m", "tests.test_security"],
            env={
                "PATH": os.environ["PATH"],
                "DATA_DIR": directory,
                "DJANGO_SETTINGS_MODULE": "tests.production_settings",
                "DJANGO_DEBUG": "0",
                "DJANGO_ALLOWED_HOSTS": "race.test",
                "DJANGO_CSRF_TRUSTED_ORIGINS": "https://race.test",
                "DJANGO_SECRET_KEY": secrets.token_urlsafe(64),
            },
            check=True,
            timeout=60,
        )


def exercise_workers(client: httpx.Client, secret: str) -> None:
    search = "/profile/minecraft/search/"
    redirect = client.get("/")
    assert redirect.status_code == 301 and redirect.headers["Location"] == "https://race.test/"
    client.headers["X-Forwarded-Proto"] = "https"
    assert client.get("/", headers={"Host": "invalid.test"}).status_code == 400
    page = client.get("/profile/")
    assert page.status_code == 200
    icon = re.search(r'<link rel="icon" type="image/png" sizes="64x64" href="([^"]+)">', page.text)
    assert icon and icon[1].startswith("/static/img/icons/site-icon.")
    image = client.get(icon[1])
    assert image.status_code == 200 and image.headers["Content-Type"] == "image/png"
    assert image.content == (settings.BASE_DIR / "static/img/icons/site-icon.png").read_bytes()
    assert page.headers["Strict-Transport-Security"].startswith("max-age=31536000")
    assert page.cookies.get("csrftoken")
    assert "Secure" in page.headers["set-cookie"]
    assert "hx-headers=" in page.text and "X-CSRFToken" in page.text
    # До прокси браузер использует HTTPS, до Gunicorn запрос идёт по локальному сокету.
    csrf = page.cookies["csrftoken"]
    client.headers["Cookie"] = f"sessionid={client.cookies['sessionid']}; csrftoken={csrf}"
    client.headers["Origin"] = "https://race.test"
    assert client.post(search, headers={"HX-Request": "true"}).status_code == 403
    client.headers["X-CSRFToken"] = csrf
    assert client.post(search, headers={"Origin": "https://other.test"}).status_code == 403
    assert client.post("/api/v1/races/1/results").status_code == 401
    client.headers["HX-Request"] = "true"

    def lookup(_: int) -> int:
        return client.post(search, data={"nickname": "SkyPilot"}).status_code

    def api_request(_: int) -> int:
        response = client.get("/api/v1", headers={"Authorization": f"Bearer {secret}"})
        if response.status_code == 429:
            assert 0 < int(response.headers["Retry-After"]) <= 60
        return response.status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert Counter(pool.map(lookup, range(12))) == {200: 10, 429: 2}
        assert Counter(pool.map(api_request, range(63))) == {200: 60, 429: 3}


def run_server_test() -> None:
    django.setup()
    from accounts.mojang import Profile
    from core.services import create_api_key
    from tests.factories import make_user

    assert not settings.DEBUG and settings.SESSION_COOKIE_SECURE and settings.CSRF_COOKIE_SECURE
    call_command("migrate", interactive=False, verbosity=0)
    call_command("createcachetable", verbosity=0)
    call_command("collectstatic", interactive=False, verbosity=0)
    actor = make_user(role="organizer")
    key, secret = create_api_key(actor=actor, name="Test", can_read=True, can_write_scores=False)
    browser = Client()
    browser.force_login(actor)
    cache.set("mojang:name:skypilot", Profile("a" * 32, "SkyPilot"))
    socket = settings.DATA_DIR / "gunicorn.sock"
    log = settings.DATA_DIR / "workers.log"
    command = [
        sys.executable,
        "-m",
        "gunicorn",
        "config.wsgi:application",
        "--no-control-socket",
        "--bind",
        f"unix:{socket}",
        "--config",
        "tests/gunicorn_conf.py",
        "--access-logfile",
        str(log),
        "--access-logformat",
        "%(p)s %(U)s %(s)s",
    ]
    with subprocess.Popen(command) as server:  # noqa: S603
        try:
            for _ in range(100):
                if socket.exists() or server.poll() is not None:
                    break
                time.sleep(0.05)
            assert server.poll() is None and socket.exists()
            with httpx.Client(
                transport=httpx.HTTPTransport(uds=str(socket)),
                base_url="http://race.test",
                cookies={"sessionid": browser.cookies["sessionid"].value},
                timeout=10,
            ) as client:
                exercise_workers(client, secret)
        finally:
            server.terminate()
            server.wait(timeout=10)
    assert len(cache.get(f"minecraft:searches:{actor.pk}")) == 10
    assert len(cache.get(f"throttle_api_key_{key.pk}")) == 60
    lines = [line.split() for line in log.read_text().splitlines()]
    for path in ("/profile/minecraft/search/", "/api/v1"):
        workers = {pid for pid, route, status in lines if route == path and status == "200"}
        print(f"{path} — {len(workers)} workers")
        assert len(workers) == 3, path


if __name__ == "__main__":
    run_server_test()
