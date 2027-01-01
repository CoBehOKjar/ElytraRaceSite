import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from django import forms
from django.forms.utils import from_current_timezone
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.templatetags.event_time import MOSCOW
from core.time import valid_timezone
from seasons.models import MAX_TEAMS_LIMIT, Race, Season


class SeasonForm(forms.Form):
    name = forms.CharField(label=_("Season name"), max_length=100)
    max_teams = forms.IntegerField(label=_("max teams"), min_value=1, max_value=MAX_TEAMS_LIMIT)
    max_team_size = forms.IntegerField(label=_("max team size"), min_value=1, max_value=2**63 - 1)
    racer = forms.IntegerField(
        label=_("Racers per team"), min_value=0, max_value=2**63 - 1, required=False
    )
    pit_stopper = forms.IntegerField(
        label=_("Pit stoppers per team"), min_value=0, max_value=2**63 - 1, required=False
    )
    swap_mode = forms.ChoiceField(
        label=_("Racer substitution during a race"),
        choices=Season.SwapMode.choices,
        initial=Season.SwapMode.ALLOWED,
        required=False,
    )
    require_verification = forms.BooleanField(
        label=_("Require Microsoft verification"),
        required=False,
        widget=forms.CheckboxInput(attrs={"role": "switch"}),
    )

    def __init__(self, *args: Any, season: Season | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if season:
            for field in (
                "name",
                "max_teams",
                "max_team_size",
                "swap_mode",
                "require_verification",
            ):
                self.initial[field] = getattr(season, field)
            self.initial.update(season.role_limits.values_list("game_role", "max_per_team"))
            self.fields["require_verification"].disabled = True

    def clean_swap_mode(self) -> str:
        # Формы, открытые до обновления, не меняют выбранный режим.
        return self.cleaned_data["swap_mode"] or self.initial.get(
            "swap_mode", Season.SwapMode.ALLOWED
        )


class PointsForm(forms.Form):
    place = forms.IntegerField(label=_("Place"), min_value=1, max_value=2**63 - 1)
    points = forms.IntegerField(label=_("Points"), min_value=0, max_value=2**63 - 1)


class BasePointsFormSet(forms.BaseFormSet):
    def clean(self) -> None:
        seen = set()
        for form in self.forms:
            if form.cleaned_data.get("DELETE"):
                continue
            place = form.cleaned_data.get("place")
            if place is None:
                continue
            if place in seen:
                form.add_error("place", _("This place is already in the table."))
            seen.add(place)

    def rules(self) -> dict[int, int]:
        return {
            row["place"]: row["points"]
            for row in self.cleaned_data
            if row and not row.get("DELETE")
        }


PointsFormSet = forms.formset_factory(
    PointsForm, formset=BasePointsFormSet, extra=0, can_delete=True
)


class RaceSettingsForm(forms.Form):
    track_url = forms.URLField(
        label=_("Direct image link"),
        required=False,
        max_length=2048,
        widget=forms.URLInput(attrs={"placeholder": "https://…", "autocomplete": "off"}),
    )
    track_image = forms.FileField(
        label=_("Track image"),
        required=False,
        widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
    )
    remove_image = forms.BooleanField(label=_("Remove track image"), required=False)
    name = forms.CharField(label=_("Race name"), max_length=100)
    difficulty = forms.ChoiceField(
        label=_("Race difficulty"),
        choices=Race.Difficulty.choices,
        initial=Race.Difficulty.MEDIUM,
        widget=forms.RadioSelect,
        required=False,
    )
    starts_at = forms.CharField(
        widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1}),
    )
    auto_start = forms.BooleanField(
        label=_("Start automatically at the scheduled time"), required=False
    )
    laps = forms.IntegerField(label=_("Number of laps"), min_value=1, max_value=2**63 - 1)

    def __init__(self, *args: Any, race: Race | None, zone: str | None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.zone = ZoneInfo(zone) if zone and valid_timezone(zone) else MOSCOW
        self.fields["starts_at"].label = _("Race start (%(zone)s)") % {"zone": self.zone.key}
        self.race = race
        if race:
            self.initial.update(
                name=race.name,
                difficulty=race.difficulty,
                starts_at=datetime.fromtimestamp(race.starts_at, self.zone)
                .replace(tzinfo=None)
                .isoformat(),
                auto_start=race.auto_start,
                laps=race.laps,
            )

    def clean_starts_at(self) -> int:
        value = self.cleaned_data["starts_at"]
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2})?", value):
            raise forms.ValidationError(_("Enter the start date and time."))
        try:
            local = datetime.fromisoformat(value)
            # При повторе часа осенью сохраняем точный момент ранее назначенного старта.
            if self.race and local.isoformat() == self.initial["starts_at"]:
                return self.race.starts_at
            with timezone.override(self.zone):
                starts_at = int(from_current_timezone(local).astimezone(UTC).timestamp())
                if starts_at < 0:
                    raise forms.ValidationError(_("Enter the start date and time."))
                return starts_at
        except (ValueError, OverflowError) as exc:
            raise forms.ValidationError(_("Enter the start date and time.")) from exc

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        if data.get("track_image") and data.get("track_url"):
            self.add_error("track_url", _("Choose a file or a link."))
        if data.get("remove_image") and (data.get("track_image") or data.get("track_url")):
            self.add_error("track_image", _("Choose either a new image or removal."))
        return data
