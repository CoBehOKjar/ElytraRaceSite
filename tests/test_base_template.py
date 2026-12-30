"""Проверки базового шаблона (задача 1.3): шапка, меню, сообщения, HTMX."""

import re

import pytest
from django.contrib.staticfiles import finders
from django.test import Client
from django.urls import reverse

pytestmark = [pytest.mark.django_db, pytest.mark.urls("tests.urls")]

HTMX = {"HX-Request": "true"}


def test_page_has_header_menu_and_htmx(client: Client) -> None:
    html = client.get(reverse("home")).content.decode()
    assert 'class="site-header"' in html
    assert '<a class="brand" href="/">ElytraRace</a>' in html
    assert re.search(r'<a href="/" aria-current="page">Главная</a>', html)
    assert 'id="messages"' in html
    assert "vendor/htmx/htmx-2.0.11.min.js" in html


def test_other_pages_reuse_base_template(client: Client) -> None:
    html = client.get(reverse("test-page")).content.decode()
    assert 'class="site-header"' in html
    assert '<p id="target">page</p>' in html
    # Главная в меню не отмечена текущей на чужой странице.
    assert 'aria-current="page"' not in html


def test_htmx_script_is_vendored() -> None:
    assert finders.find("vendor/htmx/htmx-2.0.11.min.js")


def test_csrf_token_is_sent_in_htmx_header(client: Client) -> None:
    html = client.get(reverse("home")).content.decode()
    match = re.search(r"""<body hx-headers='\{"X-CSRFToken": "(\w+)"\}'>""", html)
    assert match, "hx-headers с CSRF-токеном не найден"


def test_htmx_post_passes_csrf_with_header() -> None:
    client = Client(enforce_csrf_checks=True)
    html = client.get(reverse("home")).content.decode()
    token = re.search(r'"X-CSRFToken": "(\w+)"', html).group(1)
    url = reverse("test-fragment")
    assert client.post(url, headers=HTMX).status_code == 403
    assert client.post(url, headers={**HTMX, "X-CSRFToken": token}).status_code == 200


@pytest.mark.parametrize("htmx", [False, True])
def test_flash_is_a_direct_child_of_messages(client: Client, htmx: bool) -> None:
    response = (
        client.post(reverse("test-fragment"), headers=HTMX)
        if htmx
        else client.get(reverse("test-message"))
    )
    assert re.search(
        r'<div id="messages" class="messages container"[^>]*>\s*'
        r'<div class="message message--success"\s+role="status">\s*Saved\s*</div>',
        response.content.decode(),
    )


def test_messages_are_shown_on_full_page(client: Client) -> None:
    html = client.get(reverse("test-message")).content.decode()
    assert 'class="message message--success"' in html
    assert "Saved" in html
    assert "hx-swap-oob" not in html


def test_htmx_response_gets_messages_out_of_band(client: Client) -> None:
    response = client.post(reverse("test-fragment"), headers=HTMX)
    html = response.content.decode()
    assert html.startswith('<p id="target">fragment</p>')
    assert 'id="messages"' in html
    assert 'hx-swap-oob="true"' in html
    assert "Saved" in html
    # Показанное сообщение не повторяется на следующей странице.
    assert "Saved" not in client.get(reverse("test-page")).content.decode()


def test_htmx_response_without_messages_is_untouched(client: Client) -> None:
    response = client.get(reverse("test-fragment"), headers=HTMX)
    assert response.content.decode() == '<p id="target">fragment</p>'


def test_regular_request_is_not_treated_as_htmx(client: Client) -> None:
    response = client.post(reverse("test-fragment"))
    assert response.content.decode() == '<p id="target">fragment</p>'
