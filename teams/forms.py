from django import forms
from django.utils.translation import gettext_lazy as _

from teams.models import TEAM_NAME_MAX_LENGTH, GameRole, TeamColor


class TeamCreationForm(forms.Form):
    name = forms.CharField(label=_("Team name"), max_length=TEAM_NAME_MAX_LENGTH)
    color = forms.ChoiceField(label=_("Team color"), choices=TeamColor.choices)
    game_role = forms.ChoiceField(
        label=_("Your game role"), choices=GameRole.choices, widget=forms.RadioSelect
    )


class TeamJoinForm(forms.Form):
    game_role = forms.ChoiceField(
        label=_("Your game role"), choices=GameRole.choices, widget=forms.RadioSelect
    )
