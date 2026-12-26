from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from django import forms
from django.contrib import admin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from seasons.models import Race, Season
from seasons.services import save_with_audit, visible_seasons

MOSCOW = ZoneInfo("Europe/Moscow")


class RaceAdminSite(admin.AdminSite):
    def login(self, request: HttpRequest, extra_context: dict | None = None) -> HttpResponse:
        if request.user.is_authenticated and not self.has_permission(request):
            raise PermissionDenied
        return redirect_to_login(reverse("admin:index"))


site = RaceAdminSite()


class EventAdmin(admin.ModelAdmin):
    actions = None

    def get_queryset(self, request: HttpRequest) -> QuerySet:
        events = super().get_queryset(request).filter(archived_at=None)
        if self.model is Race:
            return events.filter(season__archived_at=None)
        return events

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False

    def save_model(
        self, request: HttpRequest, obj: Season | Race, form: forms.ModelForm, change: bool
    ) -> None:
        save_with_audit(obj, request.user)


@admin.register(Season, site=site)
class SeasonAdmin(EventAdmin):
    fields = ("name", "status", "max_teams", "max_team_size", "require_verification")
    list_display = fields
    list_filter = ("status",)

    def get_readonly_fields(
        self, request: HttpRequest, obj: Season | None = None
    ) -> tuple[str, ...]:
        return ("require_verification",) if obj else ()


class RaceForm(forms.ModelForm):
    starts_at = forms.DateTimeField(
        label=_("Start (Moscow time)"),
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M:%S", attrs={"type": "datetime-local", "step": 1}
        ),
    )

    class Meta:
        model = Race
        fields = ("season", "name", "status", "starts_at", "laps")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["season"].queryset = visible_seasons()
        if self.instance.pk:
            self.initial["starts_at"] = datetime.fromtimestamp(self.instance.starts_at, MOSCOW)

    def clean_starts_at(self) -> int:
        return int(self.cleaned_data["starts_at"].timestamp())


@admin.register(Race, site=site)
class RaceAdmin(EventAdmin):
    form = RaceForm
    fields = RaceForm.Meta.fields
    list_display = ("name", "season", "status", "start_time", "laps")
    list_filter = (("season", admin.RelatedOnlyFieldListFilter), "status")
    list_select_related = ("season",)
    ordering = ("starts_at",)

    @admin.display(description=_("Start (Moscow time)"), ordering="starts_at")
    def start_time(self, obj: Race) -> str:
        return datetime.fromtimestamp(obj.starts_at, MOSCOW).strftime("%d.%m.%Y %H:%M:%S")
