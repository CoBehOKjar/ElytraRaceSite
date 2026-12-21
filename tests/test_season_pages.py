import pytest
from django.urls import reverse

from seasons.services import season_teams
from teams.models import GameRole, TeamColor
from tests.factories import make_account, make_membership, make_season, make_team, make_user

pytestmark = pytest.mark.django_db


def test_season_navigation(client):
    index = reverse("season_list")
    assert index in client.get("/").text
    assert "Сезонов пока нет" in client.get(index).text
    season = make_season()
    archived = make_season(archived_at=123)
    page = client.get(index).text
    url = reverse("season_detail", args=[season.pk])
    assert url in page and season.name in page and archived.name not in page
    assert client.get(reverse("season_detail", args=[archived.pk])).status_code == 404
    assert "Команд пока нет" in client.get(url).text


def test_public_roster(client):
    season = make_season()
    team = make_team(season, name="<Orange>", color=TeamColor.ORANGE)
    make_membership(team, account=make_account(nickname="Mechanic"), game_role=GameRole.PIT_STOPPER)
    user = make_user()
    captain = make_account(user=user, nickname="Pilot", verified=True, verified_at=123)
    make_membership(team, user=user, account=captain, is_captain=True)
    make_membership(team, user=make_user())
    other = make_team(make_season(), name="OtherTeam")
    make_membership(other, account=make_account(nickname="Outsider"))
    html = client.get(reverse("season_detail", args=[season.pk])).text
    assert "&lt;Orange&gt;" in html and "#F9801D" in html
    assert 'class="btn btn--ghost btn--sm"' in html and 'class="team-color"' in html
    assert html.count('class="verified"') == 1
    assert 'aria-label="Аккаунт подтверждён"' in html
    assert (
        html.index('class="verified"')
        < html.index("Pilot")
        < html.index("Гонщик")
        < html.index("Капитан")
    )
    assert (
        html.index("Капитан") < html.index("●") < html.index("Mechanic") < html.index("Питстопер")
    )
    assert "Участник не зарегистрирован на сайте и добавлен вручную" in html
    assert "Ник недоступен" in html
    assert "OtherTeam" not in html and "Outsider" not in html
    assert captain.uuid not in html and user.username not in html


def test_roster_queries(django_assert_num_queries):
    season = make_season()
    for _ in range(4):
        make_membership(make_team(season), account=make_account())
    with django_assert_num_queries(2):
        names = [
            m.account.nickname for team, _ in season_teams(season) for m in team.memberships.all()
        ]
    assert len(names) == 4
