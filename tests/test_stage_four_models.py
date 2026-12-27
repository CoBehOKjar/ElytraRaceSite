import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError

from core.models import ApiKey, AuditLog, IdempotencyKey
from scores.models import RaceRoster, ScoreEntry
from tests.factories import make_account, make_race, make_season, make_team, make_user

pytestmark = pytest.mark.django_db


def make_key(prefix: str, key_hash: str) -> ApiKey:
    return ApiKey.objects.create(
        name="Test", prefix=prefix, key_hash=key_hash, can_read=True, can_write_scores=False
    )


@pytest.fixture
def roster() -> RaceRoster:
    team = make_team(make_season())
    return RaceRoster.objects.create(
        race=make_race(team.season),
        team=team,
        team_name=team.name,
        team_color=team.color,
        game_role="racer",
        is_captain=True,
        user=make_user(),
        account=make_account(),
    )


@pytest.fixture
def score(roster: RaceRoster) -> ScoreEntry:
    return roster.race.scores.create(
        account=roster.account, roster=roster, time_ticks=0, place=1, points=10, source="manual"
    )


def test_roster_constraints(roster: RaceRoster) -> None:
    race = roster.race
    fields = dict(team_name="Team", team_color="blue", game_role="pit_stopper", is_captain=False)
    with pytest.raises(IntegrityError), transaction.atomic():
        race.roster.create(account=roster.account, **fields)
    make_race(race.season).roster.create(account=roster.account, **fields)
    race.roster.create(**fields)
    race.roster.create(**fields)
    for change in ({"game_role": "unknown"}, {"team_color": "unknown"}):
        with pytest.raises(IntegrityError), transaction.atomic():
            race.roster.update(**change)
    with pytest.raises(ProtectedError):
        roster.user.delete()
    with pytest.raises(ProtectedError):
        roster.account.delete()
    roster.team.delete()
    roster.refresh_from_db()
    assert roster.team_id is None and roster.team_name and roster.team_color


def test_score_constraints(score: ScoreEntry) -> None:
    race = score.race
    fields = dict(time_ticks=15, place=1000, points=0, source="api")
    score.refresh_from_db()
    assert score.penalty_ticks == 0
    assert isinstance(score.created_at, int) and isinstance(score.updated_at, int)
    with pytest.raises(IntegrityError), transaction.atomic():
        race.scores.create(account=score.account, **fields)
    with pytest.raises(IntegrityError), transaction.atomic():
        race.scores.create(account=make_account(), roster=score.roster, **fields)
    make_race(race.season).scores.create(account=score.account, **fields)
    race.scores.create(account=make_account(), **fields)
    race.scores.create(account=make_account(), **fields)
    for change in ({"time_ticks": -1}, {"source": "unknown"}):
        with pytest.raises(IntegrityError), transaction.atomic():
            race.scores.update(**change)
    score.roster.delete()
    score.refresh_from_db()
    assert score.roster_id is None
    with pytest.raises(ProtectedError):
        score.account.delete()


def test_race_cascade(score: ScoreEntry) -> None:
    score.race.delete()
    assert not RaceRoster.objects.exists()
    assert not ScoreEntry.objects.exists()


def test_key_constraints_and_idempotency() -> None:
    key = make_key("a", "hash1")
    with pytest.raises(IntegrityError), transaction.atomic():
        make_key("a", "hash2")
    with pytest.raises(IntegrityError), transaction.atomic():
        make_key("b", "hash1")
    fields = dict(key="request", request_hash="body", response_status=200, response_body="{}")
    IdempotencyKey.objects.create(api_key=key, **fields)
    with pytest.raises(IntegrityError), transaction.atomic():
        IdempotencyKey.objects.create(api_key=key, **fields)
    other = make_key("b", "hash2")
    IdempotencyKey.objects.create(api_key=other, **fields)
    key.delete()
    assert IdempotencyKey.objects.get().api_key == other


def test_actor_references_and_audit_protection(score: ScoreEntry) -> None:
    author = make_user()
    key = make_key("a", "hash1")
    key.created_by = author
    key.save()
    score.created_by_user = author
    score.save()
    entry = AuditLog.objects.create(actor_api_key=key, action="score_change", object_type="score")
    logs = AuditLog.objects.filter(pk=entry.pk)
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        logs.update(actor_api_key=make_key("b", "hash2"))
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        logs.update(actor_api_key=None, actor_user=author)
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        logs.update(actor_api_key=None, after={})
    author.delete()
    score.refresh_from_db()
    key.refresh_from_db()
    assert key.created_by_id is None and score.created_by_user_id is None
    score.created_by_key = key
    score.source = "api"
    score.save()
    key.delete()
    entry.refresh_from_db()
    score.refresh_from_db()
    assert score.created_by_key_id is None and entry.actor_api_key_id is None
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        logs.delete()


def test_boolean_checks(roster: RaceRoster) -> None:
    make_key("a", "hash1")
    with connection.cursor() as cursor:
        for sql in (
            "UPDATE race_roster SET is_captain=2",
            "UPDATE api_key SET can_read=2",
            "UPDATE api_key SET can_write_scores=2",
        ):
            with pytest.raises(IntegrityError), transaction.atomic():
                cursor.execute(sql)
