import pytest
from django.test import Client
from django.urls import reverse

from tests.factories import make_season

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "discord,github", [(True, True), (True, False), (False, True), (False, False)]
)
def test_footer_links(client: Client, settings, discord: bool, github: bool) -> None:
    invite = "https://discord.gg/example"
    repository = "https://github.com/example/project"
    settings.DISCORD_INVITE_URL = invite if discord else None
    settings.GITHUB_URL = repository if github else None
    footer = client.get(reverse("home")).content.decode().split("<footer")[1]
    assert "ElytraRace - неофициальный фанатский проект." in footer
    assert 'Сайт не связан с ТОО "PepeLand (ПепеЛэнд)".<br>' in footer
    assert (
        '<span lang="en">Not an official Minecraft product. We are in no way affiliated with '
        "or endorsed by Mojang Synergies AB, Microsoft Corporation or other rightsholders.</span>"
    ) in footer
    assert (f'href="{invite}"' in footer) == discord
    assert ("img/logos/discord-branding.svg" in footer) == discord
    assert (f'href="{repository}"' in footer) == github
    assert ("img/logos/github-branding.svg" in footer) == github
    assert 'href=""' not in footer
    assert 'data-flash="Какое соглашение?">Пользовательское соглашение</button>' in footer
    assert 'data-flash="Какой конфиденциальности?">Политика конфиденциальности</button>' in footer
    assert "js/footer.js" in footer


@pytest.mark.parametrize(
    ("code", "title"),
    [(400, "Некорректный запрос"), (403, "Доступ запрещён"), (404, "Страница не найдена")],
)
def test_public_error_pages(settings, code: int, title: str) -> None:
    settings.DEBUG = False
    client = Client(enforce_csrf_checks=True)
    if code == 400:
        response = client.get("/", HTTP_HOST="private.invalid")
    elif code == 403:
        response = client.post(reverse("save_notify_channel"))
    else:
        response = client.get("/private-path/")
    assert response.status_code == code
    html = response.content.decode()
    assert f'<div class="error-page__art" aria-hidden="true">{code}</div>' in html
    assert f"<h1>{title}</h1>" in html and "<footer" in html
    for detail in ("private.invalid", "private-path", "Traceback", "CSRF cookie", "URLconf"):
        assert detail not in html


def test_archived_season_looks_like_missing_season(client: Client, settings) -> None:
    settings.DEBUG = False
    season = make_season(name="Hidden season", archived_at=1)
    pages = []
    for pk in (season.pk, season.pk + 1):
        response = client.get(reverse("season_detail", args=[pk]))
        assert response.status_code == 404
        html = response.content.decode()
        assert season.name not in html and "Season matching query" not in html
        pages.append(html.split("<main")[1].split("</main>")[0])
    assert pages[0] == pages[1]
