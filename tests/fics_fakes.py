"""FICS falso (sin red) y ayudas para sus tests."""

from __future__ import annotations

import socket
from collections import defaultdict, deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trail_harvest.collectors.fics.client import Finger, UserNotFoundError
from trail_harvest.collectors.fics.models import SyncOptions, SyncResult
from trail_harvest.collectors.fics.sync import run_sync

from .conftest import FakeClock, FakeSleep

ME = "micuenta"


def fics_game(
    num: int,
    when: str,
    *,
    white: str = "MiCuenta",
    black: str = "Rival",
    result: str = "1-0",
    event: str = "FICS rated blitz game",
    tc: str = "300+5",
    white_elo: str = "1500",
    black_elo: str = "1450",
    emts: tuple[str, ...] = ("00:00:00", "00:00:00", "00:00:07", "00:01:05"),
) -> str:
    """Una partida como en el PGN de ficsgames.org. ``when`` en **hora del
    servidor** (``AAAA.MM.DD HH:MM:SS``)."""
    day, clock = when.split(" ")
    moves = ["e4", "e5", "Nf3", "Nc6"]
    text = []
    for i, (mv, emt) in enumerate(zip(moves, emts, strict=False)):
        prefix = f"{i // 2 + 1}. " if i % 2 == 0 else ""
        text.append(f"{prefix}{mv} {{[%emt {emt}]}}")
    return (
        f'[Event "{event}"]\n[Site "FICS freechess.org"]\n[FICSGamesDBGameNo "{num}"]\n'
        f'[White "{white}"]\n[Black "{black}"]\n[WhiteElo "{white_elo}"]\n[BlackElo "{black_elo}"]\n'
        f'[WhiteRD "38.0"]\n[BlackRD "102.8"]\n[TimeControl "{tc}"]\n[Date "{day}"]\n[Time "{clock}"]\n'
        f'[WhiteClock "0:05:00.000"]\n[BlackClock "0:05:00.000"]\n[ECO "C44"]\n[PlyCount "{len(moves)}"]\n'
        f'[Result "{result}"]\n\n{" ".join(text)} {{Black resigns}} {result}\n'
    )


class FakeFics:
    """Imita ``FicsLiveSource``: PGN anual (más reciente primero, CRLF) y finger."""

    def __init__(self, games: dict[int, list[str]], *, rated: dict[str, int] | None = None) -> None:
        self.games = games  # año → partidas
        self.rated = rated
        self.calls: list[tuple[Any, ...]] = []
        self.errors: dict[str, deque[BaseException]] = defaultdict(deque)
        self.exists = True

    def _maybe_fail(self, key: str) -> None:
        if self.errors.get(key):
            raise self.errors[key].popleft()

    def finger(self, username: str) -> Finger:
        self.calls.append(("finger", username))
        self._maybe_fail("finger")
        if not self.exists:
            raise UserNotFoundError("no existe")
        if self.rated is not None:
            rated = self.rated
        else:
            n = sum(1 for g in (x for gs in self.games.values() for x in gs) if '"FICS rated' in g)
            rated = {"blitz": n}
        return Finger(name="MiCuenta", rated=rated)

    def year(self, username: str, year: int) -> str | None:
        self.calls.append(("year", year))
        self._maybe_fail(f"year:{year}")
        if not self.exists:
            raise UserNotFoundError("no existe")
        games = self.games.get(year)
        if not games:
            return None
        return "\r\n".join(g.replace("\n", "\r\n") for g in reversed(games))

    def years_asked(self) -> list[int]:
        return [c[1] for c in self.calls if c[0] == "year"]

    def fingers(self) -> int:
        return sum(1 for c in self.calls if c[0] == "finger")


def run_fics(data_dir: Path, source: FakeFics, now: str, **overrides: Any) -> SyncResult:
    options = SyncOptions(data_dir=data_dir, **{"user": "MiCuenta", "max_cooldowns": 0, "first_year": 2010, **overrides})
    when = datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return run_sync(options, lambda: source, sleep=FakeSleep(), clock=FakeClock(), now=lambda: when)


# --------------------------------------------------------------------------- #
# Servidor telnet falso
# --------------------------------------------------------------------------- #

FINGER_ME = (
    "Finger of MiCuenta:\n\r\n\rLast disconnected: Sat Dec 12, 21:13 EST 2026\n\r\n\r"
    "          rating     RD      win    loss    draw   total   best\n\r"
    "Blitz      1320    156.9     680     407      65    1152   1635 (23-Mar-2015)\n\r"
    "Lightning  1165    350.0       0       3       0       3\n\r"
    "Bughouse   1500    350.0       4       1       0       5\n\r\n\r"
)


class FakeTelnetServer:
    """Imita la conexión con ``freechess.org:5000``: responde a cada línea
    recibida y entrega lo pendiente en trozos pequeños (para probar el búfer),
    con mensajes sueltos intercalados."""

    def __init__(self, fingers: dict[str, str] | None = None, *, chunk: int = 7) -> None:
        self.fingers = fingers if fingers is not None else {"micuenta": FINGER_ME}
        self.chunk = chunk
        self.out = b"Welcome!\n\rlogin: "
        self.sent: list[str] = []
        self.closed = False
        self.silent = False

    # API de socket
    def settimeout(self, value: float | None) -> None:
        pass

    def recv(self, bufsize: int) -> bytes:
        if not self.out:
            raise TimeoutError("sin datos") if self.silent else socket.timeout("sin datos")
        data, self.out = self.out[: self.chunk], self.out[self.chunk :]
        return data

    def sendall(self, data: bytes) -> None:
        for line in data.decode().splitlines() or [""]:
            self._handle(line)

    def close(self) -> None:
        self.closed = True

    def _handle(self, line: str) -> None:
        self.sent.append(line)
        if self.silent:
            return
        if line == "guest":
            self.out += b'Press return to enter the server as "GuestABCD":\n\r'
        elif line == "":
            self.out += b"**** Starting FICS session as GuestABCD(U) ****\n\rfics% \n\rROBOadmin tells you: hola\n\rfics% "
        elif line == "iset block 1":
            self.out += b"block set.\n\r\x17\n\rfics% "
        elif line == "quit":
            self.out += b"Logging you out.\n\r"
        else:
            n, cmd = line.split(" ", 1)
            if cmd.startswith("finger "):
                name = cmd.split(" ", 1)[1]
                body = self.fingers.get(name.casefold(), f"There is no player matching the name {name}.\n\r")
                # Un mensaje suelto antes de la respuesta, fuera del bloque
                self.out += b"\n\rGuestXYZ(U) shouts: hola\n\rfics% "
                self.out += b"\x15" + n.encode() + b"\x1637\x16" + body.encode() + b"\x17\n\rfics% "
