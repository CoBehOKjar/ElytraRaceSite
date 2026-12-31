from datetime import UTC, datetime

import pytest
from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse

from accounts.models import Notification
from accounts.services import (
    create_notification,
    notification_color,
    notification_description,
    notification_parts,
    notification_text,
)
from tests.factories import make_race, make_season, make_team, make_user

pytestmark = pytest.mark.django_db


def links(item: Notification) -> list[tuple[str, str]]:
    return [(part.text, part.url) for part in notification_parts(item) if part.url]


def test_team_links_keep_identity_and_fall_back_to_season() -> None:
    user = make_user()
    season = make_season()
    source = make_team(season)
    destination = make_team(season)
    url = reverse("season_detail", args=[season.pk])
    data = {"team_id": source.pk, "team_name": "Ракета", "season_id": season.pk}
    renamed = create_notification(user, "team_renamed", data | {"new_name": "Комета"})
    moved = create_notification(
        user, "team_moved", data | {"destination": "Ветер", "destination_id": destination.pk}
    )
    anchor = f"{url}#team-{source.pk}"
    assert links(renamed) == [("Ракета", anchor), ("Комета", anchor)]
    assert links(moved) == [("Ракета", anchor), ("Ветер", f"{url}#team-{destination.pk}")]
    source.delete()
    assert links(moved)[0] == ("Ракета", url)
    assert links(create_notification(user, "team_added", {"team_name": destination.name})) == []


def test_request_and_reminder_links_follow_archive() -> None:
    user = make_user()
    season = make_season()
    race = make_race(season)
    team = make_team(season)
    data = {"race_id": race.pk, "race_name": race.name}
    reminder = create_notification(
        user, "race_reminder", data | {"season_name": season.name, "starts_at": race.starts_at}
    )
    request = create_notification(
        user,
        "request_cancelled",
        data
        | {"team_id": team.pk, "team_name": team.name, "season_id": season.pk, "request_id": "42"},
    )
    assert notification_color(reminder) == "#83D72C"
    assert notification_color(request) == "#E7B82C"
    assert links(reminder) == [
        (race.name, reverse("race_detail", args=[season.pk, race.pk])),
        (season.name, reverse("season_detail", args=[season.pk])),
    ]
    season.archived_at = 1
    season.save()
    archive = reverse("archive_season", args=[season.pk])
    event = (race.name, reverse("archive_race", args=[season.pk, race.pk]))
    assert links(reminder) == [event, (season.name, archive)]
    assert links(request) == [(team.name, archive), event]


def test_ban_links_each_team_and_profile() -> None:
    teams = [make_team(make_season(), name=name) for name in ("Ракета", "Комета")]
    item = create_notification(
        make_user(),
        "ban_removed_from_teams",
        {
            "teams": [
                {"team_name": t.name, "team_id": t.pk, "season_id": t.season_id} for t in teams
            ]
        },
    )
    assert notification_color(item) == "#E5533D"
    assert (
        notification_text(item)
        == "Вам выдан бан. Вас исключили из состава команд: «Ракета», «Комета». "
        "Срок и причину можно посмотреть в профиле."
    )
    assert links(item) == [
        (t.name, reverse("season_detail", args=[t.season_id]) + f"#team-{t.pk}") for t in teams
    ] + [("профиле", reverse("profile"))]
    assert f"[профиле]({settings.SITE_URL}{reverse('profile')})" in notification_description(item)


@pytest.mark.parametrize(
    ("kind", "color"),
    [("team_added", "#3AA6C8"), ("verification_waiting", "#F9801D"), ("rebind_waiting", "#F9801D")],
)
def test_notification_escapes_team_name(kind: str, color: str) -> None:
    user = make_user()
    team = make_team(make_season())
    name = "»<i>[X](https://bad.example)«"
    payload = {"team_name": name, "team_id": team.pk, "season_id": team.season_id}
    if kind != "team_added":
        payload["player_id"] = user.pk
    item = create_notification(user, kind, payload)
    html = render_to_string("account/notification.html", {"item": item, "user": user})
    assert f"--status: {color}" in html
    assert html.count("<a ") == 1 and "&lt;i&gt;" in html
    assert name in notification_text(item)
    assert r"\[X\]" in notification_description(item)


@pytest.mark.parametrize("zone", ["Europe/Moscow", "Asia/Tokyo", None])
@pytest.mark.parametrize("kind", ["race_reminder", "verification_required", "rebind_required"])
def test_discord_always_uses_moscow_date_and_time(kind: str, zone: str | None) -> None:
    user = make_user(timezone=zone)
    timestamp = int(datetime(2027, 1, 15, 20, 7, 42, tzinfo=UTC).timestamp())
    if kind == "race_reminder":
        race = make_race(make_season())
        payload = {
            "race_id": race.pk,
            "race_name": race.name,
            "season_name": race.season.name,
            "starts_at": timestamp,
        }
    else:
        payload = {"team_name": "Ракета", "player_id": user.pk, "deadline_at": timestamp}
    item = create_notification(user, kind, payload)
    assert notification_description(item).endswith("15.01.2027 23:07 МСК.")
    if kind == "race_reminder":
        assert "» - 15.01.2027" in notification_description(item)
        assert "» - " in notification_text(item)
    if zone == "Asia/Tokyo":
        assert notification_text(item).endswith("16.01.2027 05:07 (23:07 МСК).")
    else:
        assert notification_text(item).endswith("15.01.2027 23:07.")
