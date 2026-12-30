import json
from collections.abc import Callable
from typing import Any

from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from drf_spectacular.extensions import OpenApiAuthenticationExtension, OpenApiSerializerExtension
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, OpenApiResponse, extend_schema

from api import serializers
from seasons.models import Race, Season


class BearerScheme(OpenApiAuthenticationExtension):
    target_class = "api.authentication.ApiKeyAuthentication"
    name = "bearerAuth"

    def get_security_definition(self, auto_schema: AutoSchema) -> dict[str, str]:
        return {"type": "http", "scheme": "bearer"}


class SubmissionSchema(OpenApiSerializerExtension):
    target_class = serializers.ScoreSubmissionSerializer

    def map_serializer(self, auto_schema: AutoSchema, direction: str) -> dict:
        schema = super().map_serializer(auto_schema, direction)
        schema["additionalProperties"] = False
        schema["properties"]["uuid"]["pattern"] = (
            r"^(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$"
        )
        return schema


ERROR = {"type": "object", "required": ["detail"], "properties": {"detail": {"type": "string"}}}
ERRORS = {
    401: OpenApiResponse(ERROR, description=_("Missing, invalid or revoked API key.")),
    403: OpenApiResponse(ERROR, description=_("The key lacks the required permission.")),
    406: OpenApiResponse(ERROR, description=_("Only JSON responses are available.")),
    429: OpenApiResponse(ERROR, description=_("Rate limit exceeded. See Retry-After in seconds.")),
}
NOT_FOUND = OpenApiResponse(ERROR, description=_("Season or race not found or archived."))
HEADERS = [
    OpenApiParameter("Retry-After", int, OpenApiParameter.HEADER, response=[429]),
    OpenApiParameter("WWW-Authenticate", str, OpenApiParameter.HEADER, response=[401]),
]
PLAYER = {"uuid": "1234567890abcdef1234567890abcdef", "nickname": "Pilot"}
TEAM = {"id": 3, "name": "Falcons", "color": "blue", "color_hex": "#3C44AA"}
SCORE = {"time_ticks": 2400, "penalty_ticks": 0, "place": 1, "points": 25}


def read_operation(
    summary: str, description: str, response: object, example: dict, *, nested: bool = True
) -> Callable:
    errors = {**ERRORS, 404: NOT_FOUND} if nested else ERRORS
    return extend_schema(
        summary=summary,
        description=description,
        parameters=HEADERS,
        extensions={"x-required-permission": "can_read"},
        responses={
            200: OpenApiResponse(response, examples=[OpenApiExample("Success", value=example)]),
            **errors,
        },
    )


