"""Проверки переводов и вёрстки (задача 1.2)."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import translation

BASE_DIR = Path(__file__).resolve().parent.parent
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
# Комментарии шаблонов на русском допустимы: в выдачу они не попадают.
TEMPLATE_COMMENT = re.compile(r"{#.*?#}|{% comment %}.*?{% endcomment %}", re.DOTALL)


def project_templates() -> list[Path]:
    dirs = [Path(d) for d in settings.TEMPLATES[0]["DIRS"]]
    dirs += [p for p in BASE_DIR.glob("*/templates") if p.is_dir()]
    return sorted({t for d in dirs for t in d.rglob("*.html")})


def test_russian_is_the_only_language() -> None:
    assert settings.LANGUAGE_CODE == "ru"
    assert [code for code, _ in settings.LANGUAGES] == ["ru"]


def test_russian_catalog_is_compiled() -> None:
    with translation.override("ru"):
        assert translation.gettext("Elytra races") == "Гонки на элитрах"


@pytest.mark.parametrize("template", project_templates(), ids=lambda p: p.name)
def test_templates_have_no_bare_russian_text(template: Path) -> None:
    text = TEMPLATE_COMMENT.sub("", template.read_text(encoding="utf-8"))
    found = [
        f"{number}: {line.strip()}"
        for number, line in enumerate(text.splitlines(), start=1)
        if CYRILLIC.search(line)
    ]
    assert not found, "Русский текст вне системы переводов:\n" + "\n".join(found)


@pytest.mark.django_db
def test_home_page_is_translated_and_mobile_ready(client: Client) -> None:
    response = client.get(reverse("home"))
    html = response.content.decode()
    assert '<html lang="ru">' in html
    assert "Гонки на элитрах" in html
    assert 'name="viewport" content="width=device-width, initial-scale=1"' in html
    assert "css/site.css" in html
