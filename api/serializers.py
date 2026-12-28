from rest_framework import serializers

from scores.models import RaceRoster
from seasons.models import Race, Season
from teams.models import TEAM_COLOR_HEX, Team


class SeasonSerializer(serializers.ModelSerializer):
    class Meta:
        model = Season
        fields = ("id", "name", "status")


class RaceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Race
        fields = ("id", "name", "starts_at", "laps", "status")


class PlayerSerializer(serializers.Serializer):
    uuid = serializers.CharField(source="account.uuid", allow_null=True)
    nickname = serializers.CharField(source="account.nickname", allow_null=True)


class MemberSerializer(PlayerSerializer):
    game_role = serializers.CharField()
    is_captain = serializers.BooleanField()


class TeamInfoSerializer(serializers.Serializer):
    id = serializers.IntegerField(allow_null=True)
    name = serializers.CharField()
    color = serializers.CharField()
    color_hex = serializers.SerializerMethodField()

    def get_color_hex(self, team: Team) -> str:
        return TEAM_COLOR_HEX[team.color]


class TeamSerializer(TeamInfoSerializer):
    access_mode = serializers.CharField()
    members = MemberSerializer(many=True)


class ParticipantSerializer(PlayerSerializer):
    team = TeamInfoSerializer()
    game_role = serializers.CharField()
    verified = serializers.BooleanField(source="account.verified", default=False)


class SnapshotTeamSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    name = serializers.CharField(source="team_name")
    color = serializers.CharField(source="team_color")
    color_hex = serializers.SerializerMethodField()

    def get_id(self, roster: RaceRoster) -> int | None:
        return roster.original_team_id or roster.team_id

    def get_color_hex(self, roster: RaceRoster) -> str:
        return TEAM_COLOR_HEX[roster.team_color]


class ResultSerializer(PlayerSerializer):
    place = serializers.IntegerField()
    team = SnapshotTeamSerializer(source="roster", allow_null=True)
    points = serializers.IntegerField()
    time_ticks = serializers.IntegerField()
    penalty_ticks = serializers.IntegerField()