version = read_operation(
    _("API version"),
    _("Check read access and the API version."),
    {
        "type": "object",
        "required": ["version"],
        "properties": {"version": {"const": "v1", "type": "string"}},
    },
    {"version": "v1"},
    nested=False,
)
seasons = read_operation(
    _("Seasons"),
    _("All seasons outside the archive, ordered by ID."),
    serializers.SeasonSerializer(many=True),
    {"id": 1, "name": "Winter", "status": "running"},
    nested=False,
)
races = read_operation(
    _("Season races"),
    _("Races ordered by start time. starts_at is a Unix timestamp in seconds."),
    serializers.RaceSerializer(many=True),
    {"id": 2, "name": "Sprint", "starts_at": 1800000000, "laps": 3, "status": "registration"},
)
teams = read_operation(
    _("Season teams"),
    _("Current rosters, racers first. Expired places are excluded."),
    serializers.TeamSerializer(many=True),
    {
        **TEAM,
        "access_mode": "open",
        "members": [{**PLAYER, "game_role": "racer", "is_captain": True}],
    },
)
participants = read_operation(
    _("Season participants"),
    _("verified indicates Microsoft verification. Unlinked players have null UUID and nickname."),
    serializers.ParticipantSerializer(many=True),
    {**PLAYER, "team": TEAM, "game_role": "racer", "verified": True},
)
results = read_operation(
    _("Race standings"),
    _(
        "Ordered by place. Teams come from the race snapshot. "
        "Off-roster players have team set to null."
    ),
    serializers.ResultSerializer(many=True),
    {**PLAYER, "team": TEAM, **SCORE},
)
submission = extend_schema(
    summary=_("Submit a race result"),
    description=_(
        "Use the current race or, if none is running, the next race. "
        "Send only a UUID and non-negative integer ticks. "
        "Reuse the same key for retries. "
        "A new key replaces the time and preserves the penalty."
    ),
    parameters=[
        *HEADERS,
        OpenApiParameter(
            "Idempotency-Key",
            str,
            OpenApiParameter.HEADER,
            required=True,
            pattern=r"\S",
            description=_("A non-empty identifier unique to this submission and API key."),
        ),
    ],
    extensions={"x-required-permission": "can_write_scores"},
    request=serializers.ScoreSubmissionSerializer,
    examples=[
        OpenApiExample(
            "Submission", value={"uuid": PLAYER["uuid"], "time_ticks": 2400}, request_only=True
        )
    ],
    responses={
        200: OpenApiResponse(
            serializers.SavedScoreSerializer,
            examples=[OpenApiExample("Success", value={"uuid": PLAYER["uuid"], **SCORE})],
        ),
        **ERRORS,
        400: OpenApiResponse(
            {
                "type": "object",
                "additionalProperties": {
                    "oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]
                },
            },
            description=_("Invalid request or missing Idempotency-Key."),
        ),
        404: NOT_FOUND,
        409: OpenApiResponse(
            ERROR, description=_("Wrong race or Idempotency-Key reused with different values.")
        ),
        415: OpenApiResponse(ERROR, description=_("Send application/json.")),
    },
)


def status_operation(summary: str, statuses: list[str]) -> Callable:
    status = {"type": "string", "enum": statuses}
    return extend_schema(
        summary=summary,
        description=format_lazy(
            _(
                "The key creator must still be an administrator. "
                "Repeating the current status has no effect. Allowed values: {values}."
            ),
            values=", ".join(statuses),
        ),
        parameters=HEADERS,
        extensions={"x-required-permission": "can_change_status"},
        request={
            "application/json": {
                "type": "object",
                "required": ["status"],
                "additionalProperties": False,
                "properties": {"status": status},
            }
        },
        examples=[OpenApiExample("Status", value={"status": "running"}, request_only=True)],
        responses={
            200: OpenApiResponse(
                {
                    "type": "object",
                    "required": ["id", "status"],
                    "properties": {"id": {"type": "integer"}, "status": status},
                },
                examples=[OpenApiExample("Success", value={"id": 1, "status": "running"})],
            ),
            **ERRORS,
            400: OpenApiResponse(ERROR, description=_("Invalid event status.")),
            404: NOT_FOUND,
            415: OpenApiResponse(ERROR, description=_("Send application/json.")),
        },
    )


season_status = status_operation(_("Change season status"), Season.Status.values)
race_status = status_operation(_("Change race status"), Race.Status.values)


def openapi_schema() -> dict[str, Any]:
    return SchemaGenerator().get_schema(public=True)


def _example(message: dict) -> str:
    examples = message["content"]["application/json"]["examples"]
    return json.dumps(next(iter(examples.values()))["value"], ensure_ascii=False, indent=2)


def documentation() -> list[dict[str, Any]]:
    operations = []
    for path, methods in openapi_schema()["paths"].items():
        for method, operation in methods.items():
            responses = operation["responses"]
            operations.append(
                {
                    "path": path,
                    "method": method.upper(),
                    "permission": operation["x-required-permission"],
                    "summary": operation["summary"],
                    "description": operation["description"],
                    "request": _example(operation["requestBody"])
                    if "requestBody" in operation
                    else None,
                    "response": _example(responses["200"]),
                    "errors": {
                        code: value["description"]
                        for code, value in sorted(responses.items())
                        if code != "200"
                    },
                }
            )
    return operations
