from typing import Any

from django import forms
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from core.models import ApiKey, AuditLog
from core.templatetags.audit import audit_action, audit_author, audit_key, audit_object
from seasons.models import Season
from seasons.services import visible_seasons


class AuditFilters(forms.Form):
    action = forms.ChoiceField(label=_("Action"), required=False)
    actor = forms.ChoiceField(label=_("Author"), required=False)
    object_type = forms.ChoiceField(label=_("Object type"), required=False)
    object_id = forms.IntegerField(
        label=_("Object number"), required=False, min_value=1, max_value=2**63 - 1
    )
    start = forms.DateField(
        label=_("From date"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    end = forms.DateField(
        label=_("To date"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )

    def __init__(self, data: Any, entries: QuerySet[AuditLog]) -> None:
        super().__init__(data, label_suffix="")
        for field, label in (("action", audit_action), ("object_type", audit_object)):
            values = entries.values_list(field, flat=True).distinct().order_by(field)
            self.fields[field].choices = [("", _("All")), *((v, label(v)) for v in values)]
        actors = User.objects.filter(pk__in=entries.values("actor_user_id")).order_by(
            "display_name", "pk"
        )
        choices = [("", _("All"))]
        for user in actors:
            label = audit_author(user)
            if not user.is_anonymized:
                # В option нельзя вставить bdi. Изолируем направление имени символами FSI и PDI.
                label = f"\u2068{label}\u2069 | №{user.pk}"
            choices.append((str(user.pk), label))
        keys = ApiKey.objects.filter(pk__in=entries.values("actor_api_key_id")).order_by(
            "name", "pk"
        )
        choices.extend((f"key:{key.pk}", audit_key(key)) for key in keys)
        if entries.filter(actor_user=None, actor_api_key=None).exists():
            choices.append(("unknown", audit_author(None)))
        self.fields["actor"].choices = choices

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        if data.get("start") and data.get("end") and data["start"] > data["end"]:
            self.add_error("end", _("The end date must not precede the start date."))
        return data


class RulesForm(forms.Form):
    base_version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    body = forms.CharField(
        label=_("Rules text"), strip=False, widget=forms.Textarea(attrs={"rows": 18})
    )


class BanTargetForm(forms.Form):
    target = forms.CharField(label=_("Minecraft nickname or UUID"), max_length=36)


class BanForm(forms.Form):
    scope = forms.ChoiceField(label=_("Ban scope"))
    days = forms.IntegerField(label=_("Days"), min_value=0, required=False)
    hours = forms.IntegerField(label=_("Hours"), min_value=0, required=False)
    reason = forms.CharField(label=_("Reason"), widget=forms.Textarea(attrs={"rows": 2}))
    admin_comment = forms.CharField(
        label=_("Staff comment"), required=False, widget=forms.Textarea(attrs={"rows": 2})
    )

    def __init__(self, *args: Any, season: Season | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if season:
            self.initial["scope"] = str(season.pk)
        seasons = [season] if season else visible_seasons()
        self.fields["scope"].choices = [
            ("", _("Choose a season or all seasons")),
            *((str(item.pk), item.name) for item in seasons),
            ("global", _("All seasons")),
        ]

    def clean(self) -> dict[str, Any]:
        data = super().clean()
        if "days" in data and "hours" in data:
            data["duration"] = (data["days"] or 0) * 24 + (data["hours"] or 0)
            if data["duration"] < 1:
                self.add_error("hours", _("Enter a duration of at least one hour."))
        return data


class ApiKeyForm(forms.Form):
    name = forms.CharField(label=_("Key name"))
    can_read = forms.BooleanField(label=_("Read data"), required=False)
    can_write_scores = forms.BooleanField(label=_("Write scores"), required=False)
    can_change_status = forms.BooleanField(label=_("Change statuses"), required=False)
