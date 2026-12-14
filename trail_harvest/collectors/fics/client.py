"""Clientes de FICS: la web ficsgames.org (partidas) y el servidor de juego por
telnet (``finger``), y usuario guardado.

**ficsgames.org** (FICS Games Database; la mantienen seberg y Ludens):

- ``GET /download/games?gametype=11&player=…&year=AAAA&month=0&movetimes=1``
  → zip con un único PGN: las partidas del jugador en ese año, con el tiempo
  empleado en cada jugada (``{[%emt H:MM:SS]}``). Solo años completos.
- *Visitor gate*: sin la cookie ``fv`` (la da cualquier página, sin
  JavaScript) responde 302 a la portada. Se pide la portada una vez por
  sesión y, si la cookie caduca a mitad, otra vez.
- 404 con «No games of X found in AAAA» = año sin partidas; con «Player X is
  not in the database» = el usuario no existe.
- No publica límites, pero los tiene: el 2026-12-14 respondió 429 tras 11
  descargas en unos 5 minutos (pausas de 15–30 s). 429 → esperar
  ``Retry-After`` o 5 minutos.
- robots.txt cierra ``/download/games`` a los agentes:
  su uso para las partidas propias, con pausas y User-Agent propio, se
  consultó con Ludens (F-030). Una petición a la vez.

**Servidor de juego** (``freechess.org:5000``, telnet, como invitado), en
*block mode* (``iset block 1``): cada respuesta llega como
``\\x15<id>\\x16<código>\\x16<texto>\\x17``, separada de los mensajes sueltos.
Se usa para ``finger <cuenta>`` (puntuables por ritmo) y, solo si la web no
responde, para **GameBot** (F-032): sus respuestas llegan fuera del bloque,
tras ``(told GameBot)``.

**Usuario.** No es secreto, pero es un dato personal: no va en el repo. Se
guarda con ``fics user`` en ``~/.config/trail-harvest/fics-user`` (0600), o
se toma de ``FICS_USERNAME``; ``--user`` manda sobre ambos.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import socket
import stat
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import requests

from ...common.fsutil import atomic_write_bytes
from ...common.pacing import TransientError

log = logging.getLogger(__name__)

BASE_URL = "https://www.ficsgames.org"
TIMEOUT_S = 120.0
USER_AGENT = "trail-harvest/0.1 (+personal data sync)"
VISITOR_COOKIE = "fv"
USER_ENV_VAR = "FICS_USERNAME"
DEFAULT_USER_FILE = Path("~/.config/trail-harvest/fics-user")
RATE_LIMIT_WAIT_S = 300.0
# Un año de un jugador son decenas o cientos de KB: un PGN enorme es un error.
MAX_PGN_BYTES = 64 * 1024 * 1024

TELNET_HOST = "freechess.org"
TELNET_PORT = 5000
TELNET_TIMEOUT_S = 30.0

# Los nombres de FICS son solo letras, de 3 a 17.
_USERNAME = re.compile(r"^[A-Za-z]{3,17}$")


# --------------------------------------------------------------------------- #
# Excepciones
# --------------------------------------------------------------------------- #


class SourceError(Exception):
    """Error permanente hablando con FICS (no se reintenta en esta ejecución)."""


class UserNotFoundError(SourceError):
    """El usuario no existe en FICS o en la base de datos de partidas."""


class RateLimitedError(TransientError):
    category = "rate_limited"


class ServerError(TransientError):
    """La web o el servidor no responden (5xx, red, tiempo agotado)."""

    category = "server_error"


# --------------------------------------------------------------------------- #
# Usuario guardado
# --------------------------------------------------------------------------- #


def check_username(username: str) -> str:
    username = username.strip()
    if not _USERNAME.match(username):
        raise SourceError(f"Nombre de usuario de FICS no válido: {username!r} (solo letras, de 3 a 17)")
    return username


def find_user(user_file: Path | None = None) -> str | None:
    """Usuario desde ``FICS_USERNAME`` o el fichero; ``None`` si no hay.

    Un ``user_file`` explícito tiene prioridad sobre la variable de entorno.
    """
    if user_file is None:
        env_value = os.environ.get(USER_ENV_VAR)
        if env_value is not None:
            return check_username(env_value)
    path = (user_file or DEFAULT_USER_FILE).expanduser()
    if not path.is_file():
        if user_file is not None:
            raise SourceError(f"No existe el fichero de usuario {path}")
        return None
    with contextlib.suppress(OSError):
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            log.warning("El fichero %s tiene permisos %o; deberían ser 600", path, mode)
    return check_username(path.read_text(encoding="utf-8"))


def save_user(username: str, user_file: Path | None = None) -> Path:
    """Guarda el usuario con permisos 0600 (directorio 0700)."""
    path = (user_file or DEFAULT_USER_FILE).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write_bytes(path, (check_username(username) + "\n").encode(), mode=0o600)
    return path


# --------------------------------------------------------------------------- #
# finger
# --------------------------------------------------------------------------- #

# Variantes que ficsgames.org no guarda (están en otra base de datos).
NOT_IN_GAMES_DB = {"bughouse"}

_FINGER_NAME = re.compile(r"^Finger of (\w+)", re.MULTILINE)
# "Blitz      1320    156.7     680     407      65    1152   1635 (23-Mar-2015)"
_FINGER_ROW = re.compile(
    r"^([A-Za-z][A-Za-z/]*)\s+(?:\d+|-+)\s+[\d.]+\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\b", re.MULTILINE
)


@dataclass(frozen=True)
class Finger:
    """Lo que interesa de ``finger <cuenta>``: nombre exacto y puntuables por ritmo."""

    name: str
    rated: dict[str, int] = field(default_factory=dict)  # "blitz" → total (win+loss+draw)

    @property
    def rated_in_games_db(self) -> int:
        """Puntuables que debería tener ficsgames.org (sin bughouse)."""
        return sum(n for kind, n in self.rated.items() if kind not in NOT_IN_GAMES_DB)


def parse_finger(text: str, requested: str) -> Finger:
    """Respuesta de ``finger`` → :class:`Finger`. ``UserNotFoundError`` si no
    existe o si el nombre solo coincide en parte (FICS completa los prefijos)."""
    if "There is no player matching the name" in text or "Ambiguous name" in text:
        raise UserNotFoundError(f"FICS no tiene el usuario {requested!r}")
    m = _FINGER_NAME.search(text)
    if not m:
        raise SourceError("finger: respuesta inesperada")
    name = m.group(1)
    if name.casefold() != requested.casefold():
        raise UserNotFoundError(f"FICS no tiene el usuario {requested!r} (el más parecido es {name})")
    rated: dict[str, int] = {}
    for kind, win, loss, draw, total in _FINGER_ROW.findall(text):
        rated[kind.casefold()] = int(total)
        if int(win) + int(loss) + int(draw) != int(total):
            log.debug("finger: %s no suma (%s+%s+%s != %s)", kind, win, loss, draw, total)
    return Finger(name=name, rated=rated)


# --------------------------------------------------------------------------- #
# Protocolo
# --------------------------------------------------------------------------- #


class FicsSource(Protocol):
    def finger(self, username: str) -> Finger:
        """``finger`` en el servidor de juego."""
        ...

    def year(self, username: str, year: int) -> str | None:
        """PGN de las partidas de ``username`` en ``year`` (con tiempos por
        jugada), tal cual; ``None`` si ese año no tiene partidas."""
        ...

    def gamebot_new(
        self,
        username: str,
        is_known: Callable[[str], bool],
        on_game: Callable[[GameBotGame], None],
        *,
        pause: Callable[[], None],
        max_games: int,
    ) -> int:
        """Respaldo (F-032): las partidas nuevas por GameBot, sin tiempos."""
        ...


# --------------------------------------------------------------------------- #
# Web: ficsgames.org
# --------------------------------------------------------------------------- #

_NO_GAMES = re.compile(r"No games of \S+ found in \d{4}")
_NO_PLAYER = re.compile(r"Player \S+ is not in the database")


class FicsWebClient:
    """Descarga por año en ficsgames.org, sobre ``requests``."""

    def __init__(self, *, session: requests.Session, base_url: str = BASE_URL) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")

    def _request(self, path: str, what: str, params: dict[str, str] | None = None) -> requests.Response:
        try:
            resp = self._session.get(
                self._base_url + path, params=params, timeout=TIMEOUT_S, allow_redirects=False
            )
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as e:
            raise ServerError(f"{what}: error de red ({type(e).__name__})") from e
        if resp.status_code == 429:
            raise RateLimitedError(f"{what}: HTTP 429", retry_after=_retry_after(resp))
        if 500 <= resp.status_code < 600:
            raise ServerError(f"{what}: HTTP {resp.status_code}")
        return resp

    def _visitor_cookie(self) -> None:
        """La portada da la cookie de visitante (``fv``), sin la que la
        descarga redirige a la portada."""
        resp = self._request("/", "portada")
        if resp.status_code != 200 or VISITOR_COOKIE not in self._session.cookies:
            raise SourceError(f"portada: HTTP {resp.status_code} sin cookie de visitante")

    def year(self, username: str, year: int) -> str | None:
        what = f"partidas de {year}"
        params = {
            "gametype": "11",
            "player": check_username(username),
            "year": str(int(year)),
            "month": "0",
            "movetimes": "1",
        }
        for attempt in range(2):
            if VISITOR_COOKIE not in self._session.cookies:
                self._visitor_cookie()
            resp = self._request("/download/games", what, params)
            if resp.status_code not in (301, 302, 303, 307):
                break
            # Sin cookie válida: se pide otra (una sola vez).
            self._session.cookies.clear()
        else:
            raise SourceError(f"{what}: la web redirige a la portada aunque hay cookie de visitante")

        if resp.status_code == 404:
            text = resp.text
            if _NO_GAMES.search(text):
                return None
            if _NO_PLAYER.search(text):
                raise UserNotFoundError(f"ficsgames.org no tiene el usuario {username!r}")
            raise SourceError(f"{what}: HTTP 404")
        if resp.status_code != 200:
            raise SourceError(f"{what}: HTTP {resp.status_code}")
        return _pgn_from_zip(resp.content, what)


def _pgn_from_zip(body: bytes, what: str) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            members = [i for i in zf.infolist() if i.filename.lower().endswith(".pgn")]
            if len(members) != 1:
                raise SourceError(f"{what}: el zip trae {len(members)} ficheros PGN (se esperaba 1)")
            if members[0].file_size > MAX_PGN_BYTES:
                raise SourceError(f"{what}: PGN demasiado grande ({members[0].file_size} bytes)")
            raw = zf.read(members[0])
    except zipfile.BadZipFile as e:
        raise SourceError(f"{what}: la respuesta no es un zip") from e
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _retry_after(resp: requests.Response) -> float:
    """``Retry-After`` en segundos si la web lo manda; si no, 5 minutos."""
    value = (getattr(resp, "headers", None) or {}).get("Retry-After", "")
    return float(value) if value.strip().isdigit() else RATE_LIMIT_WAIT_S


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session


# --------------------------------------------------------------------------- #
# Telnet: servidor de juego
# --------------------------------------------------------------------------- #

BLOCK_START, BLOCK_SEP, BLOCK_END = b"\x15", b"\x16", b"\x17"
PROMPT = b"fics% "


class Connection(Protocol):
    """Lo que se usa de un ``socket``."""

    def sendall(self, data: bytes, /) -> None: ...
    def recv(self, bufsize: int, /) -> bytes: ...
    def settimeout(self, value: float | None, /) -> None: ...
    def close(self) -> None: ...


Connect = Callable[[], Connection]


def connect_telnet(timeout: float = TELNET_TIMEOUT_S) -> Connection:
    return socket.create_connection((TELNET_HOST, TELNET_PORT), timeout=timeout)


class FicsTelnet:
    """Sesión de invitado en el servidor de juego, en *block mode*.

    Uso: ``with FicsTelnet() as t: t.command("finger alguien")``.
    """

    def __init__(
        self,
        connect: Connect = connect_telnet,
        *,
        timeout: float = TELNET_TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._connect = connect
        self._timeout = timeout
        self._clock = clock
        self._sock: Connection | None = None
        self._buf = b""
        self.before = b""
        self._next_id = 0

    def __enter__(self) -> FicsTelnet:
        self.login()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _send(self, line: str) -> None:
        assert self._sock is not None
        try:
            self._sock.sendall(line.encode("ascii") + b"\n")
        except OSError as e:
            raise ServerError(f"FICS: error de red al enviar ({type(e).__name__})") from e

    def _read_until(self, pattern: re.Pattern[bytes], what: str) -> re.Match[bytes]:
        """Lee hasta que ``pattern`` aparece en lo recibido. Lo anterior a la
        coincidencia queda en ``self.before`` (mensajes sueltos o, con GameBot,
        las líneas de la respuesta)."""
        assert self._sock is not None
        deadline = self._clock() + self._timeout
        while True:
            m = pattern.search(self._buf)
            if m:
                self.before = self._buf[: m.start()]
                self._buf = self._buf[m.end() :]
                return m
            left = deadline - self._clock()
            if left <= 0:
                raise ServerError(f"FICS: sin respuesta a tiempo ({what})")
            try:
                self._sock.settimeout(left)
                data = self._sock.recv(4096)
            except TimeoutError as e:
                raise ServerError(f"FICS: sin respuesta a tiempo ({what})") from e
            except OSError as e:
                raise ServerError(f"FICS: error de red ({type(e).__name__})") from e
            if not data:
                raise ServerError(f"FICS: el servidor cerró la conexión ({what})")
            self._buf += data

    def login(self) -> None:
        try:
            self._sock = self._connect()
        except OSError as e:
            raise ServerError(f"FICS: no se puede conectar ({type(e).__name__})") from e
        self._read_until(re.compile(rb"login: ?"), "login")
        self._send("guest")
        self._read_until(re.compile(rb'enter the server as "\w+":'), "invitado")
        self._send("")
        self._read_until(re.compile(re.escape(PROMPT)), "entrada")
        self._send("iset block 1")
        self._read_until(re.compile(rb"block set\.?.*?" + re.escape(PROMPT), re.DOTALL), "block mode")

    def command(self, cmd: str) -> str:
        """Envía ``cmd`` y devuelve su respuesta (sin los delimitadores y con
        ``\\n`` como fin de línea)."""
        self._next_id = self._next_id % 9 + 1
        n = str(self._next_id).encode()
        self._send(f"{self._next_id} {cmd}")
        m = self._read_until(
            re.compile(re.escape(BLOCK_START + n + BLOCK_SEP) + rb"\d+" + re.escape(BLOCK_SEP) + rb"(.*?)" + re.escape(BLOCK_END), re.DOTALL),
            cmd.split(" ", 1)[0],
        )
        return m.group(1).decode("latin-1").replace("\n\r", "\n").replace("\r", "")

    def close(self) -> None:
        if self._sock is None:
            return
        with contextlib.suppress(OSError):
            self._sock.sendall(b"quit\n")
        with contextlib.suppress(OSError):
            self._sock.close()
        self._sock = None


def finger(username: str, connect: Connect | None = None) -> Finger:
    """``finger`` como invitado: conecta, pregunta y se despide."""
    name = check_username(username)
    with FicsTelnet(connect or connect_telnet) as t:
        return parse_finger(t.command(f"finger {name}"), name)


# --------------------------------------------------------------------------- #
# GameBot (respaldo, F-032)
# --------------------------------------------------------------------------- #

# ":<gb> 740237783:jkalle:alguien:1348:1351:1-0:blitz:1:5:5:Res:B30:67:1773187273"
_GB_LINE = re.compile(
    r":<gb> (\d+):(\w+):(\w+):(\d+):(\d+):([^:]*):([\w/]+):([01]):(\d+):(\d+):(\w*):([^:]*):(\d+):(\d+)"
)
_GB_END = re.compile(rb":<gb> (MoreGamesExist|NoMoreGames)\r?\n")
# Respuesta de GameBot que no es la esperada (aviso, error, bloqueo). Los
# patrones acaban en fin de línea: el búfer puede tener una línea a medias.
_GB_OTHER = rb":GameBot\(TD\):\n\r:(?!<gb> |You should now be examining)(?P<other>[^\n\r]*)\r?\n"
_GB_EXAMINED = re.compile(
    rb":You should now be examining the game:\n\r:(\w+)\(\d*\) vs\. (\w+)\(\d*\)[^\n\r]*\n\r"
    rb":The game started on ([^\n\r]+?) and ended as:\n\r:[ \t]*([^\n\r]*)\r?\n"
    + b"|" + _GB_OTHER
)
_GB_HISTORY_END = re.compile(_GB_END.pattern + b"|" + _GB_OTHER)
# "  1.  e4      (0:00)     c5      (0:00)  "
_MOVE_ROW = re.compile(r"^\s*(\d+)\.\s+(\S+)\s+\([\d:.]+\)(?:\s+(\S+)\s+\([\d:.]+\))?", re.MULTILINE)


class GameBotError(SourceError):
    """GameBot no ha respondido lo esperado (aviso, bloqueo, partida distinta)."""


@dataclass(frozen=True)
class GameBotEntry:
    """Una línea de ``history -bot``. ``epoch`` va desplazado (ver F-032): no se usa."""

    game_id: str
    white: str
    black: str
    white_elo: int
    black_elo: int
    result: str
    kind: str  # blitz, lightning, standard, crazyhouse, wild/fr…
    rated: bool
    base_min: int
    inc_s: int
    end: str  # Res, Mat, Fla, Dis…
    eco: str
    plies: int

    @classmethod
    def parse(cls, line: str) -> GameBotEntry | None:
        m = _GB_LINE.match(line.strip())
        if not m:
            return None
        g = m.groups()
        return cls(
            game_id=g[0], white=g[1], black=g[2], white_elo=int(g[3]), black_elo=int(g[4]),
            result=g[5], kind=g[6], rated=g[7] == "1", base_min=int(g[8]), inc_s=int(g[9]),
            end=g[10], eco=g[11], plies=int(g[12]),
        )  # fmt: skip


@dataclass(frozen=True)
class GameBotGame:
    """Una partida traída por GameBot: lo del listado, el inicio (con su zona,
    p. ej. ``Tue Mar 10, 12:52 PDT 2026``), cómo acabó y las jugadas en SAN."""

    entry: GameBotEntry
    started: str
    ending: str
    moves: list[str]


def parse_history(text: str) -> list[GameBotEntry]:
    return [e for e in (GameBotEntry.parse(line) for line in text.splitlines()) if e is not None]


def parse_moves(text: str) -> list[str]:
    """Respuesta de ``moves`` → jugadas en SAN, en orden."""
    moves: list[str] = []
    for _num, white, black in _MOVE_ROW.findall(text):
        moves.append(white)
        if black:
            moves.append(black)
    return moves


class GameBotSession:
    """Consultas a GameBot dentro de una sesión de :class:`FicsTelnet`."""

    def __init__(self, telnet: FicsTelnet) -> None:
        self._t = telnet

    def _tell(self, text: str, until: re.Pattern[bytes], what: str) -> tuple[str, re.Match[bytes]]:
        self._t.command(f"tell GameBot {text}")
        m = self._t._read_until(until, what)
        if m.group("other") is not None:
            raise GameBotError(f"GameBot ({what}): {m.group('other').decode('latin-1').strip()}")
        return self._t.before.decode("latin-1").replace("\n\r", "\n"), m

    def history(self, username: str, *, first: bool) -> tuple[list[GameBotEntry], bool]:
        """Una página (20) de ``history -bot`` (o ``next -bot``), de más reciente a
        más antigua, y si hay más."""
        cmd = f"history {check_username(username)} -bot" if first else "next -bot"
        text, m = self._tell(cmd, _GB_HISTORY_END, "history")
        return parse_history(text), m.group(1) == b"MoreGamesExist"

    def game(self, index: int, entry: GameBotEntry) -> GameBotGame:
        """La partida ``index`` (1 = la primera de la última página) en modo examen."""
        _text, m = self._tell(f"examine {index}", _GB_EXAMINED, "examine")
        white, black = m.group(1).decode(), m.group(2).decode()
        try:
            if (white.casefold(), black.casefold()) != (entry.white.casefold(), entry.black.casefold()):
                raise GameBotError(f"examine {index}: {white} vs. {black}, se esperaba {entry.white} vs. {entry.black}")
            self._t.command("forward 999")
            moves = parse_moves(self._t.command("moves"))
        finally:
            self._t.command("unexamine")
        if len(moves) != entry.plies:
            raise GameBotError(f"partida {entry.game_id}: {len(moves)} medias jugadas, se esperaban {entry.plies}")
        return GameBotGame(entry=entry, started=m.group(3).decode(), ending=m.group(4).decode().strip(), moves=moves)


def gamebot_new(
    username: str,
    is_known: Callable[[str], bool],
    on_game: Callable[[GameBotGame], None],
    *,
    pause: Callable[[], None],
    max_games: int,
    connect: Connect | None = None,
) -> int:
    """Trae por GameBot las partidas de ``username`` más recientes que la
    primera ya conocida, de la más reciente hacia atrás, una a una y con
    ``pause`` entre ellas; ``on_game`` guarda cada una. Como mucho
    ``max_games``. Devuelve cuántas ha entregado."""
    done = 0
    with FicsTelnet(connect or connect_telnet) as t:
        gb = GameBotSession(t)
        first = True
        while True:
            entries, more = gb.history(username, first=first)
            first = False
            for index, entry in enumerate(entries, start=1):
                if is_known(entry.game_id) or done >= max_games:
                    return done
                if done:
                    pause()
                on_game(gb.game(index, entry))
                done += 1
            if not more or not entries:
                return done


# --------------------------------------------------------------------------- #
# Fuente completa
# --------------------------------------------------------------------------- #


class FicsLiveSource:
    """``FicsSource`` real: partidas de la web y ``finger`` por telnet."""

    def __init__(self, web: FicsWebClient, connect: Connect | None = None) -> None:
        self._web = web
        self._connect = connect

    def finger(self, username: str) -> Finger:
        return finger(username, self._connect)

    def year(self, username: str, year: int) -> str | None:
        return self._web.year(username, year)

    def gamebot_new(
        self,
        username: str,
        is_known: Callable[[str], bool],
        on_game: Callable[[GameBotGame], None],
        *,
        pause: Callable[[], None],
        max_games: int,
    ) -> int:
        return gamebot_new(username, is_known, on_game, pause=pause, max_games=max_games, connect=self._connect)
