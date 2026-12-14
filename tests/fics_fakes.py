"""FICS falso (sin red) y ayudas para sus tests."""

from __future__ import annotations

import socket
from collections import defaultdict, deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from collections.abc import Callable

from trail_harvest.collectors.fics.client import Finger, GameBotEntry, GameBotGame, UserNotFoundError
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
        self.gamebot: list[GameBotGame] = []  # de más reciente a más antigua
        self.gamebot_fail_after: int | None = None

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

    def gamebot_new(
        self,
        username: str,
        is_known: Callable[[str], bool],
        on_game: Callable[[GameBotGame], None],
        *,
        pause: Callable[[], None],
        max_games: int,
    ) -> int:
        self.calls.append(("gamebot", username))
        done = 0
        for game in self.gamebot:
            if is_known(game.entry.game_id) or done >= max_games:
                break
            if self.gamebot_fail_after is not None and done >= self.gamebot_fail_after:
                from trail_harvest.collectors.fics.client import GameBotError

                raise GameBotError("GameBot (examine): You are being ignored")
            if done:
                pause()
            on_game(game)
            done += 1
        return done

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


def gb_entry(num: int, white: str = "MiCuenta", black: str = "Rival", result: str = "1-0", plies: int = 4) -> GameBotEntry:
    e = GameBotEntry.parse(f":<gb> {num}:{white}:{black}:1500:1450:{result}:blitz:1:5:5:Res:C44:{plies}:1773187273")
    assert e is not None
    return e


def gb_game(num: int, started: str, **kw: Any) -> GameBotGame:
    """Partida de GameBot; ``started`` como lo escribe GameBot (``Tue Mar 10, 12:52 PDT 2026``)."""
    return GameBotGame(entry=gb_entry(num, **kw), started=started, ending="Black resigns", moves=["e4", "e5", "Nf3", "Nc6"])


GB_HISTORY_LINE = ":<gb> {num}:{white}:{black}:1500:1450:1-0:blitz:1:5:5:Res:C44:{plies}:1773187273\n\r"


class FakeGameBotServer(FakeTelnetServer):
    """``FakeTelnetServer`` con GameBot: ``history``/``next`` por páginas de
    ``page`` partidas, ``examine N``, ``forward``, ``moves`` y ``unexamine``.
    ``games``: (id, blancas, negras, jugadas), de más reciente a más antigua."""

    def __init__(self, games: list[tuple[int, str, str, list[str]]], *, page: int = 2, reply: str | None = None) -> None:
        super().__init__()
        self.games = games
        self.page = page
        self.offset = 0
        self.examining: tuple[int, str, str, list[str]] | None = None
        self.reply = reply  # respuesta fija de GameBot (aviso o error)
        self.wrong_players = False

    def _block(self, n: str, body: str) -> None:
        self.out += b"\x15" + n.encode() + b"\x1699\x16" + body.encode() + b"\x17\n\rfics% "

    def _page(self) -> None:
        lines = "".join(
            GB_HISTORY_LINE.format(num=g[0], white=g[1], black=g[2], plies=len(g[3]))
            for g in self.games[self.offset : self.offset + self.page]
        )
        more = self.offset + self.page < len(self.games)
        self.out += (
            "\n\r:GameBot(TD):\n\r:<gb> QueryResult\n\r" + lines + "fics% \n\r"
            + (":<gb> MoreGamesExist" if more else ":<gb> NoMoreGames") + "\n\rfics% "
        ).encode()  # fmt: skip

    def _handle(self, line: str) -> None:
        if not line or " " not in line or not line.split(" ", 1)[0].isdigit():
            return super()._handle(line)
        self.sent.append(line)
        n, cmd = line.split(" ", 1)
        if cmd.startswith("tell GameBot "):
            self._block(n, "(told GameBot)\n\r")
            what = cmd.removeprefix("tell GameBot ")
            if self.reply is not None:
                self.out += f"\n\r:GameBot(TD):\n\r:{self.reply}\n\rfics% ".encode()
            elif what.startswith("history "):
                self.offset = 0
                self._page()
            elif what == "next -bot":
                self.offset += self.page
                self._page()
            elif what.startswith("examine "):
                g = self.games[self.offset + int(what.split()[1]) - 1]
                self.examining = g
                white, black = ("Otro", "Mas") if self.wrong_players else (g[1], g[2])
                self.out += (
                    "\n\rGame 42 is now a copy, for analysis, of game 7.\n\r(tablero)\n\rfics% "
                    f"\n\r:GameBot(TD):\n\r:You should now be examining the game:\n\r"
                    f":{white}(1500) vs. {black}(1450) 5 5 rated blitz game.\n\r"
                    ":The game started on Tue Mar 10, 12:52 PDT 2026 and ended as:\n\r:    Black resigns\n\rfics% "
                ).encode()
        elif cmd == "forward 999":
            self._block(n, "Game 42: GuestABCD goes forward 999 moves.\n\r")
        elif cmd == "moves":
            assert self.examining is not None
            mv = self.examining[3]
            rows = "".join(
                f"  {i // 2 + 1}.  {mv[i]:<8}(0:00)     " + (f"{mv[i + 1]:<8}(0:00)" if i + 1 < len(mv) else "") + "\n\r"
                for i in range(0, len(mv), 2)
            )
            self._block(n, f"\n\rMovelist for game 42:\n\r\n\rMove  a   b\n\r----  ---  ---\n\r{rows}      {{Black resigns}} 1-0\n\r\n\r")
        elif cmd == "unexamine":
            self.examining = None
            self._block(n, "You are no longer examining game 42.\n\r")
        else:
            super()._handle(line)
