import re
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from accounts.models import MinecraftAccount
from scores.services import result_accounts
from seasons.models import Race


class RaceTimeField(forms.Field):
    widget = forms.TextInput

    def to_python(self, value: str | None) -> int | None:
        if not value:
            return None
        match = re.fullmatch(r"([0-9]{2}):([0-5][0-9]):([0-9]{3})", value.strip())
        if not match:
            raise ValidationError(_("Enter a time like 02:15:075. Seconds must be from 00 to 59."))
        minutes, seconds, milliseconds = map(int, match.groups())
        return (minutes * 60 + seconds) * 20 + (milliseconds + 49) // 50


class PlayerField(forms.ModelChoiceField):
    def label_from_instance(self, obj: MinecraftAccount) -> str:
        return obj.nickname or obj.uuid or f"{_('Anonymous player')} №{obj.pk}"


class ResultForm(forms.Form):
    account = PlayerField(label=_("Player"), queryset=None, empty_label=_("Choose a player"))
    time_ticks = RaceTimeField(
        label=_("Race time"), widget=forms.TextInput(attrs={"placeholder": "02:15:075"})
    )
    penalty_ticks = RaceTimeField(
        label=_("Time penalty"),
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "00:00:000"}),
    )

    def __init__(self, *args: Any, race: Race, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = result_accounts(race)
        self.fields["time_ticks"].required = race.status != Race.Status.FINISHED

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        if not self.errors and data.get("time_ticks") is None and data.get("penalty_ticks") is None:
            self.add_error("time_ticks", _("Enter a race time or a penalty."))
        return data
