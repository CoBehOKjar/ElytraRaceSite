from typing import Any
from uuid import uuid4

from django import forms
from django.utils.translation import gettext_lazy as _

from teams.models import TEAM_NAME_MAX_LENGTH, GameRole, Team, TeamColor
from teams.services import INVITE_HOURS


class InviteForm(forms.Form):
    request_id = forms.UUIDField(initial=uuid4, widget=forms.HiddenInput)
    hours = forms.TypedChoiceField(
        label=_("Invitation duration"),
        choices=INVITE_HOURS,
        coerce=int,
        initial=24,
        widget=forms.RadioSelect,
    )


class TeamAccessForm(forms.Form):
    access_mode = forms.ChoiceField(
        label=_("Access mode"),
        choices=Team.AccessMode.choices,
        initial=Team.AccessMode.OPEN,
        widget=forms.RadioSelect,
    )


class TeamDetailsForm(forms.Form):
    name = forms.CharField(label=_("Team name"), max_length=TEAM_NAME_MAX_LENGTH)
    color = forms.ChoiceField(
        label=_("Team color"),
        choices=TeamColor.choices,
        error_messages={"invalid_choice": _("Choose a valid team color.")},
    )


class TeamCreationForm(TeamAccessForm, TeamDetailsForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["access_mode"].required = False

    def clean_access_mode(self) -> str:
        return self.cleaned_data["access_mode"] or Team.AccessMode.OPEN

    game_role = forms.ChoiceField(
        label=_("Your game role"), choices=GameRole.choices, widget=forms.RadioSelect
    )


class ConfirmPlayerForm(forms.Form):
    game_role = forms.ChoiceField(
        label=_("Player role"),
        choices=GameRole.choices,
        widget=forms.RadioSelect,
        error_messages={"required": _("Choose a game role before adding the player.")},
    )


class ManualPlayerForm(ConfirmPlayerForm):
    nickname = forms.CharField(label=_("Minecraft Java nickname"), max_length=16)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["game_role"].required = False


class TeamJoinForm(forms.Form):
    game_role = forms.ChoiceField(
        label=_("Your game role"), choices=GameRole.choices, widget=forms.RadioSelect
    )


class RoleSwapForm(forms.Form):
    racer = forms.IntegerField(min_value=1)
    pit_stopper = forms.IntegerField(min_value=1)


class MoveMemberForm(forms.Form):
    destination_id = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    confirmation = forms.CharField(required=False)


class GameRoleForm(forms.Form):
    game_role = forms.ChoiceField(choices=GameRole.choices)
    confirmation = forms.CharField(required=False)


class RequestPlayerForm(ConfirmPlayerForm):
    nickname = forms.CharField(label=_("Minecraft Java nickname"), max_length=16)


class RequestMemberForm(forms.Form):
    member_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
