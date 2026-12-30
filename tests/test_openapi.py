from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from drf_spectacular.validation import validate_schema
from jsonschema import Draft202012Validator

from core.services import create_api_key
from tests.factories import (
    make_account,
    make_membership,
    make_race,
    make_season,
    make_team,
    make_user,
)

pytestmark = pytest.mark.django_db


def test_documentation_and_download(client: Client) -> None:
    user = make_user(role="admin")
    client.force_login(user)
    page = reverse("staff:api_keys")
    download = reverse("staff:api_schema")
    assert download in client.get(page).text
    key, secret = create_api_key(
        actor=user, name="SecretBot", can_read=True, can_write_scores=False
    )
    html = client.get(page).text
    assert html.index("</table>") < html.index("Документация API")
    assert html.count("Idempotency-Key: finish-42-1") == 1
    assert "Смена статусов" in html
    assert "Authorization: Bearer" in html
    response = client.get(download)
    assert response.status_code == 200 and "attachment" in response["Content-Disposition"]
    for value in (key.name, secret, key.key_hash, key.prefix):
        assert value not in response.text
    schema = response.json()
    validate_schema(schema)
    assert schema["components"]["securitySchemes"]["bearerAuth"] == {
        "type": "http",
        "scheme": "bearer",
    }
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            assert path in html and operation["summary"] in html
            assert operation["security"] == [{"bearerAuth": []}]
            assert operation["x-required-permission"] == (
                "can_read"
                if method == "get"
                else "can_change_status"
                if path.endswith("/status")
                else "can_write_scores"
            )
            for code in ("401", "403", "429"):
                assert operation["responses"][code]["description"] in html
            assert "Retry-After" in operation["responses"]["429"]["headers"]


def test_download_requires_admin(client: Client) -> None:
    url = reverse("staff:api_schema")
    assert client.get(url).status_code == 302
    for role in ("player", "helper", "organizer"):
        client.force_login(make_user(role=role))
        assert client.get(url).status_code == 403


def test_schema_matches_examples_and_live_api(client: Client) -> None:
    call_command("createcachetable", verbosity=0)
    user = make_user(role="admin")
    client.force_login(user)
    schema = client.get(reverse("staff:api_schema")).json()
    _, secret = create_api_key(
        actor=user, name="Server", can_read=True, can_write_scores=True, can_change_status=True
    )
    api = Client(HTTP_AUTHORIZATION=f"Bearer {secret}")
    season = make_season()
    race = make_race(season)
    team = make_team(season)
    account = make_account()
    make_membership(team, account=account)
    make_membership(team, user=make_user(), game_role="pit_stopper")
    paths = schema["paths"]
    results = "/api/v1/races/{race_id}/results"
    post = paths[results]["post"]
    assert any(
        p["in"] == "header" and p["name"] == "Idempotency-Key" and p["required"]
        for p in post["parameters"]
    )
    validator = Draft202012Validator(schema)

    def validate(message: dict, data: Any) -> None:
        media = message["content"]["application/json"]
        check = validator.evolve(schema=media["schema"])
        check.validate(data)
        for example in media.get("examples", {}).values():
            check.validate(example["value"])

    url = results.format(race_id=race.pk)
    body = {"uuid": account.uuid, "time_ticks": 0}
    validate(post["requestBody"], body)

    def submit(data: dict, key: str, expected: int) -> None:
        response = api.post(url, data, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)
        assert response.status_code == expected
        validate(post["responses"][str(expected)], response.json())

    submit(body, "finish", 200)
    submit(body, "", 400)
    submit({**body, "time_ticks": 1}, "finish", 409)
    submit({**body, "uuid": make_account().uuid}, "other", 200)
    assert len(paths) == 8
    for path, item in paths.items():
        route = path.format(season_id=season.pk, race_id=race.pk)
        if path.endswith("/status"):
            operation = item["post"]
            payload = {"status": "running"}
            validate(operation["requestBody"], payload)
            response = api.post(route, payload, content_type="application/json")
            assert response.status_code == 200
            validate(operation["responses"]["200"], response.json())
            continue
        response = api.get(route)
        assert response.status_code == 200
        validate(item["get"]["responses"]["200"], response.json())
        denied = client.get(route)
        assert denied.status_code == 401
        validate(item["get"]["responses"]["401"], denied.json())
