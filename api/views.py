from django.db.models import QuerySet
from drf_spectacular.utils import extend_schema_view
from rest_framework.generics import ListAPIView
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from api import schema, serializers, services
from scores.models import ScoreEntry
from seasons.models import Race, Season
from seasons.services import visible_seasons
from teams.models import Membership, Team


class SeasonStatusView(APIView):
    changes_status = True

    @schema.season_status
    def post(self, request: Request, season_id: int) -> Response:
        return Response(
            services.set_status(
                actor=request.auth, data=request.data, model=Season, event_id=season_id
            )
        )


class RaceStatusView(APIView):
    changes_status = True

    @schema.race_status
    def post(self, request: Request, race_id: int) -> Response:
        return Response(
            services.set_status(actor=request.auth, data=request.data, model=Race, event_id=race_id)
        )


class ApiVersionView(APIView):
    @schema.version
    def get(self, request: Request) -> Response:
        return Response({"version": "v1"})


@extend_schema_view(get=schema.seasons)
class SeasonList(ListAPIView):
    serializer_class = serializers.SeasonSerializer

    def get_queryset(self) -> QuerySet[Season]:
        return visible_seasons()


@extend_schema_view(get=schema.races)
class RaceList(ListAPIView):
    serializer_class = serializers.RaceSerializer

    def get_queryset(self) -> QuerySet[Race]:
        return services.season_races(self.kwargs["season_id"])


@extend_schema_view(get=schema.teams)
class TeamList(ListAPIView):
    serializer_class = serializers.TeamSerializer

    def get_queryset(self) -> QuerySet[Team]:
        return services.season_teams(self.kwargs["season_id"])


@extend_schema_view(get=schema.participants)
class ParticipantList(ListAPIView):
    serializer_class = serializers.ParticipantSerializer

    def get_queryset(self) -> QuerySet[Membership]:
        return services.season_participants(self.kwargs["season_id"])


@extend_schema_view(get=schema.results)
class RaceResultList(ListAPIView):
    accepts_scores = True
    serializer_class = serializers.ResultSerializer

    def get_queryset(self) -> QuerySet[ScoreEntry]:
        return services.race_results(self.kwargs["race_id"])

    @schema.submission
    def post(self, request: Request, race_id: int) -> Response:
        serializer = serializers.ScoreSubmissionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        status, body = services.submit_result(
            actor=request.auth,
            race_id=race_id,
            key=request.headers.get("Idempotency-Key", "").strip(),
            **serializer.validated_data,
        )
        return Response(body, status=status)
