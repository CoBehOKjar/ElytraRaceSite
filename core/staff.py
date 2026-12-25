"""Обзор прав в разделе управления сайтом."""

from dataclasses import dataclass

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path
from django.utils.functional import Promise
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from accounts import services
from accounts.models import User, UserRole
from core.decorators import role_required
from core.services import has_role


@dataclass(frozen=True)
class StaffTab:
    name: str
    route: str
    label: Promise
    minimum: UserRole


ACCESS = StaffTab("access", "access/", _("Roles and archives"), UserRole.ADMIN)
TABS = (
    StaffTab("moderation", "", _("Moderation"), UserRole.HELPER),
    StaffTab("events", "events/", _("Seasons and races"), UserRole.ORGANIZER),
    ACCESS,
)


def _render_tab(
    request: HttpRequest, tab: StaffTab, *, status: int = 200, **extra: object
) -> HttpResponse:
    tabs = [item for item in TABS if has_role(request.user, item.minimum)]
    return render(
        request, "core/staff.html", {"tabs": tabs, "current": tab, **extra}, status=status
    )


@require_safe
def overview(request: HttpRequest, tab: StaffTab) -> HttpResponse:
    return _render_tab(request, tab)


@role_required(UserRole.ADMIN)
@require_POST
@never_cache
def search_users(request: HttpRequest) -> HttpResponse:
    query = request.POST.get("query", "").strip()
    try:
        results = services.search_role_users(request.user, query)
    except services.SearchLimitExceeded as exc:
        return _render_tab(request, ACCESS, status=429, query=query, search_error=exc.message)
    return _render_tab(request, ACCESS, query=query, results=results, roles=UserRole.choices)


@role_required(UserRole.ADMIN)
@require_safe
@never_cache
def player_skin(request: HttpRequest, user_id: int) -> HttpResponse:
    player = get_object_or_404(
        User.objects.select_related("minecraft_account"), pk=user_id, is_anonymized=False
    )
    url = services.minecraft_skin(player, preview=None)
    return redirect(url) if url else HttpResponse(status=204)


@role_required(UserRole.ADMIN)
@require_POST
def change_role(request: HttpRequest, user_id: int) -> HttpResponse:
    try:
        user = services.change_user_role(
            actor=request.user, user_id=user_id, role=request.POST.get("role", "")
        )
    except ValidationError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(
            request,
            gettext("New role for user #%(id)s: %(role)s.")
            % {"id": user.pk, "role": user.get_role_display()},
        )
        if user.pk == request.user.pk:
            return redirect("home")
    return redirect("staff:access")


app_name = "staff"
urlpatterns = [
    path("access/search/", search_users, name="search_users"),
    path("access/users/<int:user_id>/skin/", player_skin, name="player_skin"),
    path("access/users/<int:user_id>/role/", change_role, name="change_role"),
] + [
    path(tab.route, role_required(tab.minimum)(overview), {"tab": tab}, name=tab.name)
    for tab in TABS
]
