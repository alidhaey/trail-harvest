"""Garmin Connect Personal API (autenticación con clave de API).

Documentación: https://developer.garmin.com/gc-developer-program/personal/personal-api/
Cliente de referencia de Garmin: https://github.com/garmin/connect-personal-api-python

Flujo:
1. La clave (creada en https://connect.garmin.com/app/settings/personalApiToken)
   se cambia por un token JWT válido 24 h:
   ``POST /personalapitoken-service/personal-api/personal-api-key/token``
   con ``Authorization: ApiKey <clave>``. No hay refresh: se pide otro.
2. Los datos se piden con ``Authorization: Bearer <token>``. Los endpoints de
   actividades son los mismos que usa Garmin Connect.

El token se cachea (0600) para no pedir uno nuevo en cada ejecución de cron.
La clave nunca se loguea ni se acepta por argumento de CLI.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import stat
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import requests

from ...common.fsutil import atomic_write_bytes
from .client import (
    AuthRequiredError,
    NotAvailableError,
    RateLimitedError,
    ServerError,
    SourceError,
)
from .models import Format

log = logging.getLogger(__name__)

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
LIST_PATH = "/activitylist-service/activities/search/activities"
DETAIL_PATH = "/activity-service/activity/{id}"
ORIGINAL_PATH = "/download-service/files/activity/{id}"
# No documentados en la Personal API (el cliente oficial solo baja el original).
# Se intentan; si la API los rechaza (403/404) se registran como no disponibles.
EXPORT_PATHS = {
    Format.GPX: "/download-service/export/gpx/activity/{id}",
    Format.TCX: "/download-service/export/tcx/activity/{id}",
}

API_KEY_ENV_VAR = "GARMIN_PERSONAL_API_KEY"
# Mismo fichero que la CLI oficial de Garmin (gc-personal), para compartir clave.
DEFAULT_API_KEY_FILE = Path("~/.config/garmin/connect-personal-api-key")
TOKEN_CACHE_FILENAME = "personal_api_token.json"
KEY_SETTINGS_URL = "https://connect.garmin.com/app/settings/personalApiToken"

TIMEOUT_S = 30.0
# Renovar el token si le queda menos de 1 h (dura 24 h).
REFRESH_WINDOW_S = 3600.0
USER_AGENT = "trail-harvest/0.1 (+personal data sync)"


# --------------------------------------------------------------------------- #
# Clave
# --------------------------------------------------------------------------- #


def _clean_key(value: str, origin: str) -> str:
    key = value.strip()
    if not key or any(c.isspace() for c in key):
        raise AuthRequiredError(f"La clave de API de {origin} está vacía o no es válida")
    return key


def _warn_if_open(path: Path, what: str) -> None:
    with contextlib.suppress(OSError):
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            log.warning("%s %s tiene permisos %o; deberían ser 600", what, path, mode)


def find_api_key(key_file: Path | None = None) -> str | None:
    """Clave desde ``GARMIN_PERSONAL_API_KEY`` o el fichero; ``None`` si no hay.

    Un ``key_file`` explícito tiene prioridad sobre la variable de entorno.
    """
    if key_file is None:
        env_value = os.environ.get(API_KEY_ENV_VAR)
        if env_value is not None:
            return _clean_key(env_value, f"la variable {API_KEY_ENV_VAR}")
    path = (key_file or DEFAULT_API_KEY_FILE).expanduser()
    if not path.is_file():
        if key_file is not None:
            raise AuthRequiredError(f"No existe el fichero de clave {path}")
        return None
    _warn_if_open(path, "El fichero de clave")
    return _clean_key(path.read_text(encoding="utf-8"), f"el fichero {path}")


def save_api_key(key: str, key_file: Path | None = None) -> Path:
    """Guarda la clave con permisos 0600 (directorio 0700)."""
    path = (key_file or DEFAULT_API_KEY_FILE).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write_bytes(path, (_clean_key(key, "la entrada") + "\n").encode(), mode=0o600)
    return path


# --------------------------------------------------------------------------- #
# Token
# --------------------------------------------------------------------------- #


def _jwt_exp(token: str) -> float:
    try:
        payload_b64 = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4)))
        return float(payload["exp"])
    except (IndexError, KeyError, TypeError, ValueError) as e:
        raise SourceError("El endpoint de token no devolvió un JWT con 'exp'") from e


def _retry_after(resp: requests.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def _http_error(resp: requests.Response, what: str) -> Exception:
    """Traduce una respuesta HTTP fallida (sin incluir el cuerpo: puede llevar datos)."""
    status = resp.status_code
    msg = f"{what}: HTTP {status}"
    if status in (427, 429):
        return RateLimitedError(msg, retry_after=_retry_after(resp))
    if 500 <= status < 600:
        return ServerError(msg, retry_after=_retry_after(resp))
    if status == 401:
        return AuthRequiredError(msg)
    if status == 403:
        return AuthRequiredError(f"{msg} (la clave no tiene acceso a este recurso)")
    if status == 404:
        return NotAvailableError(msg)
    return SourceError(msg)


class PersonalTokenProvider:
    """Cambia la clave por un token y lo cachea en disco hasta que casi caduque."""

    def __init__(
        self,
        api_key: str,
        cache_file: Path,
        *,
        session: requests.Session,
        base_url: str = BASE_URL,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = api_key
        self._cache_file = cache_file.expanduser()
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._clock = clock
        # La caché solo vale para esta clave (no se guarda la clave, solo su hash).
        self._fingerprint = hashlib.sha256(f"{self._base_url}\0{api_key}".encode()).hexdigest()
        self._token: str | None = None
        self._expires_at = 0.0

    def __repr__(self) -> str:  # nunca mostrar clave ni token
        return f"{type(self).__name__}(cache_file={str(self._cache_file)!r})"

    def _fresh(self) -> bool:
        return self._token is not None and self._expires_at - self._clock() > REFRESH_WINDOW_S

    def _load_cache(self) -> None:
        try:
            data = json.loads(self._cache_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.warning("Caché de token ilegible (%s); se pedirá uno nuevo", self._cache_file)
            return
        _warn_if_open(self._cache_file, "La caché de token")
        if not isinstance(data, dict) or data.get("fingerprint") != self._fingerprint:
            return
        with contextlib.suppress(KeyError, TypeError, ValueError):
            self._token = str(data["access_token"])
            self._expires_at = float(data["expires_at"])

    def token(self, *, force: bool = False) -> str:
        if not force and not self._fresh():
            self._load_cache()
        if not force and self._fresh():
            return self._token  # type: ignore[return-value]

        log.debug("Pidiendo un token nuevo a la Personal API")
        try:
            resp = self._session.post(
                self._base_url + TOKEN_PATH,
                headers={"Accept": "*/*", "Authorization": f"ApiKey {self._key}"},
                timeout=TIMEOUT_S,
            )
        except (requests.ConnectionError, requests.Timeout) as e:
            raise ServerError(f"error de red pidiendo token: {type(e).__name__}") from e
        if resp.status_code in (401, 403):
            raise AuthRequiredError(
                f"Garmin rechazó la clave de API (HTTP {resp.status_code}). Puede haber "
                f"caducado o haberse borrado: crea otra en {KEY_SETTINGS_URL} y guárdala con "
                "`python -m trail_harvest.collectors.garmin api-key`."
            )
        if not resp.ok:
            raise _http_error(resp, "token")
        token = resp.text.strip()
        self._token, self._expires_at = token, _jwt_exp(token)
        payload = {
            "fingerprint": self._fingerprint,
            "access_token": token,
            "expires_at": self._expires_at,
        }
        self._cache_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write_bytes(self._cache_file, json.dumps(payload).encode(), mode=0o600)
        return token


# --------------------------------------------------------------------------- #
# Fuente de actividades
# --------------------------------------------------------------------------- #


class PersonalApiSource:
    """``GarminSource`` sobre la Personal API, con ``requests`` directamente."""

    def __init__(
        self,
        tokens: PersonalTokenProvider,
        *,
        session: requests.Session,
        base_url: str = BASE_URL,
    ) -> None:
        self._tokens = tokens
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._export_unsupported: set[Format] = set()

    def _get(self, path: str, *, params: dict[str, str] | None = None, accept: str, what: str) -> requests.Response:
        for attempt in range(2):
            headers = {
                "Accept": accept,
                "Authorization": f"Bearer {self._tokens.token(force=attempt > 0)}",
            }
            try:
                resp = self._session.get(
                    self._base_url + path, headers=headers, params=params, timeout=TIMEOUT_S
                )
            except (requests.ConnectionError, requests.Timeout) as e:
                raise ServerError(f"{what}: error de red ({type(e).__name__})") from e
            # Un token puede dejar de valer antes de caducar: se pide otro una vez.
            if resp.status_code == 401 and attempt == 0:
                log.info("Token rechazado (401); pidiendo uno nuevo")
                continue
            if not resp.ok:
                raise _http_error(resp, what)
            return resp
        raise AssertionError("inalcanzable")

    def list_activities(
        self, start: int, limit: int, since: date | None, until: date | None
    ) -> list[dict[str, Any]]:
        params = {"start": str(start), "limit": str(limit)}
        if since is not None:
            params["startDate"] = since.isoformat()
        if until is not None:
            params["endDate"] = until.isoformat()
        resp = self._get(LIST_PATH, params=params, accept="application/json", what="listado")
        if not resp.content:
            return []
        data = resp.json()
        if not isinstance(data, list):
            raise SourceError(f"Respuesta inesperada del listado: {type(data).__name__}")
        return data

    def download(self, activity_id: str, fmt: Format) -> bytes:
        if not activity_id.isdecimal():
            raise SourceError(f"activity_id no válido: {activity_id!r}")
        if fmt is Format.ORIGINAL:
            resp = self._get(
                ORIGINAL_PATH.format(id=activity_id),
                accept="application/zip, application/x-zip-compressed, application/octet-stream",
                what=f"original {activity_id}",
            )
        elif fmt in EXPORT_PATHS:
            if fmt in self._export_unsupported:
                raise NotAvailableError(f"{fmt.value} no disponible en la Personal API")
            try:
                resp = self._get(
                    EXPORT_PATHS[fmt].format(id=activity_id), accept="*/*", what=f"{fmt.value} {activity_id}"
                )
            except AuthRequiredError as e:
                # 403 en exportación = la Personal API no ofrece este formato.
                # No es un problema de sesión: no volver a intentarlo en esta ejecución.
                if "403" not in str(e):
                    raise
                log.warning(
                    "La Personal API no permite exportar %s; se marcará como no disponible",
                    fmt.value,
                )
                self._export_unsupported.add(fmt)
                raise NotAvailableError(str(e)) from e
        else:
            raise ValueError(f"Formato no descargable: {fmt}")
        if not resp.content:
            raise NotAvailableError(f"Garmin devolvió un fichero vacío ({fmt.value})")
        return resp.content

    def get_json(self, path: str, params: dict[str, str]) -> Any:
        """GET genérico (datos de salud, F-048). ``None`` si viene sin contenido (204)."""
        what = path.split("/")[1]  # sin la ruta entera: lleva fechas
        resp = self._get(path, params=params, accept="application/json", what=what)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as e:
            raise SourceError(f"{what}: la respuesta no es JSON") from e

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        resp = self._get(
            DETAIL_PATH.format(id=activity_id), accept="application/json", what=f"detalle {activity_id}"
        )
        data = resp.json() if resp.content else None
        if not isinstance(data, dict):
            raise SourceError("Respuesta inesperada del detalle de actividad")
        return data


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session


def open_personal_source(tokens_dir: Path, key_file: Path | None = None) -> PersonalApiSource:
    """Crea la fuente con la clave encontrada. ``AuthRequiredError`` si no hay clave."""
    key = find_api_key(key_file)
    if key is None:
        raise AuthRequiredError(
            f"No hay clave de API (ni {API_KEY_ENV_VAR} ni {DEFAULT_API_KEY_FILE})"
        )
    session = new_session()
    provider = PersonalTokenProvider(
        key, tokens_dir.expanduser() / TOKEN_CACHE_FILENAME, session=session
    )
    return PersonalApiSource(provider, session=session)
