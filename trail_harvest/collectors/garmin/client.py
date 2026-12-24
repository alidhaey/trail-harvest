"""Adaptador sobre ``garminconnect``.

Es el único módulo (junto con ``auth``) que conoce la librería: si su API
cambia, solo hay que tocar aquí. El resto del código trabaja contra el
protocolo ``GarminSource`` y las excepciones de este módulo, lo que permite
testearlo con un cliente falso.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator
from datetime import date
from typing import TYPE_CHECKING, Any, Protocol

from ...common.pacing import TransientError
from .models import Format

if TYPE_CHECKING:
    from garminconnect import Garmin


# --------------------------------------------------------------------------- #
# Excepciones propias
# --------------------------------------------------------------------------- #


class SourceError(Exception):
    """Error permanente hablando con Garmin (no se reintenta en esta ejecución)."""


class NotAvailableError(SourceError):
    """El recurso no existe (404). P. ej. el FIT de una actividad manual."""


class AuthRequiredError(SourceError):
    """No hay sesión válida: hay que ejecutar ``login``."""


class RateLimitedError(TransientError):
    category = "rate_limited"


class ServerError(TransientError):
    category = "server_error"


# --------------------------------------------------------------------------- #
# Protocolo
# --------------------------------------------------------------------------- #


class GarminSource(Protocol):
    def list_activities(
        self, start: int, limit: int, since: date | None, until: date | None
    ) -> list[dict[str, Any]]:
        """Página de actividades, de la más reciente a la más antigua."""
        ...

    def download(self, activity_id: str, fmt: Format) -> bytes:
        """Fichero de la actividad: ORIGINAL (zip), GPX o TCX."""
        ...

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        """Detalle completo de la actividad."""
        ...


# --------------------------------------------------------------------------- #
# Traducción de excepciones
# --------------------------------------------------------------------------- #

_STATUS_RE = re.compile(r"(?:API Error|Error|HTTP)\s*(\d{3})")


def _iter_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def _status_code(exc: BaseException) -> int | None:
    for e in _iter_chain(exc):
        status = getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(status, int):
            return status
        status = getattr(e, "status_code", None)
        if isinstance(status, int):
            return status
    for e in _iter_chain(exc):
        match = _STATUS_RE.search(str(e))
        if match:
            return int(match.group(1))
    return None


def _retry_after(exc: BaseException) -> float | None:
    for e in _iter_chain(exc):
        headers = getattr(getattr(e, "response", None), "headers", None)
        if not headers:
            continue
        with contextlib.suppress(Exception):
            value = headers.get("Retry-After")
            if value is not None:
                return max(0.0, float(value))
    return None


def _is_network_error(exc: BaseException) -> bool:
    import requests

    for e in _iter_chain(exc):
        if isinstance(e, requests.ConnectionError | requests.Timeout | TimeoutError):
            return True
        if isinstance(e, ConnectionError):  # builtin
            return True
    return False


def translate_exception(exc: BaseException) -> Exception:
    """Convierte una excepción de garminconnect/requests en una nuestra."""
    import garminconnect as gc

    if isinstance(exc, SourceError | TransientError):
        return exc  # type: ignore[return-value]
    msg = str(exc)
    if isinstance(exc, gc.GarminConnectTooManyRequestsError):
        return RateLimitedError(msg, retry_after=_retry_after(exc))
    if isinstance(exc, gc.GarminConnectAuthenticationError):
        return AuthRequiredError(msg)
    if isinstance(exc, gc.GarminConnectNotFoundError):
        return NotAvailableError(msg)

    status = _status_code(exc)
    if status in (427, 429):
        return RateLimitedError(msg, retry_after=_retry_after(exc))
    if status in (401, 403):
        return AuthRequiredError(msg)
    if status == 404:
        return NotAvailableError(msg)
    if status is not None and 500 <= status < 600:
        return ServerError(msg, retry_after=_retry_after(exc))
    if status is None and _is_network_error(exc):
        return ServerError(f"error de red: {msg}")
    return SourceError(msg)


@contextlib.contextmanager
def translated() -> Iterator[None]:
    try:
        yield
    except (KeyboardInterrupt, SystemExit, MemoryError):
        raise
    except Exception as e:
        raise translate_exception(e) from e


# --------------------------------------------------------------------------- #
# Implementación real
# --------------------------------------------------------------------------- #


class GarminConnectSource:
    """``GarminSource`` sobre un ``garminconnect.Garmin`` ya autenticado.

    El ``Garmin`` debe crearse con ``retry_attempts=0``: los reintentos y el
    backoff los gestiona ``common.pacing`` para controlarlos y testearlos.
    """

    def __init__(self, api: Garmin) -> None:
        self._api = api

    def list_activities(
        self, start: int, limit: int, since: date | None, until: date | None
    ) -> list[dict[str, Any]]:
        # No usamos get_activities_by_date(): pagina internamente sin pausas.
        # Llamamos al mismo endpoint con nuestra paginación (y nuestro ritmo).
        params: dict[str, str] = {"start": str(start), "limit": str(limit)}
        if since is not None:
            params["startDate"] = since.isoformat()
        if until is not None:
            params["endDate"] = until.isoformat()
        with translated():
            result = self._api.connectapi(self._api.garmin_connect_activities, params=params)
        if not result:
            return []
        if not isinstance(result, list):
            raise SourceError(f"Respuesta inesperada del listado: {type(result).__name__}")
        return result

    def download(self, activity_id: str, fmt: Format) -> bytes:
        from garminconnect import Garmin

        mapping = {
            Format.ORIGINAL: Garmin.ActivityDownloadFormat.ORIGINAL,
            Format.GPX: Garmin.ActivityDownloadFormat.GPX,
            Format.TCX: Garmin.ActivityDownloadFormat.TCX,
        }
        if fmt not in mapping:
            raise ValueError(f"Formato no descargable: {fmt}")
        with translated():
            data = self._api.download_activity(activity_id, dl_fmt=mapping[fmt])
        if not data:
            raise NotAvailableError(f"Garmin devolvió un fichero vacío ({fmt.value})")
        return bytes(data)

    def get_json(self, path: str, params: dict[str, str]) -> Any:
        """GET genérico (datos de salud, F-048). ``None`` si viene sin contenido."""
        with translated():
            return self._api.connectapi(path, params=params) or None

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        with translated():
            data = self._api.get_activity(activity_id)
        if not isinstance(data, dict):
            raise SourceError("Respuesta inesperada del detalle de actividad")
        return data
