from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

from seasons.models import MAX_TEAMS_LIMIT, Season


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
    require_verification = forms.BooleanField(
        label=_("Require Microsoft verification"), required=False
    )

    def __init__(self, *args: Any, season: Season | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if season:
            for field in ("name", "max_teams", "max_team_size", "require_verification"):
                self.initial[field] = getattr(season, field)
            self.initial.update(season.role_limits.values_list("game_role", "max_per_team"))
            self.fields["require_verification"].disabled = True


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
