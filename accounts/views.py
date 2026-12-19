from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from accounts.services import update_timezone


@login_required
@require_safe
@never_cache
def profile(request: HttpRequest) -> HttpResponse:
    return render(request, "account/profile.html")


@login_required
@require_POST
def save_timezone(request: HttpRequest) -> HttpResponse:
    try:
        update_timezone(request.user, request.POST.get("timezone", ""))
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.message, content_type="text/plain")
    return HttpResponse(status=204)
