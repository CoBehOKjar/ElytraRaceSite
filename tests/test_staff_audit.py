from datetime import UTC, datetime

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from teams.models import Ban
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def viewer(client: Client) -> User:
    user = make_user(role="helper", timezone="Asia/Tokyo")
    client.force_login(user)
    return user


@pytest.mark.parametrize("role", [None, "player", "helper", "organizer", "admin"])
def test_audit_access(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    url = reverse("staff:moderation")
    response = client.get(url)
    if not role:
        assert response.url == f"{reverse('account_login')}?next={url}"
    elif role == "player":
        assert response.status_code == 403
    else:
        assert "Журнал действий" in response.content.decode()
        assert "audit-filters" in response.content.decode()
        assert response.status_code == 200
        assert "Записей не найдено" in response.content.decode()
        assert client.post(url).status_code == 405


def test_scope_and_escaping(client: Client, viewer: User) -> None:
    admin = make_user(role="admin", display_name="HiddenAdmin")
    former = make_user(role="player", display_name="<Pilot>")
    for action, kind in [
        ("create", "team"),
        ("join", "membership"),
        ("settings_change", "minecraft_account"),
    ]:
        AuditLog.objects.create(actor_user=admin, action=action, object_type=kind)
    for action, kind in [
        ("role_change", "user"),
        ("kick", "membership"),
        ("score_change", "score_entry"),
    ]:
        AuditLog.objects.create(
            actor_user=former,
            action=action,
            object_type=kind,
            object_id=42,
            before={"name": "<script>bad()</script>"},
            after={"name": "Ракета"},
        )
    response = client.get(reverse("staff:moderation"))
    html = response.content.decode()
    assert len(response.context["page"]) == 3
    assert "HiddenAdmin" not in html and 'value="join"' not in html
    assert "&lt;Pilot&gt;" in html and "<Pilot>" not in html
    assert "Пользователь | №42" in html and "Смена роли" in html
    assert "Изменение счёта" in html and "Исключение из команды" in html
    assert "&lt;script&gt;bad()" in html and "<script>bad()" not in html
    assert "Ракета" in html


def test_combined_filters_and_local_day(client: Client, viewer: User) -> None:
    start = int(datetime(2027, 1, 1, 15, tzinfo=UTC).timestamp())
    actor = make_user(display_name="First")
    base = dict(
        actor_user=actor, object_type="race", action="create", object_id=5, created_at=start
    )
    first = AuditLog.objects.create(**base)
    last = AuditLog.objects.create(**{**base, "created_at": start + 86399})
    for change in [
        {"object_id": 6},
        {"object_type": "season"},
        {"action": "status_change"},
        {"actor_user": viewer},
        {"created_at": start - 1},
        {"created_at": start + 86400},
    ]:
        AuditLog.objects.create(**{**base, **change})
    response = client.get(
        reverse("staff:moderation"),
        {
            "action": "create",
            "actor": actor.pk,
            "object_type": "race",
            "object_id": 5,
            "start": "2027-01-02",
            "end": "2027-01-02",
        },
    )
    assert list(response.context["page"]) == [last, first]
    html = response.content.decode()
    assert "02.01.2027" in html and "00:00 (18:00 МСК)" in html


def test_missing_and_anonymous_authors(client: Client, viewer: User) -> None:
    anon = make_user(display_name="Private", is_anonymized=True)
    AuditLog.objects.create(action="create", object_type="season", actor_user=anon)
    unknown = AuditLog.objects.create(action="create", object_type="race")
    url = reverse("staff:moderation")
    html = client.get(url).content.decode()
    assert "Анонимный игрок" in html and "Private" not in html
    assert "Автор неизвестен" in html
    assert list(client.get(url, {"actor": "unknown"}).context["page"]) == [unknown]


@pytest.mark.parametrize(
    "params",
    [
        {"action": "join"},
        {"object_id": "-1"},
        {"actor": "invalid"},
        {"start": "2027-01-02", "end": "2027-01-01"},
        {"end": "2027-02-31"},
    ],
)
def test_bad_filters_do_not_show_unfiltered_data(
    client: Client, viewer: User, params: dict
) -> None:
    AuditLog.objects.create(action="create", object_type="season")
    response = client.get(reverse("staff:moderation"), params)
    assert response.context["form"].errors
    assert response.context["page"] is None


def test_pagination_keeps_filters_and_stable_order(client: Client, viewer: User) -> None:
    AuditLog.objects.bulk_create(
        [
            AuditLog(action="create", object_type="season", object_id=i, created_at=1)
            for i in range(1, 27)
        ]
    )
    url = reverse("staff:moderation")
    response = client.get(url, {"object_type": "season"})
    assert 'href="?object_type=season&amp;page=2"' in response.content.decode()
    assert response.context["page"][0].object_id == 26
    second = client.get(url, {"object_type": "season", "page": 2})
    assert [row.object_id for row in second.context["page"]] == [1]


def test_mixed_direction_author_name(client: Client, viewer: User) -> None:
    name = "Совёнок 🌸ܓ"
    author = make_user(display_name=name)
    AuditLog.objects.create(actor_user=author, action="create", object_type="season")
    html = client.get(reverse("staff:moderation"), {"actor": author.pk}).content.decode()
    assert f"<bdi>{name}</bdi> | №{author.pk}" in html
    assert f"\u2068{name}\u2069 | №{author.pk}</option>" in html


def test_old_audit_url_preserves_filters(client: Client, viewer: User) -> None:
    query = {"object_type": "season", "page": "2"}
    response = client.get(reverse("staff:audit"), query)
    assert response.status_code == 302
    assert response.url == reverse("staff:moderation", query=query)


def test_object_names_by_type(client: Client, viewer: User) -> None:
    player = make_user(display_name="Совёнок 🌸ܓ")
    account = make_account(user=player, nickname="NightOwl")
    season = make_season(name="Winter")
    race = make_race(season, name="Sky")
    team = make_team(season, name="Rocket")
    member = make_membership(team, user=player, account=account)
    ban = Ban.objects.create(user=player, account=account, reason="test", expires_at=100)
    for action, kind, obj in [
        ("role_change", "user", player),
        ("create", "season", season),
        ("create", "race", race),
        ("move", "team", team),
        ("kick", "membership", member),
        ("ban", "ban", ban),
    ]:
        AuditLog.objects.create(action=action, object_type=kind, object_id=obj.pk)
    response = client.get(reverse("staff:moderation"))
    assert {row.object_type for row in response.context["page"] if row.head_id} == {
        "membership",
        "ban",
    }
    assert response.text.count("/minecraft/heads/") == 3
    assert {row.object_type: row.object_name for row in response.context["page"]} == {
        "user": player.display_name,
        "season": season.name,
        "race": race.name,
        "team": team.name,
        "membership": account.nickname,
        "ban": account.nickname,
    }
    assert (
        f"Пользователь | №{player.pk}<br><bdi>{player.display_name}</bdi>"
        in response.content.decode()
    )


def test_object_name_fallback_and_anonymization(client: Client, viewer: User) -> None:
    player = make_user()
    make_account(user=player, nickname="Owl")
    AuditLog.objects.create(action="role_change", object_type="user", object_id=player.pk)
    url = reverse("staff:moderation")
    assert "<bdi>Owl</bdi>" in client.get(url).content.decode()
    assert "/minecraft/heads/" in client.get(url).text
    player.display_name = "<Pilot>"
    player.save(update_fields=["display_name"])
    assert "<bdi>&lt;Pilot&gt;</bdi>" in client.get(url).content.decode()
    assert "/minecraft/heads/" not in client.get(url).text
    player.is_anonymized = True
    player.save(update_fields=["is_anonymized"])
    html = client.get(url).content.decode()
    assert "Анонимный игрок" in html and "Pilot" not in html and "Owl" not in html


def test_discord_avatars_follow_audit_names(client: Client, viewer: User) -> None:
    author_url = "https://cdn.discordapp.com/embed/avatars/2.png"
    player_url = "https://cdn.discordapp.com/avatars/42/abc.png?size=128"
    author = make_user(display_name="Author", avatar_url=author_url)
    player = make_user(display_name="Pilot", avatar_url=player_url)
    member = make_membership(make_team(make_season()), user=player)
    ban = Ban.objects.create(user=player, expires_at=100)
    for action, kind, pk, before in [
        ("role_change", "user", player.pk, None),
        ("ban", "ban", ban.pk, None),
        ("move", "membership", member.pk, None),
        ("kick", "membership", 999, {"user_id": player.pk, "account_id": None}),
    ]:
        AuditLog.objects.create(
            actor_user=author, object_type=kind, object_id=pk, action=action, before=before
        )
    url = reverse("staff:moderation")
    html = client.get(url).text.split('data-columns="audit"')[1].split("</table>")[0]
    for avatar, name in [(author_url, "Author"), (player_url, "Pilot")]:
        assert (
            html.count(
                f'src="{avatar}" width="32" height="32" loading="lazy" alt=""><bdi>{name}</bdi>'
            )
            == 4
        )
    User.objects.filter(pk__in=[author.pk, player.pk]).update(is_anonymized=True)
    html = client.get(url).text
    assert author_url not in html and player_url not in html


def test_audit_avatars_skip_minecraft_and_external_urls(client: Client, viewer: User) -> None:
    player = make_user(
        display_name="Pilot", avatar_url="https://cdn.discordapp.com/embed/avatars/1.png"
    )
    author = make_user(display_name="Author", avatar_url="https://example.org/avatar.png")
    account = make_account(user=player, nickname="SkyHunter")
    AuditLog.objects.create(
        actor_user=author,
        action="kick",
        object_type="membership",
        before={"user_id": player.pk, "account_id": account.pk},
    )
    html = client.get(reverse("staff:moderation")).text
    assert "/minecraft/heads/" in html and "SkyHunter" in html
    assert player.avatar_url not in html and author.avatar_url not in html
