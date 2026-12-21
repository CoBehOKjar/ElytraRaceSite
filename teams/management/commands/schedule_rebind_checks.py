from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction
from django_q.models import Schedule


class Command(BaseCommand):
    help = "Настроить ежеминутную проверку сроков привязки Minecraft."

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        Schedule.objects.update_or_create(
            name="expire_rebind_deadlines",
            defaults={
                "func": "teams.services.expire_rebind_deadlines",
                "schedule_type": Schedule.MINUTES,
                "minutes": 1,
                "repeats": -1,
            },
        )
