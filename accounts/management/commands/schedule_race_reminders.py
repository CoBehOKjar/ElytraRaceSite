from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction
from django_q.models import Schedule


class Command(BaseCommand):
    help = "Настроить ежеминутную проверку напоминаний перед стартом гонок."

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        Schedule.objects.update_or_create(
            name="send_race_reminders",
            defaults={
                "func": "accounts.services.send_race_reminders",
                "schedule_type": Schedule.MINUTES,
                "minutes": 1,
                "repeats": -1,
            },
        )
