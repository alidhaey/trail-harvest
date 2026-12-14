"""Opciones, resultado y conversión de una partida de FICS (PGN de
ficsgames.org) a ``chess_games``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ...common import chess
from ...common.db import ChessGameRecord
from ...common.runner import RunResult
from .client import GameBotGame

SOURCE = "fics"
RAW_EXT = "pgn"
ID_TAG = "FICSGamesDBGameNo"
FIRST_YEAR = 1999  # la base de datos empieza en noviembre de 1999

# Hora del servidor de FICS, en la que vienen Date/Time del PGN (página About
# de ficsgames.org): del Este desde el 5 de diciembre de 2014, del Pacífico
# antes. Comprobado con `history` del servidor (2026-12-14).
EASTERN = ZoneInfo("America/New_York")
PACIFIC = ZoneInfo("America/Los_Angeles")
EASTERN_SINCE = date(2014, 12, 5)

# "FICS rated blitz game", "FICS unrated crazyhouse game", "FICS rated wild/fr game"
_EVENT = re.compile(r"^FICS (rated|unrated) (\S+) game$")
SPEEDS = {"lightning", "blitz", "standard", "untimed"}
# Variantes de FICS → nombres habituales (Lichess y Chess.com dicen chess960).
VARIANTS = {"wild/fr": "chess960"}
# "{[%emt 00:00:07]}" o "{[%emt 1.159]}"
_EMT = re.compile(r"\[%emt\s+([\d:.]+)\]")


def server_time_to_utc(day: str | None, clock: str | None) -> str | None:
    """``Date``/``Time`` del PGN (hora del servidor) → ISO 8601 UTC.

    El día del cambio (2014-12-05) se toma entero como hora del Este: la hora
    exacta no está publicada. En el cambio de hora de otoño, la hora repetida
    se toma como la primera.
    """
    if not day or not clock:
        return None
    try:
        local = datetime.strptime(f"{day} {clock}", "%Y.%m.%d %H:%M:%S")
    except ValueError:
        return None
    tz = EASTERN if local.date() >= EASTERN_SINCE else PACIFIC
    return local.replace(tzinfo=tz).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_to_server_time(iso_utc: str) -> tuple[str, str]:
    """Inverso de :func:`server_time_to_utc`: ``(Date, Time)`` para el PGN."""
    dt = datetime.strptime(iso_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    local = dt.astimezone(EASTERN)
    if local.date() < EASTERN_SINCE:
        local = dt.astimezone(PACIFIC)
    return local.strftime("%Y.%m.%d"), local.strftime("%H:%M:%S")


# Zonas con las que GameBot escribe el inicio ("Tue Mar 10, 12:52 PDT 2026").
_TZ_OFFSETS = {"PST": -8, "PDT": -7, "MST": -7, "MDT": -6, "CST": -6, "CDT": -5, "EST": -5, "EDT": -4, "GMT": 0, "UTC": 0}


def gamebot_start_to_utc(text: str) -> str | None:
    """``Tue Mar 10, 12:52 PDT 2026`` → ``2026-03-10T19:52:00Z``. GameBot no da
    los segundos. (El epoch de su listado no sirve: va desplazado +4/+5 h.)"""
    m = re.fullmatch(r"\w{3} (\w{3} +\d{1,2}),\s+(\d{1,2}:\d{2}) ([A-Z]{3}) (\d{4})", text.strip())
    if not m or m.group(3) not in _TZ_OFFSETS:
        return None
    try:
        local = datetime.strptime(f"{m.group(1)} {m.group(4)} {m.group(2)}", "%b %d %Y %H:%M")
    except ValueError:
        return None
    return (local - timedelta(hours=_TZ_OFFSETS[m.group(3)])).strftime("%Y-%m-%dT%H:%M:%SZ")


def gamebot_pgn(game: GameBotGame) -> str:
    """PGN como el de ficsgames.org, montado con lo que da GameBot: sin
    ``%emt`` ni relojes ni RD."""
    e = game.entry
    start = gamebot_start_to_utc(game.started)
    day, clock = utc_to_server_time(start) if start else ("????.??.??", "??:??:??")
    tags = [
        ("Event", f"FICS {'rated' if e.rated else 'unrated'} {e.kind} game"),
        ("Site", "FICS freechess.org"),
        (ID_TAG, e.game_id),
        ("White", e.white),
        ("Black", e.black),
        ("WhiteElo", str(e.white_elo)),
        ("BlackElo", str(e.black_elo)),
        ("TimeControl", f"{e.base_min * 60}+{e.inc_s}"),
        ("Date", day),
        ("Time", clock),
        ("ECO", e.eco),
        ("PlyCount", str(len(game.moves))),
        ("Result", e.result),
    ]
    words = []
    for i, move in enumerate(game.moves):
        words.append(f"{i // 2 + 1}. {move}" if i % 2 == 0 else move)
    if game.ending:
        words.append("{" + game.ending.replace("}", ")") + "}")
    words.append(e.result)
    header = "\n".join(f'[{k} "{v}"]' for k, v in tags)
    return f"{header}\n\n{' '.join(words)}\n"


def speed_from_time_control(tc: str | None) -> str | None:
    """Ritmo de FICS según la duración prevista: base + 2/3 del incremento
    (en minutos): 0 sin reloj, < 3 lightning, < 15 blitz, si no standard."""
    m = re.fullmatch(r"(\d+)\+(\d+)", tc or "")
    if not m:
        return None
    base_s, inc_s = int(m.group(1)), int(m.group(2))
    if base_s == 0 and inc_s == 0:
        return "untimed"
    minutes = base_s / 60 + inc_s * 2 / 3
    if minutes < 3:
        return "lightning"
    if minutes < 15:
        return "blitz"
    return "standard"


def parse_emt(value: str) -> float | None:
    """``00:01:07`` → 67; ``1.159`` → 1.159."""
    try:
        parts = [float(p) for p in value.split(":")]
    except ValueError:
        return None
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


def move_times(pgn: str) -> list[float | int]:
    """Segundos empleados en cada media jugada, en orden (``%emt``)."""
    out: list[float | int] = []
    for raw in _EMT.findall(pgn.split("\n\n", 1)[-1]):
        s = parse_emt(raw)
        if s is not None:
            out.append(int(s) if s.is_integer() else s)
    return out


def _int(value: str | None) -> int | None:
    try:
        n = int(value or "")
    except ValueError:
        return None
    return n if n > 0 else None


@dataclass(frozen=True)
class FicsGame:
    """Una partida del PGN anual de ficsgames.org, ya separada."""

    game_id: str
    pgn: str = field(repr=False)  # el texto de la partida (fin de línea \n)
    tags: dict[str, str] = field(repr=False, compare=False)
    via: str = "web"  # "web" (ficsgames.org) o "gamebot" (respaldo, sin tiempos)

    @classmethod
    def parse(cls, pgn: str, via: str = "web") -> FicsGame:
        tags = chess.pgn_tags(pgn)
        game_id = tags.get(ID_TAG, "")
        if not game_id.isdigit():
            raise ValueError(f"partida sin {ID_TAG}")
        return cls(game_id=game_id, pgn=pgn.strip(), tags=tags, via=via)

    @classmethod
    def from_gamebot(cls, game: GameBotGame) -> FicsGame:
        return cls.parse(gamebot_pgn(game), via="gamebot")

    @property
    def played_at_utc(self) -> str | None:
        return server_time_to_utc(self.tags.get("Date"), self.tags.get("Time"))

    @property
    def rated(self) -> bool | None:
        m = _EVENT.match(self.tags.get("Event", ""))
        return None if m is None else m.group(1) == "rated"

    @property
    def kind(self) -> str | None:
        """Tipo de partida del ``Event``: ``blitz``, ``crazyhouse``, ``wild/fr``…"""
        m = _EVENT.match(self.tags.get("Event", ""))
        return m.group(2) if m else None

    def raw_path(self, account: str) -> str:
        """Fichero del mes UTC de **inicio**, como Lichess."""
        return chess.raw_rel_path(SOURCE, account, self.played_at_utc, RAW_EXT)

    def to_record(self, account: str) -> ChessGameRecord:
        t = self.tags
        white, black = t.get("White"), t.get("Black")
        color = chess.my_color(account, white, black)
        result = t.get("Result") if t.get("Result") in ("1-0", "0-1", "1/2-1/2", "*") else "*"
        kind = self.kind
        if kind in SPEEDS or kind is None:
            speed, variant = kind or speed_from_time_control(t.get("TimeControl")), "standard"
        else:
            speed, variant = speed_from_time_control(t.get("TimeControl")), VARIANTS.get(kind, kind)
        elo = {chess.WHITE: _int(t.get("WhiteElo")), chess.BLACK: _int(t.get("BlackElo"))}
        other = {chess.WHITE: chess.BLACK, chess.BLACK: chess.WHITE}
        raw: dict[str, Any] = {"tags": t, "move_times_s": move_times(self.pgn), "via": self.via}
        if self.via == "gamebot":
            raw["move_times_s"] = None  # sin tiempos: se completan cuando la web la dé
        return ChessGameRecord(
            source=SOURCE,
            game_id=self.game_id,
            account=account,
            played_at_utc=self.played_at_utc,
            white=white,
            black=black,
            my_color=color,
            result=result,
            my_result=chess.my_result(result, color),
            speed=speed,
            time_control=t.get("TimeControl"),
            rated=self.rated,
            variant=variant,
            eco=t.get("ECO") or None,
            opening=None,  # el PGN de FICS solo trae el código ECO
            my_rating=elo[color] if color else None,
            opp_rating=elo[other[color]] if color else None,
            url=None,  # ficsgames.org no tiene una URL estable por partida en el PGN
            pgn=self.pgn + "\n",
            raw=raw,
            raw_path=self.raw_path(account),
        )


@dataclass(frozen=True)
class SyncOptions:
    data_dir: Path
    user: str | None = None  # si no, el guardado con `user` o FICS_USERNAME
    dry_run: bool = False
    full: bool = False  # pedir todos los años, desde 1999
    max_cooldowns: int = 1
    user_file: Path | None = None
    # Un año está cerrado (no se vuelve a pedir) cuando han pasado estos días
    # desde su fin (UTC): la hora del servidor va 5-8 h por detrás.
    settle_days: int = 2
    # El año en curso no se vuelve a pedir antes de estas horas.
    min_hours: float = 12.0
    first_year: int = FIRST_YEAR
    # Respaldo por GameBot (F-032): pausa entre partidas y máximo por ejecución.
    gamebot_delay: tuple[float, float] = (3.0, 8.0)
    gamebot_max_games: int = 100
    # Valores internos (no expuestos en la CLI): la web es de voluntarios y
    # limita (429 tras 11 descargas en ~5 min con pausas de 15-30 s).
    min_delay: float = 45.0  # pausa entre años
    max_delay: float = 90.0
    batch_pause_min: float = 0.0
    batch_pause_max: float = 0.0
    max_attempts: int = 1
    request_delay_min: float = 1.0
    request_delay_max: float = 3.0
    cooldown_min: float = 1200.0
    cooldown_max: float = 2400.0
    max_pace_factor: float = 8.0
    speedup_after: int = 20
    # No usadas (no hay cola), pero las pide la base común
    limit: int | None = None
    batch_size: int = 1
    since: date | None = None
    until: date | None = None

    def args_for_log(self) -> dict[str, Any]:
        return {"user": self.user, "dry_run": self.dry_run, "full": self.full, "max_cooldowns": self.max_cooldowns}


@dataclass
class SyncResult(RunResult):
    """Resultado de una ejecución de FICS. ``found`` = partidas nuevas guardadas."""

    account: str | None = None
    years: list[int] = field(default_factory=list)  # años pedidos
    files_written: int = 0  # ficheros de mes nuevos o que han cambiado
    received: int = 0  # partidas recibidas (incluidas las ya conocidas)
    platform_rated: int | None = None  # puntuables según finger (sin bughouse)
    db_rated: int | None = None  # puntuables de la cuenta en la BD
    via_gamebot: int = 0  # partidas nuevas traídas por GameBot (respaldo)
    completed: int = 0  # partidas de GameBot sustituidas por las de la web
    would_sync: list[FicsGame] = field(default_factory=list)  # solo dry-run
