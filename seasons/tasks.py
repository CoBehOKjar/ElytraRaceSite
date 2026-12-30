from datetime import UTC, datetime

from django_q.brokers.orm import ORM
from django_q.tasks import async_task


class _RaceStartBroker(ORM):
    """Брокер ORM выдаёт задачу при первом опросе после истечения lock."""

    def __init__(self, starts_at: int) -> None:
        super().__init__()
        self.starts_at = starts_at

    def enqueue(self, task: str) -> int:
        return self.connection.create(
            key=self.list_key, payload=task, lock=datetime.fromtimestamp(self.starts_at, UTC)
        ).pk


def queue_auto_start(race_id: int, starts_at: int) -> None:
    async_task(
        "seasons.services.auto_start_race",
        race_id,
        starts_at,
        broker=_RaceStartBroker(starts_at),
        save=False,
    )
