import pytest
from django.db import transaction
from django.db.transaction import TransactionManagementError

from accounts.models import User
from core.models import AuditLog
from core.services import record_audit
from core.time import now_ts
from tests.factories import make_season, make_user


@pytest.mark.django_db
def test_audit_records_change() -> None:
    actor = make_user(role=User.Role.ORGANIZER)
    season = make_season(max_teams=8)
    start = now_ts()
    with transaction.atomic():
        previous = season.max_teams
        season.max_teams = 12
        season.save()
        record_audit(
            actor_user=actor,
            action="settings_change",
            object_type="season",
            object_id=season.pk,
            before={"max_teams": previous},
            after={"max_teams": season.max_teams},
        )

    entry = AuditLog.objects.get()
    assert entry.actor_user == actor
    assert entry.action == "settings_change"
    assert entry.object_type == "season"
    assert entry.object_id == season.pk
    assert entry.before == {"max_teams": 8}
    assert entry.after == {"max_teams": 12}
    assert start <= entry.created_at <= now_ts()


@pytest.mark.django_db
def test_rollback_after_audit_reverts_both_writes() -> None:
    actor = make_user(role=User.Role.ADMIN)
    season = make_season(name="Winter")
    with pytest.raises(RuntimeError, match="abort"), transaction.atomic():
        season.name = "Spring"
        season.save()
        record_audit(
            actor_user=actor,
            action="settings_change",
            object_type="season",
            object_id=season.pk,
            before={"name": "Winter"},
            after={"name": "Spring"},
        )
        assert AuditLog.objects.exists()
        raise RuntimeError("abort")

    season.refresh_from_db()
    assert season.name == "Winter"
    assert not AuditLog.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_audit_requires_atomic_block() -> None:
    actor = make_user(role=User.Role.ADMIN)
    with pytest.raises(TransactionManagementError, match="transaction.atomic"):
        record_audit(actor_user=actor, action="create", object_type="season", object_id=1)
    assert not AuditLog.objects.exists()
