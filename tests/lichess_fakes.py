"""Lichess falso (sin red) y ayudas para sus tests."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trail_harvest.collectors.lichess.client import AuthRequiredError
from trail_harvest.collectors.lichess.models import SyncOptions, SyncResult
from trail_harvest.collectors.lichess.sync import run_sync

from .conftest import FakeClock, FakeSleep

ME = "MiCuenta"


def ms(iso: str) -> int:
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp() * 1000)


def game(
    game_id: str,
    created: str,
    *,
    white: str = ME,
    black: str = "rival",
    winner: str | None = "white",
    status: str = "resign",
    speed: str = "blitz",
    clock: tuple[int, int] | None = (300, 3),
    days: int | None = None,
    pgn: bool = True,
) -> dict[str, Any]:
    g: dict[str, Any] = {
        "id": game_id,
        "rated": True,
        "variant": "standard",
        "speed": speed,
        "perf": speed,
        "createdAt": ms(created),
        "lastMoveAt": ms(created) + 600_000,
        "status": status,
        "players": {
            "white": {"user": {"name": white, "id": white.lower()}, "rating": 1650},
            "black": {"user": {"name": black, "id": black.lower()}, "rating": 1620},
        },
        "opening": {"eco": "C20", "name": "King's Pawn Game", "ply": 2},
    }
    if winner:
        g["winner"] = winner
    if clock:
        g["clock"] = {"initial": clock[0], "increment": clock[1], "totalTime": clock[0] + 40 * clock[1]}
    if days:
        g["daysPerTurn"] = days
    if pgn and status not in ("started", "created"):
        result = {"white": "1-0", "black": "0-1", None: "1/2-1/2"}[winner]
        if status == "aborted":
            result = "*"
        g["pgn"] = f'[Event "Rated {speed} game"]\n[Result "{result}"]\n\n1. e4 e5 {result}\n'
    return g


class FakeLichess:
    """Imita ``LichessApiSource``. ``games``: cualquier orden; se sirven por ``createdAt``."""

    def __init__(self, games: list[dict[str, Any]], *, token: bool = True, total: int | None = None) -> None:
        self.games = games
        self.authenticated = token
        self.total = total
        self.calls: list[tuple[Any, ...]] = []
        self.errors: dict[str, deque[BaseException]] = defaultdict(deque)
        self.extra_lines: list[bytes] = []

    def _maybe_fail(self, key: str) -> None:
        if self.errors.get(key):
            raise self.errors[key].popleft()

    def _profile(self, username: str) -> dict[str, Any]:
        total = self.total if self.total is not None else len(self.games)
        playing = sum(1 for g in self.games if g["status"] in ("started", "created"))
        return {"id": username.lower(), "username": username, "count": {"all": total, "playing": playing}}

    def account(self) -> dict[str, Any]:
        self.calls.append(("account",))
        self._maybe_fail("account")
        if not self.authenticated:
            raise AuthRequiredError("sin token")
        return self._profile(ME)

    def user(self, username: str) -> dict[str, Any]:
        self.calls.append(("user", username))
        self._maybe_fail("user")
        return self._profile(ME if username.lower() == ME.lower() else username)

    def export_games(self, username: str, since_ms: int | None, max_games: int) -> list[bytes]:
        self.calls.append(("export", username, since_ms, max_games))
        self._maybe_fail("export")
        items = sorted(self.games, key=lambda g: g["createdAt"])
        items = [g for g in items if since_ms is None or g["createdAt"] >= since_ms][:max_games]
        lines = [json.dumps(g, separators=(",", ":")).encode() for g in items]
        if self.extra_lines:
            lines, self.extra_lines = lines + self.extra_lines, []
        return lines

    def exports(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] == "export"]

    def finish(self, game_id: str, winner: str | None = "black") -> None:
        """Una partida en curso termina."""
        for i, g in enumerate(self.games):
            if g["id"] == game_id:
                self.games[i] = game(
                    game_id,
                    datetime.fromtimestamp(g["createdAt"] / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    white=g["players"]["white"]["user"]["name"],
                    black=g["players"]["black"]["user"]["name"],
                    winner=winner,
                    status="resign" if winner else "draw",
                    speed=g["speed"],
                    clock=None if g.get("daysPerTurn") else (g["clock"]["initial"], g["clock"]["increment"]),
                    days=g.get("daysPerTurn"),
                )


def run_lichess(data_dir: Path, source: FakeLichess, **overrides: Any) -> SyncResult:
    options = SyncOptions(data_dir=data_dir, **{"max_cooldowns": 0, **overrides})
    return run_sync(options, lambda: source, sleep=FakeSleep(), clock=FakeClock())
