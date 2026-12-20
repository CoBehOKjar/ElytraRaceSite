from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from accounts import services
from accounts.models import Notification
from core.htmx import is_htmx


@login_required
@require_safe
@never_cache
def profile(request: HttpRequest) -> HttpResponse:
    return render(request, "account/profile.html")


@login_required
@require_POST
@never_cache
def save_notify_channel(request: HttpRequest) -> HttpResponse:
    try:
        services.update_notify_channel(request.user, request.POST.get("notify_channel", ""))
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.message, content_type="text/plain")
    if is_htmx(request):
        return render(request, "account/notification_settings.html")
    return redirect(reverse("profile", fragment="notifications"))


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


@login_required
@require_safe
@never_cache
def notifications(request: HttpRequest) -> HttpResponse:
    if is_htmx(request):
        return render(request, "account/notifications.html", {"refresh": True})
    return redirect(reverse("profile", fragment="notifications"))


@require_safe
@never_cache
def notification_count(request: HttpRequest) -> HttpResponse:
    if not request.user.is_authenticated:
        # После выхода в другой вкладке остановить опрос HTMX.
        return HttpResponse(status=286)
    return render(request, "partials/notification_count.html")


@login_required
@require_POST
@never_cache
def read_notification(request: HttpRequest, notification_id: int) -> HttpResponse:
    try:
        item = services.mark_notification_read(request.user, notification_id)
    except Notification.DoesNotExist as exc:
        raise Http404 from exc
    if is_htmx(request):
        return render(request, "account/notification.html", {"item": item, "oob": True})
    return redirect(reverse("profile", fragment="notifications"))
