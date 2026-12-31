"""Opciones, resultado y conversión de una partida de Lichess a ``chess_games``."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from ...common import chess
from ...common.db import ChessGameRecord
from ...common.runner import RunResult

SOURCE = "lichess"
RAW_EXT = "ndjson"
GAME_URL = "https://lichess.org/{id}"

# Estados de una partida que aún no ha terminado.
ONGOING_STATUSES = {"created", "started"}
# Terminadas sin resultado: no se jugó (o el servidor no lo sabe).
NO_RESULT_STATUSES = {"aborted", "noStart", "unknownFinish"}

_PGN_RESULT = re.compile(r'^\[Result "([^"]*)"\]', re.MULTILINE)


@dataclass(frozen=True)
class LichessGame:
    """Una línea del NDJSON de exportación, ya leída."""

    game_id: str
    created_at_ms: int
    ongoing: bool
    raw_line: bytes = field(repr=False)
    data: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def parse(cls, line: bytes) -> LichessGame:
        data = json.loads(line)
        if not isinstance(data, dict) or not data.get("id") or not isinstance(data.get("createdAt"), int):
            raise ValueError("partida sin id o sin createdAt")
        return cls(
            game_id=str(data["id"]),
            created_at_ms=data["createdAt"],
            ongoing=data.get("status") in ONGOING_STATUSES,
            raw_line=line.strip(),
            data=data,
        )

    @property
    def played_at_utc(self) -> str | None:
        return chess.epoch_to_iso(self.created_at_ms / 1000)

    def to_record(self, account: str) -> ChessGameRecord:
        d = self.data
        white, black = _player_name(d, "white"), _player_name(d, "black")
        color = chess.my_color(account, white, black)
        result = _result(d)
        opening: Any = d.get("opening") if isinstance(d.get("opening"), dict) else {}
        variant = d.get("variant")
        if isinstance(variant, dict):  # formato antiguo: {"key": ..., "name": ...}
            variant = variant.get("key")
        played = self.played_at_utc
        return ChessGameRecord(
            source=SOURCE,
            game_id=self.game_id,
            account=account,
            played_at_utc=played,
            white=white,
            black=black,
            my_color=color,
            result=result,
            my_result=chess.my_result(result, color),
            speed=d.get("speed"),
            time_control=_time_control(d),
            rated=d.get("rated") if isinstance(d.get("rated"), bool) else None,
            variant=variant,
            eco=opening.get("eco"),
            opening=opening.get("name"),
            my_rating=_rating(d, color),
            opp_rating=_rating(d, _other(color)),
            url=GAME_URL.format(id=self.game_id),
            pgn=d.get("pgn"),
            raw=d,
            raw_path=chess.raw_rel_path(SOURCE, account, played, RAW_EXT),
        )


def _player(d: dict[str, Any], color: str) -> dict[str, Any]:
    players = d.get("players")
    player = players.get(color) if isinstance(players, dict) else None
    return player if isinstance(player, dict) else {}


def _player_name(d: dict[str, Any], color: str) -> str | None:
    player = _player(d, color)
    user = player.get("user")
    if isinstance(user, dict) and user.get("name"):
        return str(user["name"])
    if player.get("aiLevel") is not None:  # contra el ordenador de Lichess
        return f"Stockfish nivel {player['aiLevel']}"
    return None  # anónimo


def _rating(d: dict[str, Any], color: str | None) -> int | None:
    if color is None:
        return None
    rating = _player(d, color).get("rating")
    return rating if isinstance(rating, int) else None


def _other(color: str | None) -> str | None:
    return {chess.WHITE: chess.BLACK, chess.BLACK: chess.WHITE}.get(color or "")


def _result(d: dict[str, Any]) -> str:
    """Resultado PGN. La etiqueta ``Result`` del PGN manda; si no hay PGN,
    se deduce de ``status`` y ``winner``."""
    pgn = d.get("pgn")
    if isinstance(pgn, str):
        m = _PGN_RESULT.search(pgn)
        if m and m.group(1) in ("1-0", "0-1", "1/2-1/2", "*"):
            return m.group(1)
    status = d.get("status")
    if status in ONGOING_STATUSES or status in NO_RESULT_STATUSES:
        return "*"
    winner = d.get("winner")
    if winner in (chess.WHITE, chess.BLACK):
        return chess.pgn_result(winner)
    return chess.pgn_result(None)  # terminada sin ganador: tablas


def _time_control(d: dict[str, Any]) -> str | None:
    """``300+3`` (s + incremento) o ``1/259200`` (correspondencia: s por jugada,
    como la etiqueta ``TimeControl`` de PGN). ``None`` sin límite."""
    clock = d.get("clock")
    if isinstance(clock, dict) and "initial" in clock and "increment" in clock:
        return f"{clock['initial']}+{clock['increment']}"
    days = d.get("daysPerTurn")
    if isinstance(days, int):
        return f"1/{days * 86400}"
    return None


@dataclass(frozen=True)
class SyncOptions:
    data_dir: Path
    user: str | None = None  # si no, el dueño del token
    dry_run: bool = False
    limit: int | None = None  # máximo de partidas nuevas a guardar
    full: bool = False  # ignorar el cursor y repasar todo el histórico
    batch_size: int = 300  # partidas por petición
    max_cooldowns: int = 1
    token_file: Path | None = None
    # Valores internos (no expuestos en la CLI)
    min_delay: float = 1.0  # pausa entre tandas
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
    since: date | None = None
    until: date | None = None

    def args_for_log(self) -> dict[str, Any]:
        return {
            "user": self.user,
            "dry_run": self.dry_run,
            "limit": self.limit,
            "full": self.full,
            "batch_size": self.batch_size,
            "max_cooldowns": self.max_cooldowns,
        }


@dataclass
class SyncResult(RunResult):
    """Resultado de una ejecución de Lichess. ``found`` = partidas nuevas guardadas."""

    account: str | None = None
    received: int = 0  # partidas recibidas (incluidas las ya conocidas)
    ongoing: int = 0  # en curso: se guardarán cuando terminen
    platform_total: int | None = None  # count.all del perfil
    db_total: int | None = None  # partidas de la cuenta en la BD al terminar
    would_sync: list[LichessGame] = field(default_factory=list)  # solo dry-run
