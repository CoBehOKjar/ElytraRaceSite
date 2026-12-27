import re
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from accounts.models import MinecraftAccount
from core.templatetags.event_time import race_time
from scores.models import ScoreEntry
from scores.services import result_accounts
from seasons.models import Race


class RaceTimeField(forms.Field):
    def widget_attrs(self, widget: forms.Widget) -> dict[str, str]:
        return {"data-race-time": "", "autocomplete": "off"}

    def to_python(self, value: str | None) -> int | None:
        if not value:
            return None
        value = value.strip()
        duration = re.fullmatch(r"([0-9]{1,7})(ms|мс|s|с)", value.lower())
        if duration:
            total_ms = int(duration[1]) * (1000 if duration[2] in ("s", "с") else 1)
            if total_ms >= 100 * 60 * 1000:
                raise ValidationError(_("Enter a time below 100 minutes."))
            return (total_ms + 49) // 50

        value = value.replace(",", ":").replace(".", ":")
        compact = re.fullmatch(r"([0-9]{2})([0-9]{2})(?::?([0-9]{1,3}))?", value)
        if compact:
            value = ":".join(part for part in compact.groups() if part)
        match = re.fullmatch(r"([0-9]{1,2}):([0-5][0-9])(?::([0-9]{1,3}))?", value)
        if not match:
            raise ValidationError(
                _("Enter a time like 2:15 or 2:15:05. Seconds must be from 00 to 59.")
            )
        minutes, seconds = int(match[1]), int(match[2])
        milliseconds = int((match[3] or "").ljust(3, "0"))
        return (minutes * 60 + seconds) * 20 + (milliseconds + 49) // 50


class PlayerField(forms.ModelChoiceField):
    def label_from_instance(self, obj: MinecraftAccount) -> str:
        return obj.nickname or obj.uuid or f"{_('Anonymous player')} №{obj.pk}"


class ResultForm(forms.Form):
    account = PlayerField(label=_("Player"), queryset=None, empty_label=_("Choose a player"))
    time_ticks = RaceTimeField(
        label=_("Race time"), widget=forms.TextInput(attrs={"placeholder": "2:15:075"})
    )
    penalty_ticks = RaceTimeField(
        label=_("Time penalty"),
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "00:00:000"}),
    )

    def __init__(
        self, *args: Any, race: Race, entry: ScoreEntry | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        players = result_accounts(race)
        if entry is not None:
            players = players.filter(pk=entry.account_id)
            self.fields["account"].disabled = True
            self.initial.update(account=entry.account_id, time_ticks=race_time(entry.time_ticks))
            if race.status == Race.Status.FINISHED:
                self.initial["penalty_ticks"] = race_time(entry.penalty_ticks)
        self.fields["account"].queryset = players
        self.fields["time_ticks"].required = race.status != Race.Status.FINISHED

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        if not self.errors and data.get("time_ticks") is None and data.get("penalty_ticks") is None:
            self.add_error("time_ticks", _("Enter a race time or a penalty."))
        return data
