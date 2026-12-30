import json

from django.http import HttpResponse

from seasons.models import Race, Season


def with_statuses(response: HttpResponse, *events: Season | Race) -> HttpResponse:
    """HTMX доставляет событие и при ответе 204 без замены таблицы."""
    statuses = {
        f"status-{event._meta.model_name}-{event.pk}": [event.status, event.get_status_display()]
        for event in events
    }
    response["HX-Trigger"] = json.dumps(
        {"eventStatuses": {"statuses": statuses}}, separators=(",", ":")
    )
    return response
