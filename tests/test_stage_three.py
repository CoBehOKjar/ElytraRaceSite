"""Сквозная проверка управления гонкой из независимых сессий."""

import pytest
from django.test import Client
from django.urls import reverse

from accounts.models import User
from core.services import staff_audit_entries
from seasons.models import Season
from teams.models import Ban, ChangeRequest
from tests.factories import make_account, make_user


def session(role: str = "player") -> tuple[Client, User]:
    user = make_user(role=role, notify_channel="site")
    make_account(user=user, verified=True)
    client = Client()
    client.force_login(user)
    return client, user


@pytest.mark.django_db
def test_stage_three() -> None:
    organizer, operator = session("organizer")
    helper, moderator = session("helper")
    captain, leader = session()
    pilot, player = session()

    events = reverse("staff:season_create")
    assert helper.post(events).status_code == 403
    assert (
        organizer.post(
            events,
            {
                "name": "Cup",
                "max_teams": 4,
                "max_team_size": 2,
                "points-TOTAL_FORMS": 0,
                "points-INITIAL_FORMS": 0,
            },
        ).status_code
        == 302
    )
    season = Season.objects.get()
    organizer.post(
        reverse("staff:race_create", args=[season.pk]),
        {"name": "Sprint", "starts_at": "2020-01-01T10:00", "laps": 3},
    )
    race = season.races.get()
    organizer.post(reverse("staff:season_status", args=[season.pk]), {"status": "running"})
    race_status = reverse("staff:race_status", args=[season.pk, race.pk])
    organizer.post(race_status, {"status": "registration"})
    detail = reverse("season_detail", args=[season.pk])
    assert (
        captain.post(
            reverse("team_create", args=[season.pk]),
            {"name": "Wind", "color": "blue", "game_role": "racer", "access_mode": "open"},
        ).url
        == detail
    )
    team = season.teams.get()
    args = [season.pk, team.pk]
    join = reverse("team_join", args=args)
    role = {"game_role": "racer"}
    assert pilot.post(join, role).url == detail
    kick = reverse("team_kick", args=[*args, team.memberships.get(user=player).pk])
    assert captain.post(kick).status_code == 403
    assert helper.post(kick).url == detail
    assert player.notifications.filter(kind="team_kicked").exists()
    assert pilot.post(join, role).url == detail
    ban = reverse("staff:ban_member", args=[*args, team.memberships.get(user=player).pk])
    helper.post(ban, {"scope": season.pk, "hours": 1, "reason": "Spam"})
    unban = reverse("staff:unban", args=[Ban.objects.get().pk])
    journal = reverse("staff:moderation")
    assert unban in helper.get(journal).text
    assert pilot.post(unban).status_code == 403
    assert pilot.post(join, role).status_code == 200
    assert team.memberships.get().user == leader
    helper.post(unban)
    assert pilot.post(join, role).url == detail

    assert helper.post(race_status, {"status": "running"}).status_code == 403
    organizer.post(race_status, {"status": "running"})
    requests = reverse("team_requests", args=[*args, race.pk])
    captain.post(requests, {"action": "leave", "member_id": team.memberships.get(user=player).pk})
    change = ChangeRequest.objects.get()
    review = reverse("staff:decide_request", args=[change.pk])
    assert captain.get(journal).status_code == 403
    season_page = helper.get(detail).text
    moderation = helper.get(journal).text
    for page in (season_page, moderation):
        assert review in page and 'data-columns="requests"' in page
        assert page.count("js/table-columns.js") == 1
    assert 'data-columns="audit"' in moderation and 'data-columns="bans"' in moderation
    assert captain.post(review, {"decision": "approve"}).status_code == 403
    assert team.memberships.count() == 2
    helper.post(review, {"decision": "approve"})
    assert team.memberships.get().user == leader
    assert leader.notifications.filter(kind="request_approved").count() == 1
    assert review not in helper.get(detail).text
    assert list(staff_audit_entries().order_by("pk").values_list("actor_user_id", "action")) == [
        (operator.pk, "create"),
        (operator.pk, "create"),
        (operator.pk, "status_change"),
        (operator.pk, "status_change"),
        (moderator.pk, "kick"),
        (moderator.pk, "ban"),
        (moderator.pk, "unban"),
        (operator.pk, "status_change"),
        (moderator.pk, "request_approved"),
    ]
