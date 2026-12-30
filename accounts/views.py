from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import (
    require_GET,
    require_http_methods,
    require_POST,
    require_safe,
)

from accounts import microsoft, services
from accounts.models import Notification
from core.htmx import is_htmx
from teams.services import account_change_blocker, current_seats


@login_required
@require_safe
@never_cache
def profile(request: HttpRequest) -> HttpResponse:
    if is_htmx(request) and request.headers.get("HX-Target") == "profile-notifications":
        return render(request, "account/profile_notifications.html")
    context = {}
    if hasattr(request.user, "minecraft_account"):
        context["change_blocker"] = account_change_blocker(request.user)
        if not context["change_blocker"]:
            context["changing"] = request.GET.get("minecraft") == "change"
            context["unlinking"] = request.GET.get("minecraft") == "unlink"
            if context["unlinking"]:
                context["has_seat"] = current_seats(request.user).exists()
    return render(request, "account/profile.html", context)


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def delete_data(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        if request.POST.get("confirm") != str(request.user.pk):
            return HttpResponseBadRequest(_("Confirm deletion"))
        try:
            services.anonymize_player(request.user)
        except ValidationError as exc:
            messages.error(request, exc.message)
        else:
            logout(request)
            messages.success(request, _("Your data has been deleted."))
            return redirect("home")
    return render(request, "account/delete_data.html")


@login_required
@require_POST
@never_cache
def save_notify_channel(request: HttpRequest) -> HttpResponse:
    choice = request.POST.get("notify_channel", "")
    try:
        saved = services.update_notify_channel(request.user, choice)
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.message, content_type="text/plain")
    if saved != choice:
        messages.error(
            request,
            _("Could not connect to the Discord channel. Notifications will appear on the site."),
        )
    if is_htmx(request):
        return render(request, "account/notification_settings.html")
    return redirect(reverse("profile", fragment="notifications"))


@login_required
@require_POST
@never_cache
def save_race_reminder(request: HttpRequest) -> HttpResponse:
    try:
        services.update_race_reminder(request.user, request.POST.get("reminder", ""))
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
def unlink_minecraft(request: HttpRequest) -> HttpResponse:
    account = getattr(request.user, "minecraft_account", None)
    if not account or request.POST.get("account_id") != str(account.pk):
        messages.error(request, _("Your Minecraft account changed. Refresh your profile."))
    else:
        try:
            services.unlink_minecraft(request.user, account.pk)
        except ValidationError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(request, _("Minecraft account unlinked."))
    return redirect("profile")


@login_required
@require_POST
@never_cache
def search_minecraft(request: HttpRequest) -> HttpResponse:
    account = getattr(request.user, "minecraft_account", None)
    replace_id = account.pk if account else None
    if request.POST.get("replace") != (str(replace_id) if account else None):
        return redirect("profile")
    nickname = request.POST.get("nickname", "").strip()
    try:
        found, token, occupied = services.search_minecraft(
            request.user, nickname, replace_id=replace_id
        )
    except ValidationError as exc:
        status = 429 if isinstance(exc, services.SearchLimitExceeded) else 200
        return render(
            request,
            "account/profile.html",
            {"nickname": nickname[:16], "search_error": exc.message, "changing": bool(account)},
            status=status,
        )
    return render(
        request,
        "account/profile.html",
        {
            "changing": bool(account),
            "requires_microsoft": occupied or services.needs_verified_replacement(request.user),
            "found": found,
            "token": token,
            "occupied": occupied,
            "preview": services.preview_id(token),
        },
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
@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
def verify_minecraft(request: HttpRequest) -> HttpResponse:
    account = getattr(request.user, "minecraft_account", None)
    token = request.POST.get("token")
    if token is None and (not account or not account.uuid or account.verified):
        return redirect("profile")
    if request.method == "POST":
        callback = request.build_absolute_uri(reverse("microsoft_callback"))
        try:
            transfer = services.prepare_transfer(request.user, token) if token is not None else None
            return redirect(microsoft.authorization_url(request, callback, transfer=transfer))
        except ValidationError as exc:
            messages.error(request, exc.message)
            return redirect("profile" if token is not None else "verify_minecraft")
    return render(request, "account/verify_minecraft.html", {"account": account})


# При истечении сессии не переносим код OAuth в параметр next.
@never_cache
@login_required(redirect_field_name=None)
@require_GET
def microsoft_callback(request: HttpRequest) -> HttpResponse:
    transfer = microsoft.pending_transfer(request)
    try:
        profile = microsoft.profile_from_code(
            request,
            code="" if "error" in request.GET else request.GET.get("code", ""),
            state=request.GET.get("state", ""),
        )
        if transfer:
            services.transfer_minecraft(request.user, profile, transfer)
        else:
            services.verify_minecraft(request.user, profile)
    except ValidationError as exc:
        messages.error(request, exc.message)
        response = redirect("profile" if transfer else "verify_minecraft")
    else:
        messages.success(request, _("Minecraft account verified."))
        response = redirect("profile")
    response["Referrer-Policy"] = "no-referrer"
    return response


@login_required
@require_safe
@never_cache
def minecraft_skin(request: HttpRequest) -> HttpResponse:
    url = services.minecraft_skin(request.user, request.GET.get("preview"))
    return redirect(url) if url else HttpResponse(status=204)


@require_safe
@never_cache
def player_skin(request: HttpRequest, reference: str) -> HttpResponse:
    url = services.player_skin(request.user, reference)
    return redirect(url) if url else HttpResponse(status=204)


@login_required
@require_safe
@never_cache
def notifications(request: HttpRequest) -> HttpResponse:
    owner = request.headers.get("X-Notification-Owner")
    if owner is not None and owner != str(request.user.pk):
        return HttpResponse(status=286)
    if is_htmx(request):
        return render(request, "account/notifications.html", {"refresh": True})
    return redirect(reverse("profile", fragment="notifications"))


@require_safe
@never_cache
def notification_count(request: HttpRequest) -> HttpResponse:
    owner = request.headers.get("X-Notification-Owner")
    if not request.user.is_authenticated or (owner is not None and owner != str(request.user.pk)):
        # После выхода или смены игрока в другой вкладке остановить опрос HTMX.
        return HttpResponse(status=286)
    after = request.headers.get("X-Notification-After", "") if owner else ""
    return render(request, "partials/notification_count.html", {"after": after, "poll": True})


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
    page = request.POST.get("notifications")
    if page and page.isdecimal():
        return redirect(reverse("profile", query={"notifications": page}, fragment="notifications"))
    return redirect(reverse("profile", fragment="notifications"))
