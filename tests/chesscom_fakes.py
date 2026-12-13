"""Chess.com falso (sin red) y ayudas para sus tests."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trail_harvest.collectors.chesscom.client import UserNotFoundError
from trail_harvest.collectors.chesscom.models import SyncOptions, SyncResult
from trail_harvest.collectors.chesscom.sync import run_sync

from .conftest import FakeClock, FakeSleep

ME = "micuenta"  # Chess.com da los usuarios en minúsculas en la API


def epoch(iso: str) -> int:
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


def cc_game(
    num: int,
    end: str,
    *,
    white: str = "MiCuenta",
    black: str = "Rival",
    white_result: str = "win",
    black_result: str = "resigned",
    time_class: str = "blitz",
    time_control: str = "180+2",
    rated: bool = True,
    start: str | None = None,
    daily: bool = False,
    rules: str = "chess",
) -> dict[str, Any]:
    kind = "daily" if daily else "live"
    if white_result == "win":
        result = "1-0"
    elif black_result == "win":
        result = "0-1"
    else:
        result = "1/2-1/2"
    end_dt = datetime.strptime(end, "%Y-%m-%dT%H:%M:%SZ")
    begin = datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ") if start else end_dt.replace(minute=max(0, end_dt.minute - 8))
    pgn = (
        f'[Event "Live Chess"]\n[Site "Chess.com"]\n[White "{white}"]\n[Black "{black}"]\n'
        f'[Result "{result}"]\n[ECO "C20"]\n'
        f'[ECOUrl "https://www.chess.com/openings/Kings-Pawn-Opening"]\n'
        f'[UTCDate "{begin:%Y.%m.%d}"]\n[UTCTime "{begin:%H:%M:%S}"]\n'
        f'[TimeControl "{time_control}"]\n\n1. e4 e5 {result}\n'
    )
    g: dict[str, Any] = {
        "url": f"https://www.chess.com/game/{kind}/{num}",
        "pgn": pgn,
        "time_control": time_control,
        "end_time": epoch(end),
        "rated": rated,
        "time_class": time_class,
        "rules": rules,
        "eco": "https://www.chess.com/openings/Kings-Pawn-Opening",
        "white": {"username": white, "rating": 1500, "result": white_result, "@id": f"https://api.chess.com/pub/player/{white.lower()}"},
        "black": {"username": black, "rating": 1450, "result": black_result, "@id": f"https://api.chess.com/pub/player/{black.lower()}"},
    }
    if daily:
        g["start_time"] = epoch(start or end)
    return g


def month_of(g: dict[str, Any]) -> str:
    return datetime.fromtimestamp(g["end_time"], UTC).strftime("%Y/%m")


class FakeChesscom:
    """Imita ``ChesscomApiSource``: archiva cada partida por su mes de fin."""

    def __init__(self, games: list[dict[str, Any]], *, stats_total: int | None = None) -> None:
        self.games = games
        self.stats_total = stats_total
        self.calls: list[tuple[Any, ...]] = []
        self.errors: dict[str, deque[BaseException]] = defaultdict(deque)
        self.broken_months: set[str] = set()
        self.exists = True

    def _maybe_fail(self, key: str) -> None:
        if self.errors.get(key):
            raise self.errors[key].popleft()

    def player(self, username: str) -> dict[str, Any]:
        self.calls.append(("player", username))
        if not self.exists:
            raise UserNotFoundError("HTTP 404")
        return {"username": username.lower(), "player_id": 1}

    def stats(self, username: str) -> dict[str, Any]:
        self.calls.append(("stats", username))
        self._maybe_fail("stats")
        rated = [g for g in self.games if g["rated"]]
        total = self.stats_total if self.stats_total is not None else len(rated)
        return {"chess_blitz": {"record": {"win": total, "loss": 0, "draw": 0}}, "tactics": {"highest": {}}}

    def archives(self, username: str) -> list[str]:
        self.calls.append(("archives", username))
        self._maybe_fail("archives")
        return sorted({month_of(g) for g in self.games})

    def month(self, username: str, month: str) -> bytes:
        self.calls.append(("month", month))
        self._maybe_fail(f"month:{month}")
        if month in self.broken_months:
            return b"<html>error</html>"
        games = [g for g in self.games if month_of(g) == month]
        return json.dumps({"games": games}, separators=(",", ":")).encode()

    def months_asked(self) -> list[str]:
        return [c[1] for c in self.calls if c[0] == "month"]


def run_chesscom(data_dir: Path, source: FakeChesscom, now: str, **overrides: Any) -> SyncResult:
    options = SyncOptions(data_dir=data_dir, **{"user": "MiCuenta", "max_cooldowns": 0, **overrides})
    when = datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return run_sync(options, lambda: source, sleep=FakeSleep(), clock=FakeClock(), now=lambda: when)
