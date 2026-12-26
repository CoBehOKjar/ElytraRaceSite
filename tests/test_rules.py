from collections.abc import Callable
from contextlib import AbstractContextManager
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog, RulesVersion
from core.services import publish_rules
from core.templatetags.rules_markup import rules_markdown
from tests.factories import make_account, make_user

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", [None, "player", "helper"])
def test_rules_read_only(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    page = client.get(reverse("rules")).text
    assert "Регламент ещё не опубликован" in page
    assert reverse("rules_history") in page
    assert reverse("rules_edit") not in page
    assert reverse("rules") in client.get(reverse("home")).text
    assert client.get(reverse("rules_history")).status_code == 200
    edit = reverse("rules_edit")
    status = 403 if role else 302
    assert client.get(edit).status_code == status
    assert client.post(edit, {"body": "x", "base_version": 0}).status_code == status
    assert not RulesVersion.objects.exists()


@pytest.mark.parametrize("role", ["organizer", "admin"])
def test_publish_and_history(client: Client, role: str) -> None:
    author = make_user(role=role, display_name="Совёнок 🌸ܓ")
    client.force_login(author)
    edit = reverse("rules_edit")
    assert edit in client.get(reverse("rules")).text
    assert client.get(edit).context["form"].initial["base_version"] == 0
    data = {"body": "# Start\r\n**old**\r\n<script>alert(1)</script>", "base_version": 0}
    preview = client.post(edit, {**data, "preview": ""}).text
    assert "<strong>old</strong>" in preview and "<script>alert" not in preview
    assert not RulesVersion.objects.exists() and not AuditLog.objects.exists()
    assert client.post(edit, data).url == reverse("rules")
    first = RulesVersion.objects.get()
    assert first.author == author and first.body == data["body"].replace("\r\n", "\n")
    assert client.get(edit).context["form"].initial == {
        "body": first.body,
        "base_version": first.pk,
    }
    client.post(edit, data)
    assert RulesVersion.objects.count() == AuditLog.objects.count() == 1
    assert client.post(edit, {"body": "# Start\nnew", "base_version": first.pk}).status_code == 302
    latest = RulesVersion.objects.first()
    entry = AuditLog.objects.get(object_type="rules_version", object_id=latest.pk)
    assert entry.actor_user == author and entry.action == "publish_rules"
    assert entry.before == {"version": first.pk} and entry.after == {"version": latest.pk}
    assert "Публикация регламента" in client.get(reverse("staff:moderation")).text
    client.logout()
    page = client.get(reverse("rules")).text
    assert "<p>new</p>" in page and "old</strong>" not in page
    history = client.get(reverse("rules_history")).text
    assert "-**old**" in history and "+new" in history and "+# Start" in history
    assert "&lt;script&gt;" in history and "<script>alert" not in history
    assert "<bdi>Совёнок 🌸ܓ</bdi>" in history


def test_discord_markup() -> None:
    html = rules_markdown("""# Title
- **bold** *italic* __under__ ~~strike~~
- ||**hidden**|| `||code||`

> [site](https://example.org)

```
<x>
```

<script>alert(1)</script> [bad](javascript:alert(1))""")
    for fragment in (
        "<h1>Title</h1>",
        "<ul>",
        "<strong>bold</strong>",
        "<em>italic</em>",
        "<u>under</u>",
        "<s>strike</s>",
        '<span class="rules-spoiler"><strong>hidden</strong></span>',
        "<code>||code||</code>",
        "<blockquote>",
        'href="https://example.org"',
        "<pre><code>&lt;x&gt;",
        "&lt;script&gt;",
    ):
        assert fragment in html
    assert "<script>" not in html and 'href="javascript:' not in html


def test_history_page_boundary(client: Client) -> None:
    RulesVersion.objects.bulk_create(
        [RulesVersion(body=f"line{i}", created_at=1700000000) for i in range(12)]
    )
    page = client.get(reverse("rules_history"))
    assert "Автор неизвестен" in page.text
    assert page.context["changes"][-1][1][-2:] == ["-line1", "+line2"]
    assert (
        client.get(reverse("rules_history"), {"page": 2}).context["changes"][-1][1][-1] == "+line0"
    )


def test_invalid_or_stale_draft(client: Client) -> None:
    author = make_user(role="organizer")
    client.force_login(author)
    edit = reverse("rules_edit")
    publish_rules(actor=author, body="initial", base_version=0)
    for draft in ["  ", "<draft>"]:
        response = client.post(edit, {"body": draft, "base_version": 0})
        assert response.context["form"].errors
    assert "&lt;draft&gt;" in response.text
    assert RulesVersion.objects.get().body == "initial"
    assert AuditLog.objects.count() == 1


def test_publish_permissions_and_rollback() -> None:
    author = make_user(role="organizer")
    client = Client(enforce_csrf_checks=True)
    client.force_login(author)
    assert (
        client.post(reverse("rules_edit"), {"body": "text", "base_version": 0}).status_code == 403
    )
    with patch("core.services.record_audit", side_effect=RuntimeError), pytest.raises(RuntimeError):
        publish_rules(actor=author, body="text", base_version=0)
    User.objects.filter(pk=author.pk).update(role="player")
    with pytest.raises(PermissionDenied):
        publish_rules(actor=author, body="text", base_version=0)
    assert not RulesVersion.objects.exists()


@pytest.mark.parametrize("role", [None, "player", "helper", "organizer", "admin"])
def test_mention_search(client: Client, role: str | None) -> None:
    url = reverse("rules_mentions")
    if role:
        client.force_login(make_user(role=role))
    if role not in ("organizer", "admin"):
        assert client.get(url, {"q": "owl"}).status_code == (403 if role else 302)
        return
    assert url in client.get(reverse("rules_edit")).text
    first = make_user(display_name="Совёнок 🌸ܓ")
    second = make_user(display_name=first.display_name)
    make_user(display_name=first.display_name, is_anonymized=True)
    make_account(user=first, nickname="NightOwl")
    results = client.get(url, {"q": "ВЁН"}).json()["results"]
    assert [row["id"] for row in results] == [str(first.pk), str(second.pk)]
    expected = [{"id": str(first.pk), "name": first.display_name, "nickname": "NightOwl"}]
    for query in ("owl", str(first.pk), f"№{first.pk}"):
        assert client.get(url, {"q": query}).json()["results"] == expected
    assert client.get(url, {"q": ""}).json()["results"] == []


def test_mention_rate_limit(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    for number in range(11):
        response = client.get(reverse("rules_mentions"), {"q": "test"})
        assert response.status_code == (429 if number == 10 else 200)


def test_mentions_follow_player_including_history(client: Client) -> None:
    author = make_user(role="organizer")
    target = make_user(display_name="Совёнок 🌸ܓ")
    marker = f"@{{{target.pk}}}"
    client.force_login(author)
    data = {"body": f"**{marker}** ||{marker}||", "base_version": 0}
    edit = reverse("rules_edit")
    preview = client.post(edit, {**data, "preview": ""}).text
    assert preview.count('<bdi class="rules-mention">@Совёнок 🌸ܓ</bdi>') == 2
    assert client.post(edit, data).status_code == 302
    assert RulesVersion.objects.get().body == data["body"]
    client.logout()
    for name in ("<script>**nick**</script>", None):
        User.objects.filter(pk=target.pk).update(display_name=name, is_anonymized=name is None)
        for page in ("rules", "rules_history"):
            text = client.get(reverse(page)).text
            label = "@&lt;script&gt;**nick**&lt;/script&gt;" if name else "@Анонимный игрок"
            assert text.count(f'<bdi class="rules-mention">{label}</bdi>') == 2
            assert "Совёнок" not in text and "<script>**nick**" not in text


def test_mention_markdown_literals(
    django_assert_num_queries: Callable[[int], AbstractContextManager],
) -> None:
    target = make_user(display_name="owl")
    marker = f"@{{{target.pk}}}"
    with django_assert_num_queries(1):
        html = rules_markdown(f"{marker} {marker} `{marker}` \\{marker} @{{9999999999999999999}}")
    assert html.count("@owl") == 2
    assert f"<code>{marker}</code> {marker}" in html
    assert "@{9999999999999999999}" in html


def test_editor_actions(client: Client) -> None:
    client.force_login(make_user(role="organizer"))
    editor = client.get(reverse("rules_edit")).text.split('<form class="rules-editor"')[1]
    assert "Shift+Tab" not in editor
    assert 'class="btn btn--ghost btn--sm"' not in editor
    assert f'<a class="btn btn--ghost" href="{reverse("rules")}">' in editor
