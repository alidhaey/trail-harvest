"""Opciones, resultado y conversión de una partida de Chess.com a ``chess_games``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ...common import chess
from ...common.db import ChessGameRecord
from ...common.runner import RunResult

SOURCE = "chesscom"
RAW_EXT = "json"

# Resultados de Chess.com (``white.result`` / ``black.result``) que son tablas.
DRAW_RESULTS = {"agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"}
# Ritmos de Chess.com → los de ``chess_games.speed`` (``daily`` es correspondencia).
SPEEDS = {"daily": "correspondence"}
# Reglas → variante (``chess`` es la estándar).
VARIANTS = {"chess": "standard"}

_TAG = re.compile(r'^\[(\w+) "([^"]*)"\]', re.MULTILINE)
_GAME_URL = re.compile(r"/game/(?:(live|daily)/)?(\d+)")


def pgn_tags(pgn: str | None) -> dict[str, str]:
    return dict(_TAG.findall(pgn)) if isinstance(pgn, str) else {}


def game_id_from_url(url: str | None) -> str | None:
    """``https://www.chess.com/game/live/123`` → ``"live/123"``.

    Las partidas en vivo y las diarias se numeran por separado: el tipo forma
    parte del id para que no choquen.
    """
    if not isinstance(url, str):
        return None
    m = _GAME_URL.search(url)
    if not m:
        return None
    return f"{m.group(1) or 'live'}/{m.group(2)}"


def _utc_from_tags(tags: dict[str, str]) -> str | None:
    """``UTCDate``/``UTCTime`` del PGN (``2026.03.05`` / ``20:15:00``)."""
    day, clock = tags.get("UTCDate"), tags.get("UTCTime")
    if not day or not clock:
        return None
    try:
        dt = datetime.strptime(f"{day} {clock}", "%Y.%m.%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _opening_from_url(url: Any) -> str | None:
    """``https://www.chess.com/openings/Kings-Pawn-Opening-2...Nc6`` → ``Kings Pawn Opening 2...Nc6``."""
    if not isinstance(url, str) or "/openings/" not in url:
        return None
    return url.rsplit("/openings/", 1)[1].replace("-", " ").strip() or None


@dataclass(frozen=True)
class ChesscomGame:
    """Una partida del archivo mensual, ya leída."""

    game_id: str
    month: str  # "YYYY/MM" del archivo (mes UTC de fin)
    data: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def parse(cls, data: Any, month: str) -> ChesscomGame:
        if not isinstance(data, dict):
            raise ValueError("partida que no es un objeto")
        game_id = game_id_from_url(data.get("url"))
        if game_id is None:
            raise ValueError("partida sin url reconocible")
        return cls(game_id=game_id, month=month, data=data)

    @property
    def played_at_utc(self) -> str | None:
        """Inicio: ``start_time`` (diarias) → ``UTCDate``/``UTCTime`` del PGN →
        ``end_time`` (si no hay otra cosa)."""
        d = self.data
        if isinstance(d.get("start_time"), int):
            return chess.epoch_to_iso(d["start_time"])
        from_pgn = _utc_from_tags(pgn_tags(d.get("pgn")))
        if from_pgn:
            return from_pgn
        return chess.epoch_to_iso(d["end_time"]) if isinstance(d.get("end_time"), int) else None

    def raw_path(self, account: str) -> str:
        yyyy, mm = self.month.split("/")
        return chess.raw_rel_path(SOURCE, account, f"{yyyy}-{mm}-01T00:00:00Z", RAW_EXT)

    def to_record(self, account: str) -> ChessGameRecord:
        d = self.data
        tags = pgn_tags(d.get("pgn"))
        white, black = _side(d, "white"), _side(d, "black")
        white_name, black_name = white.get("username"), black.get("username")
        color = chess.my_color(account, white_name, black_name)
        result = _result(tags, white, black)
        rules: Any = d.get("rules")
        time_class: Any = d.get("time_class")
        return ChessGameRecord(
            source=SOURCE,
            game_id=self.game_id,
            account=account,
            played_at_utc=self.played_at_utc,
            white=white_name,
            black=black_name,
            my_color=color,
            result=result,
            my_result=chess.my_result(result, color),
            speed=SPEEDS.get(time_class, time_class),
            time_control=d.get("time_control") or tags.get("TimeControl"),
            rated=d.get("rated") if isinstance(d.get("rated"), bool) else None,
            variant=VARIANTS.get(rules, rules),
            eco=tags.get("ECO"),
            opening=_opening_from_url(d.get("eco") or tags.get("ECOUrl")),
            my_rating=_rating(white if color == chess.WHITE else black if color == chess.BLACK else {}),
            opp_rating=_rating(black if color == chess.WHITE else white if color == chess.BLACK else {}),
            url=d.get("url"),
            pgn=d.get("pgn"),
            raw=d,
            raw_path=self.raw_path(account),
        )


def _side(d: dict[str, Any], color: str) -> dict[str, Any]:
    side = d.get(color)
    return side if isinstance(side, dict) else {}


def _rating(side: dict[str, Any]) -> int | None:
    rating = side.get("rating")
    return rating if isinstance(rating, int) else None


def _result(tags: dict[str, str], white: dict[str, Any], black: dict[str, Any]) -> str:
    """La etiqueta ``Result`` del PGN manda; si no, ``white/black.result``."""
    if tags.get("Result") in ("1-0", "0-1", "1/2-1/2", "*"):
        return tags["Result"]
    if white.get("result") == "win":
        return "1-0"
    if black.get("result") == "win":
        return "0-1"
    if white.get("result") in DRAW_RESULTS or black.get("result") in DRAW_RESULTS:
        return "1/2-1/2"
    return "*"


@dataclass(frozen=True)
class SyncOptions:
    data_dir: Path
    user: str | None = None  # si no, el guardado con `user` o CHESSCOM_USERNAME
    dry_run: bool = False
    full: bool = False  # ignorar el cursor y repasar todos los meses
    max_cooldowns: int = 1
    user_file: Path | None = None
    # Un mes se da por cerrado (no se vuelve a pedir) cuando han pasado estos
    # días desde su fin: Chess.com refresca los datos cada 12–24 h.
    settle_days: int = 2
    # Valores internos (no expuestos en la CLI)
    min_delay: float = 1.0  # pausa entre meses
    max_delay: float = 3.0
    batch_pause_min: float = 0.0
    batch_pause_max: float = 0.0
    max_attempts: int = 1
    request_delay_min: float = 0.5
    request_delay_max: float = 1.5
    cooldown_min: float = 600.0
    cooldown_max: float = 1200.0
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
    """Resultado de una ejecución de Chess.com. ``found`` = partidas nuevas guardadas."""

    account: str | None = None
    months: int = 0  # meses pedidos
    files_written: int = 0  # ficheros de mes nuevos o que han cambiado
    received: int = 0  # partidas recibidas (incluidas las ya conocidas)
    platform_rated: int | None = None  # suma de record (win+loss+draw) de /stats
    db_rated: int | None = None  # partidas puntuables de la cuenta en la BD
    would_sync: list[ChesscomGame] = field(default_factory=list)  # solo dry-run
