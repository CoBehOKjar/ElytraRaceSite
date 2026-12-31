"""Импорт записей и выбор опубликованной версии."""

from dataclasses import dataclass
from functools import partial
from uuid import uuid4

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files import File
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils.translation import gettext as _

from accounts import mojang
from accounts.models import MinecraftAccount, User
from accounts.services import SearchLimitExceeded, head_reference, lookup_minecraft
from core.services import has_role, record_audit
from core.time import now_ts
from scores.models import RaceReplay, ReplayPlayer
from scores.replay.telemetry import parse_recording
from scores.replay.track import prepare_track
from seasons.models import Race
from seasons.services import visible_races
from teams.models import TEAM_COLOR_HEX, Membership


@dataclass(frozen=True)
class Participant:
    nick: str
    uuid: str
    account_id: int | None


def _operator(actor: User) -> User:
    current = User.objects.filter(pk=actor.pk).first()
    if not current or not has_role(current, User.Role.ORGANIZER):
        raise PermissionDenied
    return current


def _participants(actor: User, names: list[str], skipped: list[str]) -> list[Participant]:
    local = (
        MinecraftAccount.objects.filter(uuid__isnull=False)
        .annotate(normalized=Lower("nickname"))
        .filter(normalized__in=[nick.lower() for nick in names])
        .exclude(user__is_anonymized=True)
    )
    by_name = {}
    for account in local:
        # При конфликте устаревших ников проверяем актуальное имя через Mojang.
        key = account.nickname.lower()
        by_name[key] = account if key not in by_name else None
    participants = []
    seen = set()
    for nick in names:
        account = by_name.get(nick.lower())
        if account:
            profile = Participant(nick, account.uuid, account.pk)
        else:
            try:
                found = cache.get(f"mojang:name:{nick.lower()}")
                if not isinstance(found, mojang.Profile):
                    found = lookup_minecraft(actor, nick)
            except SearchLimitExceeded:
                raise
            except ValidationError:
                skipped.append(nick)
                continue
            profile = Participant(nick, found.uuid, None)
        if profile.uuid in seen:
            raise ValidationError(
                _("Two nicknames refer to the same Minecraft account: %s.") % nick
            )
        seen.add(profile.uuid)
        participants.append(profile)
    if not participants:
        raise ValidationError(_("No players with a position and UUID: %s.") % ", ".join(skipped))
    return participants


def _account(player: Participant) -> MinecraftAccount:
    if player.account_id is not None:
        account = MinecraftAccount.objects.filter(pk=player.account_id, uuid=player.uuid).first()
        if not account:
            raise ValidationError(_("The Minecraft account changed during import. Try again."))
        return account
    account, _created = MinecraftAccount.objects.get_or_create(
        uuid=player.uuid,
        defaults={
            "nickname": player.nick,
            "nickname_synced_at": now_ts(),
        },
    )
    if not account.nickname:
        account.nickname = player.nick
        account.nickname_synced_at = now_ts()
        account.save(update_fields=["nickname", "nickname_synced_at"])
    return account


def _publish(actor: User, replay: RaceReplay, *, upload: bool) -> None:
    versions = RaceReplay.objects.filter(race_id=replay.race_id, published=True)
    old = versions.first()
    if old == replay:
        return
    versions.update(published=False)
    replay.published = True
    replay.save(update_fields=["published"])
    record_audit(
        actor_user=actor,
        object_type="race",
        object_id=replay.race_id,
        action="replay_upload" if upload else "replay_publish",
        before={"replay_id": old.pk} if old else None,
        after={"replay_id": replay.pk},
    )


@transaction.atomic
def publish_replay(*, actor: User, race: Race, replay_id: int) -> None:
    operator = _operator(actor)
    current = visible_races().get(pk=race.pk, season__archived_at=None)
    replay = current.replays.get(pk=replay_id)
    _publish(operator, replay, upload=False)


def upload_replay_track(*, actor: User, race: Race, track: UploadedFile | None) -> None:
    _operator(actor)
    if track is None:
        raise ValidationError(_("Select an SVG map."))
    prepared = prepare_track(track)
    path = default_storage.save(f"replays/{race.pk}/maps/{uuid4().hex}", prepared)
    try:
        with transaction.atomic():
            operator = _operator(actor)
            current = visible_races().get(pk=race.pk, season__archived_at=None)
            previous = current.replay_track.name
            current.replay_track = path
            current.save(update_fields=["replay_track"])
            record_audit(
                actor_user=operator,
                object_type="race",
                object_id=current.pk,
                action="replay_track_upload",
                before={"replay_track": previous},
                after={"replay_track": path},
            )
            # Старые версии сохраняют ссылки на свои исходные карты.
            if previous and not current.replays.filter(track=previous).exists():
                transaction.on_commit(partial(default_storage.delete, previous), robust=True)
    except Exception:
        default_storage.delete(path)
        raise


def import_replay(
    *, actor: User, race: Race, files: list[UploadedFile]
) -> tuple[RaceReplay, list[str]]:
    operator = _operator(actor)
    prefix = f"replays/{race.pk}/{uuid4().hex}"
    stored = {}
    with parse_recording(files) as data:
        players = _participants(operator, data.names, data.skipped)
        data.write_csv([player.nick for player in players])
        try:
            for field, content in (
                ("positions", File(data.positions)),
                ("events", File(data.events)),
            ):
                stored[field] = default_storage.save(f"{prefix}/{field}", content)
            with transaction.atomic():
                operator = _operator(actor)
                current = visible_races().get(pk=race.pk, season__archived_at=None)
                replay = RaceReplay.objects.create(race=current, created_by=operator, **stored)
                ReplayPlayer.objects.bulk_create(
                    [
                        ReplayPlayer(replay=replay, player_id=i, account=_account(player))
                        for i, player in enumerate(players)
                    ]
                )
                _publish(operator, replay, upload=True)
        except Exception:
            # При откате БД убираем только файлы незавершённого импорта.
            for path in stored.values():
                default_storage.delete(path)
            raise
        return replay, data.skipped


def mapping_csv(replay: RaceReplay) -> str:
    return "".join(
        f"{uuid or ''}|{pid}\n"
        for uuid, pid in replay.players.values_list("account__uuid", "player_id")
    )


def public_players(replay: RaceReplay, *, archived: bool) -> list[dict[str, object]]:
    race = replay.race
    colors = dict(race.roster.values_list("account_id", "team_color"))
    if not colors and not archived and not race.scores.exists():
        colors = dict(
            Membership.objects.filter(season=race.season).values_list("account_id", "team__color")
        )
    players = []
    for item in replay.players.select_related("account"):
        account = item.account
        name = account.nickname if account.uuid else None
        players.append(
            {
                "id": item.player_id,
                "name": name or _("Anonymous player"),
                "head": reverse("player_skin", args=[head_reference(account.pk, archived=archived)])
                if name
                else "",
                "color": TEAM_COLOR_HEX.get(colors.get(account.pk), "#9aa8b4"),
                "team": colors.get(account.pk),
            }
        )
    return players
