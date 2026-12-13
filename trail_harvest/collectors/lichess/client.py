"""Cliente HTTP de la API de Lichess y token personal.

- Documentación: https://lichess.org/api (especificación OpenAPI en
  https://github.com/lichess-org/api).
- Exportación: ``GET /api/games/user/{usuario}`` con
  ``Accept: application/x-ndjson`` devuelve una partida JSON por línea.
  Velocidad documentada: 25 partidas/s sin token, 30/s con token y 60/s
  con token descargando las propias.
- Límites: una sola petición a la vez; ante un 429, esperar un minuto.

**Token.** Opcional (sin él la exportación funciona, más despacio). Se crea
**sin scopes** en https://lichess.org/account/oauth/token: exportar las
propias partidas no necesita ninguno, y un token sin scopes no permite
hacer nada si se filtra. Se toma de ``LICHESS_API_TOKEN`` o de
``~/.config/trail-harvest/lichess-token`` (0600). Nunca por argumento.
"""

from __future__ import annotations

import contextlib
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

BASE_URL = "https://lichess.org"
TIMEOUT_S = 60.0  # la exportación es un stream; cada tanda tarda unos segundos
USER_AGENT = "trail-harvest/0.1 (+personal data sync)"
TOKEN_ENV_VAR = "LICHESS_API_TOKEN"
DEFAULT_TOKEN_FILE = Path("~/.config/trail-harvest/lichess-token")
TOKEN_SETTINGS_URL = "https://lichess.org/account/oauth/token"
RATE_LIMIT_WAIT_S = 60.0  # lo que pide Lichess ante un 429

_USERNAME = re.compile(r"^[A-Za-z0-9_-]{2,30}$")


# --------------------------------------------------------------------------- #
# Excepciones
# --------------------------------------------------------------------------- #


class SourceError(Exception):
    """Error permanente hablando con Lichess (no se reintenta en esta ejecución)."""


class AuthRequiredError(SourceError):
    """Lichess rechaza el token: hay que crear otro y ejecutar ``token``."""


class UserNotFoundError(SourceError):
    """El usuario no existe (404)."""


class RateLimitedError(TransientError):
    category = "rate_limited"


class ServerError(TransientError):
    category = "server_error"


# --------------------------------------------------------------------------- #
# Token
# --------------------------------------------------------------------------- #


def clean_token(value: str, origin: str) -> str:
    token = value.strip()
    if not token or any(c.isspace() for c in token):
        raise AuthRequiredError(f"El token de Lichess de {origin} está vacío o no es válido")
    return token


def find_token(token_file: Path | None = None) -> str | None:
    """Token desde ``LICHESS_API_TOKEN`` o el fichero; ``None`` si no hay.

    Un ``token_file`` explícito tiene prioridad sobre la variable de entorno.
    """
    if token_file is None:
        env_value = os.environ.get(TOKEN_ENV_VAR)
        if env_value is not None:
            return clean_token(env_value, f"la variable {TOKEN_ENV_VAR}")
    path = (token_file or DEFAULT_TOKEN_FILE).expanduser()
    if not path.is_file():
        if token_file is not None:
            raise AuthRequiredError(f"No existe el fichero de token {path}")
        return None
    with contextlib.suppress(OSError):
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            log.warning("El fichero de token %s tiene permisos %o; deberían ser 600", path, mode)
    return clean_token(path.read_text(encoding="utf-8"), f"el fichero {path}")


def save_token(token: str, token_file: Path | None = None) -> Path:
    """Guarda el token con permisos 0600 (directorio 0700)."""
    path = (token_file or DEFAULT_TOKEN_FILE).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write_bytes(path, (clean_token(token, "la entrada") + "\n").encode(), mode=0o600)
    return path


def check_username(username: str) -> str:
    if not _USERNAME.match(username):
        raise SourceError(f"Nombre de usuario de Lichess no válido: {username!r}")
    return username


# --------------------------------------------------------------------------- #
# Protocolo y cliente
# --------------------------------------------------------------------------- #


class LichessSource(Protocol):
    @property
    def authenticated(self) -> bool: ...

    def account(self) -> dict[str, Any]:
        """Perfil del dueño del token (``GET /api/account``)."""
        ...

    def user(self, username: str) -> dict[str, Any]:
        """Perfil público (``GET /api/user/{usuario}``), con ``count``."""
        ...

    def export_games(self, username: str, since_ms: int | None, max_games: int) -> list[bytes]:
        """Hasta ``max_games`` partidas (terminadas y en curso) creadas desde
        ``since_ms``, de la más antigua a la más reciente: una línea NDJSON
        por partida, tal cual llega."""
        ...


def _http_error(resp: requests.Response, what: str) -> Exception:
    """Traduce una respuesta fallida (sin el cuerpo: puede llevar datos)."""
    status = resp.status_code
    msg = f"{what}: HTTP {status}"
    if status == 429:
        return RateLimitedError(msg, retry_after=RATE_LIMIT_WAIT_S)
    if 500 <= status < 600:
        return ServerError(msg)
    if status in (401, 403):
        return AuthRequiredError(
            f"{msg}. Lichess rechaza el token: crea otro en {TOKEN_SETTINGS_URL} "
            "y guárdalo con `python -m trail_harvest.collectors.lichess token`"
        )
    if status == 404:
        return UserNotFoundError(msg)
    return SourceError(msg)


class LichessApiSource:
    """``LichessSource`` sobre ``requests``. Con ``token=None``, anónimo."""

    def __init__(self, token: str | None, *, session: requests.Session, base_url: str = BASE_URL) -> None:
        self._token = token
        self._session = session
        self._base_url = base_url.rstrip("/")

    @property
    def authenticated(self) -> bool:
        return self._token is not None

    def _request(self, path: str, *, accept: str, params: dict[str, str] | None, what: str) -> requests.Response:
        headers = {"Accept": accept}
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            resp = self._session.get(self._base_url + path, headers=headers, params=params, timeout=TIMEOUT_S)
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as e:
            # ChunkedEncodingError: el stream se cortó a mitad del cuerpo.
            raise ServerError(f"{what}: error de red ({type(e).__name__})") from e
        if not resp.ok:
            raise _http_error(resp, what)
        return resp

    def _json(self, path: str, what: str) -> dict[str, Any]:
        resp = self._request(path, accept="application/json", params=None, what=what)
        try:
            data = resp.json()
        except ValueError as e:
            raise SourceError(f"{what}: la respuesta no es JSON") from e
        if not isinstance(data, dict):
            raise SourceError(f"{what}: respuesta inesperada")
        return data

    def account(self) -> dict[str, Any]:
        if self._token is None:
            raise AuthRequiredError("No hay token de Lichess")
        return self._json("/api/account", "perfil (token)")

    def user(self, username: str) -> dict[str, Any]:
        return self._json(f"/api/user/{quote(check_username(username))}", f"perfil de {username}")

    def export_games(self, username: str, since_ms: int | None, max_games: int) -> list[bytes]:
        params = {
            "max": str(max_games),
            "sort": "dateAsc",
            "ongoing": "true",
            "finished": "true",
            "pgnInJson": "true",
            "opening": "true",
            "clocks": "true",
        }
        if since_ms is not None:
            params["since"] = str(since_ms)
        what = f"exportación de {username}"
        resp = self._request(
            f"/api/games/user/{quote(check_username(username))}",
            accept="application/x-ndjson",
            params=params,
            what=what,
        )
        return [line for line in resp.content.splitlines() if line.strip()]


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session
