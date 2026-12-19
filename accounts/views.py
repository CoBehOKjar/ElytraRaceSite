from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from accounts import services


@login_required
@require_safe
@never_cache
def profile(request: HttpRequest) -> HttpResponse:
    return render(request, "account/profile.html")


@login_required
@require_POST
def save_timezone(request: HttpRequest) -> HttpResponse:
    try:
        services.update_timezone(request.user, request.POST.get("timezone", ""))
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.message, content_type="text/plain")
    return HttpResponse(status=204)


@login_required
@require_POST
@never_cache
def search_minecraft(request: HttpRequest) -> HttpResponse:
    if hasattr(request.user, "minecraft_account"):
        return redirect("profile")
    nickname = request.POST.get("nickname", "").strip()
    try:
        found, token = services.search_minecraft(request.user, nickname)
    except ValidationError as exc:
        status = 429 if isinstance(exc, services.SearchLimitExceeded) else 200
        return render(
            request,
            "account/profile.html",
            {"nickname": nickname[:16], "search_error": exc.message},
            status=status,
        )
    return render(
        request,
        "account/profile.html",
        {"found": found, "token": token, "preview": services.preview_id(token)},
    )


@login_required
@require_POST
def link_minecraft(request: HttpRequest) -> HttpResponse:
    try:
        services.link_minecraft(request.user, request.POST.get("token", ""))
    except ValidationError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, _("Minecraft account linked."))
    return redirect("profile")


@login_required
@require_safe
@never_cache
def minecraft_skin(request: HttpRequest) -> HttpResponse:
    url = services.minecraft_skin(request.user, request.GET.get("preview"))
    return redirect(url) if url else HttpResponse(status=204)
