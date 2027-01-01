from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog
from seasons.models import PointsRule, Season
from seasons.services import points_for_place, save_season
from teams.models import RoleLimit
from tests.factories import make_season, make_user

pytestmark = pytest.mark.django_db

DATA = {
    "name": "Winter",
    "max_teams": 16,
    "max_team_size": 5,
    "racer": 3,
    "pit_stopper": 0,
    "require_verification": "on",
    "points-TOTAL_FORMS": 2,
    "points-INITIAL_FORMS": 0,
    "points-0-place": 1,
    "points-0-points": 25,
    "points-1-place": 3,
    "points-1-points": 8,
}


@pytest.fixture
def organizer(client: Client) -> User:
    user = make_user(role="organizer")
    client.force_login(user)
    return user


def edit_url(season: Season) -> str:
    return reverse("staff:season_edit", args=[season.pk])


@pytest.mark.parametrize("role", [None, "player", "helper"])
def test_season_write_access(client: Client, role: str | None) -> None:
    if role:
        client.force_login(make_user(role=role))
    season = make_season(name="Original")
    for url in (reverse("staff:season_create"), edit_url(season)):
        assert client.get(url).status_code == (403 if role else 302)
        assert client.post(url, DATA).status_code == (403 if role else 302)
    assert Season.objects.get().name == "Original"
    assert not AuditLog.objects.exists()


@pytest.mark.parametrize("role", ["organizer", "admin"])
def test_season_create_edit_and_audit(client: Client, role: str) -> None:
    operator = make_user(role=role)
    client.force_login(operator)
    events = reverse("staff:events")
    create = reverse("staff:season_create")
    assert create in client.get(events).content.decode()
    html = client.get(create).text
    assert "Добавить место" in html
    assert 'name="require_verification" role="switch"' in html
    response = client.post(create, {**DATA, "status": "finished"}, follow=True)
    season = Season.objects.get()
    assert edit_url(season) in response.content.decode()
    assert season.require_verification and season.status == "soon"
    assert (season.name, season.max_teams, season.max_team_size) == ("Winter", 16, 5)
    assert [points_for_place(season, i) for i in [1, 2, 3, 4]] == [25, 0, 8, 0]
    entry = AuditLog.objects.get()
    assert entry.actor_user == operator and entry.action == "create"
    assert entry.object_type == "season" and entry.object_id == season.pk
    assert entry.before is None
    assert entry.after["role_limits"] == {"racer": 3, "pit_stopper": 0}
    assert entry.after["points_rules"] == [{"place": 1, "points": 25}, {"place": 3, "points": 8}]

    url = edit_url(season)
    page = client.get(url)
    assert page.context["form"].fields["require_verification"].disabled
    assert page.context["form"].initial["pit_stopper"] == 0
    assert page.context["points"].initial == entry.after["points_rules"]
    data = {
        **DATA,
        "name": "Spring",
        "max_teams": 1,
        "max_team_size": 1,
        "racer": "",
        "pit_stopper": 1,
        "require_verification": "",
        "points-INITIAL_FORMS": 2,
        "points-0-points": 0,
        "points-1-DELETE": "on",
        "points-TOTAL_FORMS": 3,
        "points-2-place": 2,
        "points-2-points": 4,
    }
    assert client.post(url, data).url == events
    season.refresh_from_db()
    assert (season.name, season.max_teams, season.max_team_size) == ("Spring", 1, 1)
    assert season.require_verification
    assert season.role_limits.get().game_role == "pit_stopper"
    assert [points_for_place(season, i) for i in [1, 2, 3]] == [0, 4, 0]
    change = AuditLog.objects.get(action="settings_change")
    assert change.before == entry.after
    assert change.after["role_limits"] == {"pit_stopper": 1}
    assert change.after["points_rules"] == [{"place": 1, "points": 0}, {"place": 2, "points": 4}]


def test_empty_table_and_noop(client: Client, organizer: User) -> None:
    data = {
        "name": "Empty",
        "max_teams": 3,
        "max_team_size": 2,
        "points-TOTAL_FORMS": 1,
        "points-INITIAL_FORMS": 0,
    }
    assert client.post(reverse("staff:season_create"), data).status_code == 302
    season = Season.objects.get()
    assert not season.points_rules.exists() and not season.role_limits.exists()
    assert points_for_place(season, 1) == 0
    assert client.post(edit_url(season), {**data, "require_verification": "on"}).status_code == 302
    season.refresh_from_db()
    assert not season.require_verification and AuditLog.objects.count() == 1
    PointsRule.objects.create(season=season, place=1, points=8)
    assert (
        client.post(
            edit_url(season), {**data, "points-INITIAL_FORMS": 1, "points-0-DELETE": "on"}
        ).status_code
        == 302
    )
    assert not season.points_rules.exists()
    assert AuditLog.objects.get(action="settings_change").after["points_rules"] == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "  "),
        ("max_teams", 0),
        ("max_teams", 17),
        ("max_team_size", 0),
        ("racer", -1),
        ("pit_stopper", -1),
        ("points-0-place", 0),
        ("points-0-points", -1),
        ("points-1-place", 1),
        ("points-1-points", ""),
        ("points-1-points", "1.5"),
    ],
)
def test_bad_input(client: Client, organizer: User, field: str, value: str | int) -> None:
    response = client.post(reverse("staff:season_create"), {**DATA, field: value})
    assert response.status_code == 200 and b"errorlist" in response.content
    assert not Season.objects.exists() and not AuditLog.objects.exists()


