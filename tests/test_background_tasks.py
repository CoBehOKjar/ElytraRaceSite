from datetime import timedelta

import pytest
from django.utils import timezone
from django_q.conf import Conf
from django_q.models import OrmQ, Schedule
from django_q.scheduler import scheduler
from django_q.tasks import async_task

pytestmark = pytest.mark.django_db(transaction=True)


def test_async_task_uses_shared_database() -> None:
    assert Conf.ORM == "default"
    task_id = async_task("core.time.now_ts")
    queued = OrmQ.objects.get(key=Conf.CLUSTER_NAME)
    assert queued.task_id() == task_id
    assert queued.func() == "core.time.now_ts"


def test_scheduler_enqueues_only_due_runs() -> None:
    assert Conf.SCHEDULER
    due = timezone.now() - timedelta(seconds=1)
    schedule = Schedule.objects.create(
        func="core.time.now_ts", schedule_type=Schedule.MINUTES, minutes=5, repeats=2, next_run=due
    )
    scheduler()
    schedule.refresh_from_db()
    assert schedule.repeats == 1
    assert schedule.next_run == due + timedelta(minutes=5)
    assert OrmQ.objects.get().task_id() == schedule.task

    scheduler()
    assert OrmQ.objects.count() == 1
