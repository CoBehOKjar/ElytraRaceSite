from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from accounts import mojang
from accounts.models import UserRole
from accounts.services import SearchLimitExceeded, search_rule_mentions
from core import previews
from core.decorators import role_required
from core.forms import RulesForm
from core.models import RulesVersion
from core.services import has_role, publish_rules, rule_mentions, rule_minecraft_profile, rules_diff
from core.time import now_ts
from seasons.services import registration_notices


def home(request: HttpRequest) -> HttpResponse:
    now = now_ts()
    return render(
        request,
        "core/home.html",
        {
            "link_preview": previews.overview(),
            "current_ts": now,
            "notices": registration_notices(request.user, at=now),
        },
    )


@require_safe
@never_cache
def rules(request: HttpRequest) -> HttpResponse:
    version = RulesVersion.objects.select_related("author").first()
    return render(
        request,
        "core/rules.html",
        {
            "version": version,
            "link_preview": previews.rules(version),
            "can_edit": has_role(request.user, UserRole.ORGANIZER),
        },
    )


@require_safe
@never_cache
def rules_minecraft(request: HttpRequest, reference: str) -> HttpResponse:
    profile = rule_minecraft_profile(reference)
    if not profile:
        return HttpResponse(status=204, content_type="text/plain")
    return render(
        request,
        "core/rules_minecraft.html",
        {
            "nickname": profile.nickname,
            "skin": mojang.skin_url(profile.uuid),
        },
    )


@require_safe
@never_cache
def rules_history(request: HttpRequest) -> HttpResponse:
    versions = RulesVersion.objects.select_related("author")
    page = Paginator(versions, 10).get_page(request.GET.get("page"))
    items = list(page)
    older = versions.filter(pk__lt=items[-1].pk).first() if page.has_next() else None
    changes = [
        (version, rules_diff(previous, version))
        for version, previous in zip(items, [*items[1:], older], strict=False)
    ]
    names = rule_mentions(line for _, lines in changes for line in lines)
    return render(
        request, "core/rules_history.html", {"changes": changes, "page": page, "names": names}
    )


@role_required(UserRole.ORGANIZER)
@require_http_methods(["GET", "POST"])
@never_cache
def rules_edit(request: HttpRequest) -> HttpResponse:
    current = RulesVersion.objects.first()
    form = RulesForm(
        request.POST if request.method == "POST" else None,
        initial={
            "body": current.body if current else "",
            "base_version": current.pk if current else 0,
        },
    )
    if form.is_valid():
        if "preview" in request.POST:
            return render(
                request,
                "core/rules_edit.html",
                {"form": form, "preview": form.cleaned_data["body"]},
            )
        try:
            publish_rules(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Rules saved."))
            return redirect("rules")
    return render(request, "core/rules_edit.html", {"form": form})


@role_required(UserRole.ORGANIZER)
@require_safe
@never_cache
def rules_mentions(request: HttpRequest) -> JsonResponse:
    try:
        results = search_rule_mentions(request.user, request.GET.get("q", ""))
    except SearchLimitExceeded as exc:
        return JsonResponse({"error": exc.message}, status=429)
    return JsonResponse({"results": results})
