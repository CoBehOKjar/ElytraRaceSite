from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from core.time import now_ts
from seasons.services import registration_notices


def home(request: HttpRequest) -> HttpResponse:
    now = now_ts()
    return render(
        request,
        "core/home.html",
        {"current_ts": now, "notices": registration_notices(request.user, at=now)},
    )
