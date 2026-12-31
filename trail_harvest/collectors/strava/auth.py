"""Autorización OAuth2 con Strava.

Documentación: https://developers.strava.com/docs/authentication/

Flujo:
1. ``auth`` (una sola vez): abre en el navegador la página de autorización
   de Strava con ``scope=read,activity:read_all``. Strava redirige a
   ``http://localhost:<puerto>/callback?code=…``, donde escucha un servidor
   local de un solo uso. El ``code`` se cambia por un *refresh token* y un
   *access token* (6 h).
2. En cada ``sync``, si al access token le queda menos de 1 h, se pide otro
   con el refresh token. Strava puede devolver un refresh token nuevo: se
   guarda en el acto, porque el anterior deja de valer.

Todo se guarda en un único fichero con permisos 600 (directorio 700): el
Client ID, el Client Secret (hace falta para renovar) y los tokens. Nada de
eso se loguea ni se acepta por argumento de CLI, salvo el Client ID, que no
es secreto.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import logging
import os
import secrets
import stat
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from ...common.fsutil import atomic_write_bytes
from .client import TIMEOUT_S, AuthRequiredError, RateLimitedError, ServerError, SourceError

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://www.strava.com/oauth/authorize"
TOKEN_URL = "https://www.strava.com/oauth/token"
APP_SETTINGS_URL = "https://www.strava.com/settings/api"
SCOPE = "read,activity:read_all"

DEFAULT_TOKENS_DIR = Path("~/.config/strava")
TOKENS_FILENAME = "trail-harvest.json"
CLIENT_ID_ENV_VAR = "STRAVA_CLIENT_ID"
CLIENT_SECRET_ENV_VAR = "STRAVA_CLIENT_SECRET"

# Renovar el access token si le queda menos de 1 h (dura 6 h).
REFRESH_WINDOW_S = 3600.0
AUTH_HINT = "Ejecuta `python -m trail_harvest.collectors.strava auth`."


def tokens_path(tokens_dir: Path) -> Path:
    return tokens_dir.expanduser() / TOKENS_FILENAME


def _warn_if_open(path: Path) -> None:
    with contextlib.suppress(OSError):
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            log.warning("%s tiene permisos %o; deberían ser 600", path, mode)


def load_tokens(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AuthRequiredError(f"No hay autorización de Strava ({path}). {AUTH_HINT}") from None
    except (OSError, ValueError) as e:
        raise AuthRequiredError(f"Fichero de tokens ilegible ({path}): {type(e).__name__}. {AUTH_HINT}") from e
    _warn_if_open(path)
    required = ("client_id", "client_secret", "refresh_token")
    if not isinstance(data, dict) or any(not data.get(k) for k in required):
        raise AuthRequiredError(f"Fichero de tokens incompleto ({path}). {AUTH_HINT}")
    return data


def save_tokens(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()
    atomic_write_bytes(path, payload, mode=0o600)


def _token_request(session: requests.Session, data: dict[str, str], what: str) -> dict[str, Any]:
    try:
        resp = session.post(TOKEN_URL, data=data, timeout=TIMEOUT_S)
    except (requests.ConnectionError, requests.Timeout) as e:
        raise ServerError(f"{what}: error de red ({type(e).__name__})") from e
    if resp.status_code in (400, 401, 403):
        raise AuthRequiredError(
            f"Strava rechazó la petición de token ({what}, HTTP {resp.status_code}). "
            f"Puede que hayas revocado el acceso o cambiado el Client Secret. {AUTH_HINT}"
        )
    if resp.status_code == 429:
        raise RateLimitedError(f"{what}: HTTP 429")
    if 500 <= resp.status_code < 600:
        raise ServerError(f"{what}: HTTP {resp.status_code}")
    if not resp.ok:
        raise SourceError(f"{what}: HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError as e:
        raise SourceError(f"{what}: respuesta no JSON") from e
    if not isinstance(body, dict) or not body.get("access_token") or not body.get("refresh_token"):
        raise SourceError(f"{what}: respuesta sin tokens")
    return body


class StravaTokens:
    """Access token vigente, renovándolo con el refresh token cuando hace falta."""

    def __init__(
        self,
        path: Path,
        *,
        session: requests.Session,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = path
        self._session = session
        self._clock = clock
        self._data = load_tokens(path)

    def __repr__(self) -> str:  # nunca mostrar secretos
        return f"{type(self).__name__}(path={str(self._path)!r})"

    @property
    def athlete_id(self) -> str | None:
        value = self._data.get("athlete_id")
        return None if value is None else str(value)

    def _fresh(self) -> bool:
        try:
            expires_at = float(self._data.get("expires_at") or 0)
        except (TypeError, ValueError):
            return False
        return bool(self._data.get("access_token")) and expires_at - self._clock() > REFRESH_WINDOW_S

    def access_token(self, *, force: bool = False) -> str:
        if not force and self._fresh():
            return str(self._data["access_token"])
        log.debug("Renovando el access token de Strava")
        body = _token_request(
            self._session,
            {
                "client_id": str(self._data["client_id"]),
                "client_secret": str(self._data["client_secret"]),
                "grant_type": "refresh_token",
                "refresh_token": str(self._data["refresh_token"]),
            },
            "renovar token",
        )
        self._data.update(
            access_token=body["access_token"],
            refresh_token=body["refresh_token"],
            expires_at=body.get("expires_at"),
        )
        save_tokens(self._path, self._data)  # el refresh token anterior puede dejar de valer
        return str(body["access_token"])


# --------------------------------------------------------------------------- #
# Flujo de autorización (subcomando auth)
# --------------------------------------------------------------------------- #


def authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "approval_prompt": "auto",
            "scope": SCOPE,
            "state": state,
        }
    )
    return f"{AUTHORIZE_URL}?{query}"


def parse_redirect(url: str, state: str) -> tuple[str, str]:
    """Extrae ``(code, scope)`` de la URL a la que Strava redirige."""
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(url.strip()).query)
    if params.get("error"):
        raise AuthRequiredError(f"Strava no concedió el acceso ({params['error'][0]})")
    if params.get("state", [""])[0] != state:
        raise AuthRequiredError("La respuesta de Strava no corresponde a esta petición (state)")
    code = params.get("code", [""])[0]
    if not code:
        raise AuthRequiredError("La URL no contiene el código de autorización")
    return code, params.get("scope", [""])[0]


def check_scope(scope: str) -> None:
    granted = set(scope.split(","))
    if "activity:read_all" in granted:
        return
    if "activity:read" in granted:
        log.warning(
            "Solo se ha concedido activity:read: las actividades privadas no se "
            "recogerán. Repite `auth` y marca «Ver datos sobre tus actividades privadas»."
        )
        return
    raise AuthRequiredError(
        "No se ha concedido acceso a las actividades. Repite `auth` y marca la casilla "
        "de ver los datos de tus actividades."
    )


class _CallbackServer(http.server.HTTPServer):
    redirect_path: str | None = None


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    server: _CallbackServer

    def do_GET(self) -> None:  # noqa: N802 - nombre impuesto por BaseHTTPRequestHandler
        if not self.path.startswith("/callback"):
            self.send_error(404)
            return
        self.server.redirect_path = self.path
        body = (
            "<!doctype html><meta charset='utf-8'><title>trail-harvest</title>"
            "<p style='font-family:sans-serif'>Autorización recibida. "
            "Ya puedes cerrar esta pestaña y volver a la terminal.</p>"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - firma heredada
        log.debug("callback: %s", format % args)  # la URL lleva el code: solo en debug


def wait_for_redirect(port: int, timeout_s: float, on_ready: Callable[[str], None]) -> str:
    """Levanta el servidor local, llama a ``on_ready(redirect_uri)`` y espera a
    que Strava redirija. Devuelve la URL completa recibida."""
    server = _CallbackServer(("127.0.0.1", port), _CallbackHandler)
    server.timeout = 1.0
    try:
        redirect_uri = f"http://localhost:{server.server_address[1]}/callback"
        on_ready(redirect_uri)
        deadline = time.monotonic() + timeout_s
        while server.redirect_path is None:
            if time.monotonic() > deadline:
                raise AuthRequiredError("No llegó la redirección de Strava a tiempo")
            server.handle_request()
        return f"{redirect_uri.rsplit('/callback', 1)[0]}{server.redirect_path}"
    finally:
        server.server_close()


def exchange_code(session: requests.Session, client_id: str, client_secret: str, code: str) -> dict[str, Any]:
    return _token_request(
        session,
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
        },
        "autorización",
    )


def tokens_from_exchange(client_id: str, client_secret: str, scope: str, body: dict[str, Any]) -> dict[str, Any]:
    athlete = body.get("athlete")
    if not isinstance(athlete, dict):
        athlete = {}
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "access_token": body["access_token"],
        "refresh_token": body["refresh_token"],
        "expires_at": body.get("expires_at"),
        "scope": scope,
        "athlete_id": athlete.get("id"),
    }


def new_state() -> str:
    return secrets.token_urlsafe(16)


def client_id_from_env_or_file(path: Path) -> str | None:
    env_value = os.environ.get(CLIENT_ID_ENV_VAR)
    if env_value:
        return env_value.strip()
    with contextlib.suppress(AuthRequiredError):
        return str(load_tokens(path)["client_id"])
    return None


def open_browser_later(url: str) -> None:
    """Abre el navegador sin bloquear (algunos navegadores tardan en volver)."""
    import webbrowser

    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