def test_archived_season_is_hidden(client: Client, organizer: User) -> None:
    season = make_season(archived_at=1)
    assert edit_url(season) not in client.get(reverse("staff:events")).content.decode()
    assert client.post(edit_url(season), DATA).status_code == 404


def test_audit_failure_rolls_back_everything(client: Client, organizer: User) -> None:
    season = make_season(name="Original")
    PointsRule.objects.create(season=season, place=4, points=1)
    with (
        patch("core.services.AuditLog.objects.create", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        client.post(edit_url(season), DATA)
    season.refresh_from_db()
    assert season.name == "Original"
    assert not RoleLimit.objects.exists()
    assert season.points_rules.get().place == 4


def test_operator_checked_again_inside_transaction(organizer: User) -> None:
    User.objects.filter(pk=organizer.pk).update(role="helper")
    with pytest.raises(PermissionDenied):
        save_season(
            actor=organizer,
            season_id=None,
            name="Test",
            max_teams=1,
            max_team_size=1,
            racer=None,
            pit_stopper=None,
            require_verification=False,
            points={},
        )
    assert not Season.objects.exists()


def test_points_constraints() -> None:
    season = make_season()
    PointsRule.objects.create(season=season, place=1, points=0)
    PointsRule.objects.create(season=make_season(), place=1, points=10)
    for place, points in [(1, 3), (0, 4), (2, -1)]:
        with pytest.raises(IntegrityError), transaction.atomic():
            PointsRule.objects.create(season=season, place=place, points=points)


def test_edit_shows_only_saved_places(client: Client, organizer: User) -> None:
    assert len(client.get(reverse("staff:season_create")).context["points"]) == 1
    season = make_season()
    url = edit_url(season)
    assert len(client.get(url).context["points"]) == 0
    PointsRule.objects.create(season=season, place=1, points=25)
    PointsRule.objects.create(season=season, place=3, points=8)
    page = client.get(url)
    assert len(page.context["points"]) == 2
    rows = page.content.decode().split('<template id="points-template">')[0]
    assert rows.count("data-remove-place") == 2
    assert 'type="hidden" name="points-0-DELETE"' in rows
    assert 'type="checkbox" name="points-0-DELETE"' not in rows

    data = {**DATA, "points-INITIAL_FORMS": 2, "points-0-DELETE": "on"}
    del data["points-0-place"], data["points-0-points"]
    invalid = client.post(url, {**data, "name": ""})
    html = invalid.content.decode()
    assert 'name="points-0-place"' not in html
    assert 'name="points-0-DELETE" value="True"' in html
    assert season.points_rules.count() == 2
    assert client.post(url, data).status_code == 302
    page = client.get(url)
    assert len(page.context["points"]) == 1
    assert page.context["points"].initial == [{"place": 3, "points": 8}]
    assert 'name="points-1-place"' not in page.content.decode()
    assert (
        client.post(
            url,
            {
                **data,
                "points-TOTAL_FORMS": 1,
                "points-INITIAL_FORMS": 1,
            },
        ).status_code
        == 302
    )
    assert len(client.get(url).context["points"]) == 0


def test_swap_mode_form_and_constraint(client: Client, organizer: User) -> None:
    url = reverse("staff:season_create")
    html = client.get(url).text
    assert html.index("Замена гонщиков во время гонки") < html.index(
        "Требовать подтверждение Microsoft"
    )
    assert 'value="allowed" selected' in html
    assert client.post(url, DATA | {"swap_mode": "approval"}).status_code == 302
    season = Season.objects.get()
    assert season.swap_mode == "approval"
    assert client.post(edit_url(season), DATA | {"swap_mode": "forbidden"}).status_code == 302
    season.refresh_from_db()
    assert season.swap_mode == "forbidden"
    assert client.post(edit_url(season), DATA | {"swap_mode": "wrong"}).status_code == 200
    with pytest.raises(IntegrityError), transaction.atomic():
        Season.objects.filter(pk=season.pk).update(swap_mode="wrong")
