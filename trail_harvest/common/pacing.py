"""Ritmo de peticiones y reintentos con backoff.

Todo lo que espera recibe ``sleep`` y ``rng`` inyectables para que los tests
sean deterministas e instantáneos.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

T = TypeVar("T")

log = logging.getLogger(__name__)

SleepFn = Callable[[float], None]


class TransientError(Exception):
    """Error que puede desaparecer esperando (429, 5xx, red).

    ``category`` decide qué política de reintentos aplica y aparece como
    ``stopped_reason`` si los reintentos se agotan.
    """

    category: str = "server_error"

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class RetriesExhaustedError(Exception):
    """Se agotaron los reintentos; hay que guardar el progreso y parar."""

    def __init__(self, category: str, last: TransientError, attempts: int) -> None:
        super().__init__(f"{category}: {last} (tras {attempts} intentos)")
        self.category = category
        self.last = last
        self.attempts = attempts


@dataclass(frozen=True)
class RetryPolicy:
    """Backoff exponencial con jitter: ``base * 2**n`` acotado a ``max_delay``,
    multiplicado por un factor aleatorio entre 0.5 y 1."""

    max_retries: int
    base_delay: float
    max_delay: float

    def delay(self, attempt: int, rng: random.Random) -> float:
        raw = min(self.max_delay, self.base_delay * (2**attempt))
        return raw * rng.uniform(0.5, 1.0)


# Ante un 429 conviene esperar mucho: Garmin bloquea por ventanas de minutos.
DEFAULT_RATE_LIMIT_POLICY = RetryPolicy(max_retries=4, base_delay=60.0, max_delay=900.0)
DEFAULT_SERVER_POLICY = RetryPolicy(max_retries=4, base_delay=10.0, max_delay=300.0)


@dataclass
class Pacer:
    """Pausas aleatorias para comportarse como una persona usando la web.

    - ``before_request``: antes de *cada* llamada a la API.
    - ``between_items``: entre una actividad y la siguiente.
    - ``batch_pause``: pausa larga tras cada lote.
    """

    request_delay: tuple[float, float] = (2.0, 5.0)
    item_delay: tuple[float, float] = (8.0, 25.0)
    batch_pause_range: tuple[float, float] = (300.0, 900.0)
    sleep: SleepFn = time.sleep
    rng: random.Random = field(default_factory=random.Random)
    requests_made: int = 0
    batch_paused_total: float = 0.0

    def _pause(self, bounds: tuple[float, float]) -> float:
        low, high = bounds
        seconds = self.rng.uniform(low, high) if high > low else low
        if seconds > 0:
            self.sleep(seconds)
        return seconds

    def before_request(self) -> None:
        # La primera petición no espera: no hay nada antes que "espaciar".
        if self.requests_made:
            self._pause(self.request_delay)
        self.requests_made += 1

    def between_items(self) -> float:
        seconds = self._pause(self.item_delay)
        log.debug("Pausa entre actividades: %.1fs", seconds)
        return seconds

    def batch_pause(self) -> float:
        low, high = self.batch_pause_range
        seconds = self.rng.uniform(low, high) if high > low else low
        log.info("Fin de lote: pausa larga de %s", format_duration(seconds))
        if seconds > 0:
            self.sleep(seconds)
        self.batch_paused_total += seconds
        return seconds

    def mean_item_delay(self) -> float:
        return sum(self.item_delay) / 2

    def mean_request_delay(self) -> float:
        return sum(self.request_delay) / 2

    def mean_batch_pause(self) -> float:
        return sum(self.batch_pause_range) / 2


@dataclass
class RetryingCaller:
    """Ejecuta llamadas a la API con pausa previa y reintentos.

    Los ``TransientError`` se reintentan según su categoría; si se agotan los
    reintentos se lanza ``RetriesExhaustedError``. Cualquier otra excepción
    se propaga sin reintentar.
    """

    pacer: Pacer
    policies: dict[str, RetryPolicy] = field(
        default_factory=lambda: {
            "rate_limited": DEFAULT_RATE_LIMIT_POLICY,
            "server_error": DEFAULT_SERVER_POLICY,
        }
    )
    retries_total: int = 0

    def __call__(self, fn: Callable[[], T], what: str = "petición") -> T:
        attempt = 0
        while True:
            self.pacer.before_request()
            try:
                return fn()
            except TransientError as e:
                policy = self.policies.get(e.category, DEFAULT_SERVER_POLICY)
                if attempt >= policy.max_retries:
                    raise RetriesExhaustedError(e.category, e, attempt + 1) from e
                delay = policy.delay(attempt, self.pacer.rng)
                if e.retry_after is not None:
                    if e.retry_after > policy.max_delay:
                        # El servidor pide esperar más de lo razonable para un
                        # proceso de cron: mejor parar y reintentar otro día.
                        raise RetriesExhaustedError(e.category, e, attempt + 1) from e
                    delay = max(delay, e.retry_after)
                attempt += 1
                self.retries_total += 1
                log.warning(
                    "%s: %s (%s). Reintento %d/%d en %s",
                    what,
                    e.category,
                    e,
                    attempt,
                    policy.max_retries,
                    format_duration(delay),
                )
                self.pacer.sleep(delay)


def format_duration(seconds: float) -> str:
    """``3725`` → ``"1h 2m 5s"``."""
    seconds = int(round(max(0.0, seconds)))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"
