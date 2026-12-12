"""Cliente HTTP de la API v3 de Strava.

- Documentación: https://developers.strava.com/docs/reference/
- Límites: https://developers.strava.com/docs/rate-limits/

El resto del código trabaja contra el protocolo ``StravaSource`` y las
excepciones de este módulo, lo que permite testearlo con un cliente falso.

**Presupuesto de peticiones.** Strava limita por app y atleta: lecturas
(``X-ReadRateLimit-*``) y total (``X-RateLimit-*``), cada uno con una
ventana de 15 minutos (se reinicia a :00, :15, :30, :45) y otra diaria (se
reinicia a medianoche UTC). ``RateBudget`` lee esas cabeceras en cada
respuesta y, antes de cada petición, espera al siguiente cuarto de hora si
la ventana está casi agotada, o para la ejecución si lo está el día.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import requests

from ...common.pacing import SleepFn, TransientError, format_duration

log = logging.getLogger(__name__)

BASE_URL = "https://www.strava.com/api/v3"
TIMEOUT_S = 30.0
USER_AGENT = "trail-harvest/0.1 (+personal data sync)"

STREAM_KEYS = (
    "time,latlng,distance,altitude,velocity_smooth,heartrate,cadence,watts,temp,moving,grade_smooth"
)


# --------------------------------------------------------------------------- #
# Excepciones
# --------------------------------------------------------------------------- #


class SourceError(Exception):
    """Error permanente hablando con Strava (no se reintenta en esta ejecución)."""


class NotAvailableError(SourceError):
    """El recurso no existe (404). P. ej. los streams de una actividad manual."""


class AuthRequiredError(SourceError):
    """No hay autorización válida: hay que ejecutar ``auth``."""


class RateLimitedError(TransientError):
    category = "rate_limited"


class ServerError(TransientError):
    category = "server_error"


class DailyLimitError(TransientError):
    """Agotado el presupuesto diario: no tiene sentido reintentar hasta mañana."""

    category = "daily_limit"


# --------------------------------------------------------------------------- #
# Protocolo
# --------------------------------------------------------------------------- #


class StravaSource(Protocol):
    def list_activities(self, before: int | None, per_page: int) -> list[dict[str, Any]]:
        """Actividades que empiezan antes de ``before`` (epoch), de la más reciente
        a la más antigua."""
        ...

    def get_activity(self, activity_id: str) -> dict[str, Any]: ...

    def get_streams(self, activity_id: str) -> dict[str, Any]:
        """Streams indexados por tipo (``key_by_type=true``)."""
        ...

    def get_laps(self, activity_id: str) -> list[dict[str, Any]]: ...


# --------------------------------------------------------------------------- #
# Presupuesto de peticiones
# --------------------------------------------------------------------------- #


def _pair(value: str | None) -> tuple[int, int] | None:
    """``"100,1000"`` → ``(100, 1000)``."""
    if not value:
        return None
    try:
        short, daily = (int(x.strip()) for x in value.split(",")[:2])
    except ValueError:
        return None
    return short, daily


def _quarter(ts: float) -> int:
    return int(ts // 900)


def _day(ts: float) -> int:
    return int(ts // 86400)


class RateBudget:
    """Sigue el consumo de la API según las cabeceras de Strava.

    ``reserve``: peticiones que se dejan sin usar en cada ventana, como margen
    (otra ejecución o la propia web de Strava pueden estar consumiendo).
    """

    def __init__(
        self,
        *,
        sleep: SleepFn = time.sleep,
        wall_clock: Callable[[], float] = time.time,
        reserve: int = 3,
    ) -> None:
        self._sleep = sleep
        self._now = wall_clock
        self.reserve = reserve
        self.limit_15: int | None = None
        self.limit_day: int | None = None
        self.usage_15 = 0
        self.usage_day = 0
        self._seen_at: float | None = None
        self.waited_s = 0.0

    def update(self, headers: Any) -> None:
        limit = _pair(headers.get("X-ReadRateLimit-Limit")) or _pair(headers.get("X-RateLimit-Limit"))
        usage = _pair(headers.get("X-ReadRateLimit-Usage")) or _pair(headers.get("X-RateLimit-Usage"))
        if limit is None or usage is None:
            return
        self.limit_15, self.limit_day = limit
        self.usage_15, self.usage_day = usage
        self._seen_at = self._now()

    def _roll_windows(self) -> None:
        """Si ha pasado el cuarto de hora (o el día) desde la última cabecera, se reinicia."""
        if self._seen_at is None:
            return
        now = self._now()
        if _day(now) != _day(self._seen_at):
            self.usage_15 = self.usage_day = 0
        elif _quarter(now) != _quarter(self._seen_at):
            self.usage_15 = 0

    def seconds_to_next_window(self) -> float:
        now = self._now()
        return (_quarter(now) + 1) * 900 - now

    def seconds_to_midnight_utc(self) -> float:
        now = datetime.fromtimestamp(self._now(), UTC)
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return (midnight - now).total_seconds()

    def day_exhausted(self) -> bool:
        self._roll_windows()
        return self.limit_day is not None and self.usage_day >= self.limit_day - self.reserve

    def before_request(self) -> None:
        if self.day_exhausted():
            raise DailyLimitError(
                f"presupuesto diario de Strava agotado ({self.usage_day}/{self.limit_day}); "
                f"se reinicia en {format_duration(self.seconds_to_midnight_utc())} (medianoche UTC)",
                retry_after=self.seconds_to_midnight_utc(),
            )
        if self.limit_15 is not None and self.usage_15 >= self.limit_15 - self.reserve:
            wait = self.seconds_to_next_window() + 5.0
            log.info(
                "Presupuesto de 15 min de Strava agotado (%d/%d): espera de %s hasta la "
                "siguiente ventana",
                self.usage_15,
                self.limit_15,
                format_duration(wait),
            )
            self._sleep(wait)
            self.waited_s += wait
            self.usage_15 = 0
            self._seen_at = self._now()

    def retry_after_429(self) -> float:
        if self.day_exhausted():
            return self.seconds_to_midnight_utc()
        return self.seconds_to_next_window() + 5.0


# --------------------------------------------------------------------------- #
# Cliente
# --------------------------------------------------------------------------- #


class TokenSource(Protocol):
    def access_token(self, *, force: bool = False) -> str: ...


def _http_error(resp: requests.Response, what: str, budget: RateBudget) -> Exception:
    """Traduce una respuesta fallida (sin incluir el cuerpo: puede llevar datos)."""
    status = resp.status_code
    msg = f"{what}: HTTP {status}"
    if status == 429:
        if budget.day_exhausted():
            return DailyLimitError(msg, retry_after=budget.seconds_to_midnight_utc())
        return RateLimitedError(msg, retry_after=budget.retry_after_429())
    if 500 <= status < 600:
        return ServerError(msg)
    if status == 401:
        return AuthRequiredError(msg)
    if status == 403:
        return AuthRequiredError(f"{msg} (falta el permiso activity:read_all: repite `auth`)")
    if status == 404:
        return NotAvailableError(msg)
    return SourceError(msg)


class StravaApiSource:
    """``StravaSource`` sobre ``requests``."""

    def __init__(
        self,
        tokens: TokenSource,
        *,
        session: requests.Session,
        budget: RateBudget,
        base_url: str = BASE_URL,
    ) -> None:
        self._tokens = tokens
        self._session = session
        self.budget = budget
        self._base_url = base_url.rstrip("/")

    def _get(self, path: str, *, params: dict[str, str] | None = None, what: str) -> Any:
        for attempt in range(2):
            self.budget.before_request()
            headers = {
                "Accept": "application/json",
                "Authorization": f"Bearer {self._tokens.access_token(force=attempt > 0)}",
            }
            try:
                resp = self._session.get(
                    self._base_url + path, headers=headers, params=params, timeout=TIMEOUT_S
                )
            except (requests.ConnectionError, requests.Timeout) as e:
                raise ServerError(f"{what}: error de red ({type(e).__name__})") from e
            self.budget.update(resp.headers)
            if resp.status_code == 401 and attempt == 0:
                log.info("Token rechazado (401); renovándolo")
                continue
            if not resp.ok:
                raise _http_error(resp, what, self.budget)
            try:
                return resp.json()
            except ValueError as e:
                raise SourceError(f"{what}: la respuesta no es JSON") from e
        raise AssertionError("inalcanzable")

    @staticmethod
    def _check_id(activity_id: str) -> None:
        if not activity_id.isdecimal():
            raise SourceError(f"activity_id no válido: {activity_id!r}")

    def list_activities(self, before: int | None, per_page: int) -> list[dict[str, Any]]:
        params = {"per_page": str(per_page), "page": "1"}
        if before is not None:
            params["before"] = str(before)
        data = self._get("/athlete/activities", params=params, what="listado")
        if not isinstance(data, list):
            raise SourceError(f"Respuesta inesperada del listado: {type(data).__name__}")
        return data

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        self._check_id(activity_id)
        data = self._get(
            f"/activities/{activity_id}",
            params={"include_all_efforts": "false"},
            what=f"detalle {activity_id}",
        )
        if not isinstance(data, dict):
            raise SourceError("Respuesta inesperada del detalle de actividad")
        return data

    def get_streams(self, activity_id: str) -> dict[str, Any]:
        self._check_id(activity_id)
        data = self._get(
            f"/activities/{activity_id}/streams",
            params={"keys": STREAM_KEYS, "key_by_type": "true"},
            what=f"streams {activity_id}",
        )
        if isinstance(data, list):  # sin key_by_type, o versiones antiguas
            data = {s.get("type"): s for s in data if isinstance(s, dict) and s.get("type")}
        if not isinstance(data, dict) or not data:
            raise NotAvailableError(f"streams {activity_id}: vacío")
        return data

    def get_laps(self, activity_id: str) -> list[dict[str, Any]]:
        self._check_id(activity_id)
        data = self._get(f"/activities/{activity_id}/laps", what=f"vueltas {activity_id}")
        if not isinstance(data, list):
            raise SourceError("Respuesta inesperada de las vueltas")
        return data


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session
