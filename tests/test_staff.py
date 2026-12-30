import pytest
from django.test import Client
from django.urls import reverse

from tests.factories import make_user

pytestmark = pytest.mark.django_db

TABS = {
    "moderation": ("Модерация", "Читать журнал действий."),
    "events": ("Сезоны и гонки", "Создавать сезоны и гонки, менять их настройки и статусы."),
    "api_keys": ("API-ключи", "Создать API-ключ"),
    "access": ("Роли и архив", "Назначать роли пользователям сайта."),
}


def test_guest_has_no_staff_links_or_access(client: Client) -> None:
    assert "/staff/" not in client.get("/").content.decode()
    for name in TABS:
        url = reverse(f"staff:{name}")
        response = client.get(url)
        assert response.status_code == 302
        assert response.url == f"{reverse('account_login')}?next={url}"


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        ("player", set()),
        ("helper", {"moderation"}),
        ("organizer", {"moderation", "events"}),
        ("admin", {"moderation", "events", "access", "api_keys"}),
    ],
)
def test_staff_navigation_and_access(client: Client, role: str, allowed: set[str]) -> None:
    client.force_login(make_user(role=role))
    home = client.get("/").content.decode()
    assert home.count('href="/staff/">Управление</a>') == (2 if allowed else 0)

    for name, (_, description) in TABS.items():
        url = reverse(f"staff:{name}")
        response = client.get(url)
        if name not in allowed:
            assert response.status_code == 403
            assert client.post(url, headers={"HX-Request": "true"}).status_code == 403
            continue

        assert response.status_code == 200
        html = response.content.decode()
        assert html.count('href="/staff/" aria-current="page">Управление</a>') == 2
        assert description in html
        menu = html.split('<nav class="staff-tabs"')[1].split("</nav>")[0]
        assert menu.count('aria-current="page"') == 1
        assert f'href="{url}" aria-current="page"' in menu
        for tab, (label, _) in TABS.items():
            assert (label in menu) == (tab in allowed)
            assert (reverse(f"staff:{tab}") in menu) == (tab in allowed)
