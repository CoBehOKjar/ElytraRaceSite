from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog, RulesVersion
from core.services import publish_rules
from core.templatetags.rules_markup import rules_markdown
from tests.factories import make_user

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
