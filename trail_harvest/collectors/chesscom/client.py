"""Cliente HTTP de la API pública de Chess.com (*Published-Data API*) y
usuario guardado.

- Documentación: https://www.chess.com/news/view/published-data-api
- Sin autenticación. Solo lectura. Peticiones **en serie**: en paralelo
  responde 429.
- ``/pub/player/{usuario}/games/archives`` → URLs de los meses con partidas,
  de más antiguo a más reciente.
- ``/pub/player/{usuario}/games/{YYYY}/{MM}`` → ``{"games": [...]}``: las
  partidas **terminadas** cuyo **fin** cae en ese mes (UTC).
- Chess.com refresca estos datos cada 12–24 h.

**Usuario.** No es secreto, pero es un dato personal: no va en el repo. Se
guarda con ``chesscom user`` en ``~/.config/trail-harvest/chesscom-user``
(0600), o se toma de ``CHESSCOM_USERNAME``; ``--user`` manda sobre ambos.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import stat
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import requests

from ...common.fsutil import atomic_write_bytes
from ...common.pacing import TransientError

log = logging.getLogger(__name__)

BASE_URL = "https://api.chess.com/pub"
TIMEOUT_S = 60.0
USER_AGENT = "trail-harvest/0.1 (+personal data sync)"
USER_ENV_VAR = "CHESSCOM_USERNAME"
DEFAULT_USER_FILE = Path("~/.config/trail-harvest/chesscom-user")
RATE_LIMIT_WAIT_S = 60.0

_USERNAME = re.compile(r"^[A-Za-z0-9_-]{3,30}$")
_ARCHIVE = re.compile(r"/games/(\d{4})/(\d{2})/?$")


# --------------------------------------------------------------------------- #
# Excepciones
# --------------------------------------------------------------------------- #


class SourceError(Exception):
    """Error permanente hablando con Chess.com (no se reintenta en esta ejecución)."""


class UserNotFoundError(SourceError):
    """El usuario no existe (404) o ya no está disponible (410)."""


class RateLimitedError(TransientError):
    category = "rate_limited"


class ServerError(TransientError):
    category = "server_error"


# --------------------------------------------------------------------------- #
# Usuario guardado
# --------------------------------------------------------------------------- #


def check_username(username: str) -> str:
    username = username.strip()
    if not _USERNAME.match(username):
        raise SourceError(f"Nombre de usuario de Chess.com no válido: {username!r}")
    return username


def find_user(user_file: Path | None = None) -> str | None:
    """Usuario desde ``CHESSCOM_USERNAME`` o el fichero; ``None`` si no hay.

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


def archive_month(url: str) -> str | None:
    """``…/games/2026/03`` → ``"2026/03"``; ``None`` si no lo parece."""
    m = _ARCHIVE.search(url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


# --------------------------------------------------------------------------- #
# Protocolo y cliente
# --------------------------------------------------------------------------- #


class ChesscomSource(Protocol):
    def player(self, username: str) -> dict[str, Any]:
        """Perfil público (``/pub/player/{usuario}``)."""
        ...

    def stats(self, username: str) -> dict[str, Any]:
        """Estadísticas por ritmo (``/pub/player/{usuario}/stats``)."""
        ...

    def archives(self, username: str) -> list[str]:
        """Meses con partidas, ``"YYYY/MM"``, de más antiguo a más reciente."""
        ...

    def month(self, username: str, month: str) -> bytes:
        """Respuesta del archivo de un mes, tal cual (JSON ``{"games": [...]}``)."""
        ...


def _http_error(resp: requests.Response, what: str) -> Exception:
    status = resp.status_code
    msg = f"{what}: HTTP {status}"
    if status == 429:
        return RateLimitedError(msg, retry_after=RATE_LIMIT_WAIT_S)
    if 500 <= status < 600:
        return ServerError(msg)
    if status in (404, 410):
        return UserNotFoundError(msg)
    return SourceError(msg)


class ChesscomApiSource:
    """``ChesscomSource`` sobre ``requests``."""

    def __init__(self, *, session: requests.Session, base_url: str = BASE_URL) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")

    def _get(self, path: str, what: str) -> bytes:
        try:
            resp = self._session.get(
                self._base_url + path, headers={"Accept": "application/json"}, timeout=TIMEOUT_S
            )
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as e:
            raise ServerError(f"{what}: error de red ({type(e).__name__})") from e
        if not resp.ok:
            raise _http_error(resp, what)
        return resp.content

    def _json(self, path: str, what: str) -> dict[str, Any]:
        try:
            data = json.loads(self._get(path, what))
        except ValueError as e:
            raise SourceError(f"{what}: la respuesta no es JSON") from e
        if not isinstance(data, dict):
            raise SourceError(f"{what}: respuesta inesperada")
        return data

    @staticmethod
    def _user_path(username: str) -> str:
        return f"/player/{quote(check_username(username).lower())}"

    def player(self, username: str) -> dict[str, Any]:
        return self._json(self._user_path(username), f"perfil de {username}")

    def stats(self, username: str) -> dict[str, Any]:
        return self._json(self._user_path(username) + "/stats", f"estadísticas de {username}")

    def archives(self, username: str) -> list[str]:
        data = self._json(self._user_path(username) + "/games/archives", "lista de meses")
        urls = data.get("archives")
        if not isinstance(urls, list):
            raise SourceError("lista de meses: respuesta inesperada")
        months = [m for m in (archive_month(str(u)) for u in urls) if m]
        return sorted(set(months))

    def month(self, username: str, month: str) -> bytes:
        if not re.fullmatch(r"\d{4}/\d{2}", month):
            raise SourceError(f"Mes no válido: {month!r}")
        return self._get(self._user_path(username) + f"/games/{month}", f"partidas de {month}")


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session
