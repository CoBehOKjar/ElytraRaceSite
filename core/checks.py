"""Дополнительные проверки настроек для запуска за HTTPS-прокси."""

from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error


def _https_origin(value: str) -> bool:
    try:
        origin = urlsplit(value)
        # При обращении к port проверяется и допустимый диапазон.
        return bool(
            origin.scheme == "https"
            and origin.hostname
            and origin.hostname != "*"
            and origin.username is None
            and origin.port != 0
            and not origin.path
            and not origin.query
            and not origin.fragment
        )
    except ValueError:
        return False


def check_production_origins(**kwargs: object) -> list[Error]:
    errors = []
    if not settings.ALLOWED_HOSTS or "*" in settings.ALLOWED_HOSTS:
        errors.append(Error("Set DJANGO_ALLOWED_HOSTS to explicit host names.", id="core.E001"))
    origins = settings.CSRF_TRUSTED_ORIGINS
    if not origins or not all(_https_origin(value) for value in origins):
        errors.append(Error("Set DJANGO_CSRF_TRUSTED_ORIGINS to HTTPS origins.", id="core.E002"))
    return errors
