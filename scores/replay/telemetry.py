"""Разбор TXT вне транзакции основной базы. Временная SQLite ограничивает расход памяти."""

import math
import re
import sqlite3
from collections import deque
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from itertools import groupby
from tempfile import SpooledTemporaryFile
from typing import BinaryIO

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.utils.translation import gettext as _

MAX_BYTES = 100 * 1024 * 1024
MAX_ROWS = 1_500_000
MAX_PLAYERS = 100
EVENT_DRIFT = 10
NAME = re.compile(r"[a-zA-Z0-9_]{1,16}")
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")


@dataclass
class Recording:
    names: list[str]
    skipped: list[str]
    db: sqlite3.Connection
    ids: dict[str, int]
    positions: BinaryIO
    events: BinaryIO

    def write_csv(self, names: list[str]) -> None:
        self.db.execute("CREATE TABLE mapping (player INTEGER PRIMARY KEY, output_id INTEGER)")
        self.db.executemany(
            "INSERT INTO mapping VALUES (?,?)",
            [(self.ids[nick.lower()], pid) for pid, nick in enumerate(names)],
        )
        rows = self.db.execute("""SELECT x,y,z,flags,output_id,tick FROM sample
            JOIN mapping USING(player)
            ORDER BY tick,output_id""")
        for x, y, z, flags, player, tick in rows:
            if x is not None:
                xyz = "|".join(f"{n:.10f}".rstrip("0").rstrip(".") for n in (x, y, z))
                self.positions.write(f"{xyz}|{player}|{tick}\n".encode())
            if flags is not None:
                self.events.write(
                    f"{flags & 1}|{(flags >> 1) & 1}|{(flags >> 2) & 1}|{player}|{tick}\n".encode()
                )
        self.positions.seek(0)
        self.events.seek(0)


def _read(
    files: list[UploadedFile],
) -> Iterator[tuple[int, str, int, float, float, float, int | None]]:
    if not files or sum(f.size for f in files) > MAX_BYTES:
        raise ValidationError(_("Select TXT files totalling at most 100 MiB."))
    count = 0
    for source, upload in enumerate(files):
        if not upload.name.lower().endswith(".txt"):
            raise ValidationError(_("Only TXT recordings are supported."))
        upload.seek(0)
        for line_no, raw in enumerate(upload, 1):
            if not raw.strip():
                continue
            count += 1
            if count > MAX_ROWS:
                raise ValidationError(
                    _("The recording exceeds %(limit)d rows."), params={"limit": MAX_ROWS}
                )
            try:
                if len(raw) > 256:
                    raise ValueError
                text = raw.decode("utf-8-sig" if line_no == 1 else "utf-8")
                action, x, y, z, nick, tick = (v.strip() for v in text.split("|"))
                if not NAME.fullmatch(nick) or not re.fullmatch(r"[0-9]{1,15}", tick):
                    raise ValueError
                if action == "1" and all(NUMBER.fullmatch(v) for v in (x, y, z)):
                    a, b, c = float(x), float(y), float(z)
                    if not all(math.isfinite(v) and abs(v) <= 30_000_000 for v in (a, b, c)):
                        raise ValueError
                    yield source, nick, int(tick), a, b, c, None
                elif action == "2" and all(v in ("0", "1") for v in (x, y, z)):
                    flags = int(x) + 2 * int(y) + 4 * int(z)
                    yield source, nick, int(tick), 0, 0, 0, flags
                else:
                    raise ValueError
            except ValueError as exc:
                raise ValidationError(
                    _("Invalid recording in %(file)s, line %(line)d."),
                    params={"file": upload.name, "line": line_no},
                ) from exc


def _merge_events(db: sqlite3.Connection) -> None:
    rows = db.execute("SELECT player,tick,source,flags FROM event ORDER BY player,tick,source")
    for player, stream in groupby(rows, key=lambda row: row[0]):
        # Для каждого флага храним первый тик и файлы, уже отметившие это событие.
        recent: dict[int, deque[tuple[int, set[int]]]] = {flag: deque() for flag in (1, 2, 4)}
        for tick, samples in groupby(stream, key=lambda row: row[1]):
            sources: dict[int, set[int]] = {1: set(), 2: set(), 4: set()}
            for _player, _tick, source, flags in samples:
                for flag in sources:
                    if flags & flag:
                        sources[flag].add(source)
            merged = 0
            for flag, files in sources.items():
                if not files:
                    continue
                window = recent[flag]
                while window and tick - window[0][0] > EVENT_DRIFT:
                    window.popleft()
                # Одно наблюдение из файла может подтвердить только одно событие.
                for _start, previous in window:
                    if files.isdisjoint(previous):
                        previous.update(files)
                        break
                else:
                    window.append((tick, files))
                    merged |= flag
            if merged or not any(sources.values()):
                db.execute(
                    """INSERT INTO sample(player,tick,flags) VALUES(?,?,?)
                    ON CONFLICT(player,tick) DO UPDATE SET flags=excluded.flags""",
                    (player, tick, merged),
                )


@contextmanager
def parse_recording(files: list[UploadedFile]) -> Iterator[Recording]:
    with (
        closing(sqlite3.connect("")) as db,
        SpooledTemporaryFile(max_size=1024 * 1024) as positions,
        SpooledTemporaryFile(max_size=1024 * 1024) as events,
    ):
        db.execute("""CREATE TABLE sample (
            player INTEGER, tick INTEGER, x REAL, y REAL, z REAL, flags INTEGER,
            PRIMARY KEY(player,tick)
        ) WITHOUT ROWID""")
        db.execute("""CREATE TABLE event (
            player INTEGER, tick INTEGER, source INTEGER, flags INTEGER,
            PRIMARY KEY(player,tick,source)
        ) WITHOUT ROWID""")
        names: dict[str, str] = {}
        ids: dict[str, int] = {}
        seen = set()
        for source, nick, tick, x, y, z, flags in _read(files):
            key = nick.lower()
            pid = ids.setdefault(key, len(ids))
            names.setdefault(key, nick)
            if len(ids) > MAX_PLAYERS:
                raise ValidationError(
                    _("The recording exceeds %(limit)d players."), params={"limit": MAX_PLAYERS}
                )
            if flags is not None:
                db.execute(
                    """INSERT INTO event(player,tick,source,flags) VALUES(?,?,?,?)
                    ON CONFLICT(player,tick,source) DO UPDATE SET flags=flags | excluded.flags""",
                    (pid, tick, source, flags),
                )
            else:
                seen.add(pid)
                # При третьем совпадении используется уже усреднённая точка первых двух.
                db.execute(
                    """INSERT INTO sample(player,tick,x,y,z) VALUES(?,?,?,?,?)
                ON CONFLICT(player,tick) DO UPDATE SET
                    x=coalesce((x+excluded.x)/2,excluded.x),
                    y=coalesce((y+excluded.y)/2,excluded.y),
                    z=coalesce((z+excluded.z)/2,excluded.z)""",
                    (pid, tick, x, y, z),
                )
        if not names:
            raise ValidationError(_("The recording contains no positions."))
        _merge_events(db)
        candidates = [nick for i, nick in enumerate(names.values()) if i in seen]
        skipped = [nick for i, nick in enumerate(names.values()) if i not in seen]
        yield Recording(candidates, skipped, db, ids, positions, events)
