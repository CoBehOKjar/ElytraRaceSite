"""Проверка Minecraft Java через Microsoft, Xbox Live и XSTS."""

import base64
import hashlib
import re
import secrets
from typing import Any, NotRequired, TypedDict
from urllib.parse import urlencode

import httpx
from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import HttpRequest
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from accounts.mojang import Profile
from core.time import now_ts

_OAUTH = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
_MINECRAFT = "https://api.minecraftservices.com"
_SESSION_KEY = "minecraft_verification"
_LIFETIME = 600


class TransferClaim(TypedDict):
    uuid: str
    owner_id: int | None
    replace_id: NotRequired[int | None]


def pending_transfer(request: HttpRequest) -> TransferClaim | None:
    return request.session.get(_SESSION_KEY, {}).get("transfer")


@sensitive_variables()
def authorization_url(
    request: HttpRequest, redirect_uri: str, *, transfer: TransferClaim | None = None
) -> str:
    """Адрес возврата задаёт сайт. В сессии остаётся только текущая попытка."""
    if not settings.MICROSOFT_CLIENT_ID or not settings.MICROSOFT_CLIENT_SECRET:
        raise ValidationError(_("Microsoft sign-in is not configured."), code="not_configured")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(32)
    request.session[_SESSION_KEY] = {
        "state": state,
        "verifier": verifier,
        "user_id": request.user.pk,
        "redirect_uri": redirect_uri,
        "transfer": transfer,
        "expires_at": now_ts() + _LIFETIME,
    }
    query = urlencode(
        {
            "client_id": settings.MICROSOFT_CLIENT_ID,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": "XboxLive.signin",
            "prompt": "select_account",
            "state": state,
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
        }
    )
    return f"{_OAUTH}/authorize?{query}"


@sensitive_variables()
def profile_from_code(request: HttpRequest, *, code: str, state: str) -> Profile:
    attempt = request.session.get(_SESSION_KEY)
    if (
        not attempt
        or attempt["user_id"] != request.user.pk
        or now_ts() >= attempt["expires_at"]
        or not state.isascii()
        or not secrets.compare_digest(state, attempt["state"])
    ):
        raise ValidationError(
            _("Start Microsoft verification again from your profile."), code="invalid_state"
        )
    del request.session[_SESSION_KEY]
    if not code:
        raise ValidationError(_("Microsoft sign-in was cancelled."), code="cancelled")
    data = {
        "client_id": settings.MICROSOFT_CLIENT_ID,
        "client_secret": settings.MICROSOFT_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": attempt["verifier"],
        "redirect_uri": attempt["redirect_uri"],
    }
    try:
        with httpx.Client(timeout=5.0, headers={"Accept": "application/json"}) as client:
            microsoft = _response(client.post(f"{_OAUTH}/token", data=data))
            return _minecraft_profile(client, _text(microsoft, "access_token"))
    except httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, RecursionError:
        raise ValidationError(
            _("Minecraft verification is temporarily unavailable. Try again later."),
            code="unavailable",
        ) from None


@sensitive_variables()
def _response(response: httpx.Response) -> dict[str, Any]:
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError
    if response.status_code == 200:
        return data

    if response.request.url.host in {"user.auth.xboxlive.com", "xsts.auth.xboxlive.com"}:
        match str(data.get("XErr")):
            case "2148916235":
                raise ValidationError(
                    _("Xbox Live is unavailable in your country or region."), code="xbox_region"
                )
            case "2148916233":
                raise ValidationError(
                    _("Create an Xbox profile for this Microsoft account and try again."),
                    code="no_xbox",
                )
            case "2148916236" | "2148916237" | "2148916238":
                raise ValidationError(
                    _("Check the age and family settings of your Xbox account."),
                    code="xbox_family",
                )
    if (
        response.request.url.host == "api.minecraftservices.com"
        and "invalid app registration" in str(data.get("errorMessage", "")).lower()
    ):
        raise ValidationError(
            _("Mojang has not approved this app for Minecraft access."),
            code="app_registration",
        )
    if data.get("error") == "invalid_grant":
        raise ValidationError(
            _("The Microsoft sign-in code is invalid or expired. Sign in again."),
            code="invalid_code",
        )
    if data.get("error") in ("invalid_client", "unauthorized_client", "invalid_scope"):
        raise ValidationError(
            _("Microsoft sign-in is misconfigured. Contact the organizers."),
            code="invalid_client",
        )
    raise ValueError


@sensitive_variables()
def _text(data: dict[str, Any], key: str) -> str:
    if not isinstance(data, dict):
        raise ValueError
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError
    return value


@sensitive_variables()
def _minecraft_profile(client: httpx.Client, access_token: str) -> Profile:
    xbox = _response(
        client.post(
            "https://user.auth.xboxlive.com/user/authenticate",
            json={
                "Properties": {
                    "AuthMethod": "RPS",
                    "SiteName": "user.auth.xboxlive.com",
                    "RpsTicket": f"d={access_token}",
                },
                "RelyingParty": "http://auth.xboxlive.com",
                "TokenType": "JWT",
            },
        )
    )
    xsts = _response(
        client.post(
            "https://xsts.auth.xboxlive.com/xsts/authorize",
            json={
                "Properties": {"SandboxId": "RETAIL", "UserTokens": [_text(xbox, "Token")]},
                "RelyingParty": "rp://api.minecraftservices.com/",
                "TokenType": "JWT",
            },
        )
    )
    user_hash = _text(xsts["DisplayClaims"]["xui"][0], "uhs")
    token = _text(xsts, "Token")
    minecraft = _response(
        client.post(
            f"{_MINECRAFT}/authentication/login_with_xbox",
            json={"identityToken": f"XBL3.0 x={user_hash};{token}"},
        )
    )
    response = client.get(
        f"{_MINECRAFT}/minecraft/profile",
        headers={"Authorization": f"Bearer {_text(minecraft, 'access_token')}"},
    )
    if response.status_code in (204, 404):
        raise ValidationError(
            _("No Minecraft Java profile found. Check your account and open the launcher first."),
            code="no_java",
        )
    profile = _response(response)
    uuid = _text(profile, "id")
    nickname = _text(profile, "name")
    if not re.fullmatch(r"[a-fA-F0-9]{32}", uuid) or not re.fullmatch(
        r"[A-Za-z0-9_]{1,16}", nickname
    ):
        raise ValueError
    return Profile(uuid.lower(), nickname)
