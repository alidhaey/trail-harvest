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

    **Ritmo adaptativo.** Todas las pausas se multiplican por ``factor``:
    arranca rápido (×1), ``slow_down()`` lo dobla cuando Garmin limita (hasta
    ``max_factor``) y ``record_success()`` lo reduce a la mitad tras
    ``speedup_after`` descargas seguidas sin bloqueos. ``on_change`` permite
    persistir el factor para que la siguiente ejecución no arranque a toda
    velocidad contra un bloqueo reciente.
    """

    request_delay: tuple[float, float] = (1.0, 3.0)
    item_delay: tuple[float, float] = (2.0, 6.0)
    batch_pause_range: tuple[float, float] = (60.0, 180.0)
    sleep: SleepFn = time.sleep
    rng: random.Random = field(default_factory=random.Random)
    factor: float = 1.0
    max_factor: float = 16.0
    speedup_after: int = 50
    success_streak: int = 0
    rate_limits: int = 0
    on_change: Callable[[Pacer], None] | None = None
    service: str = "Garmin"  # nombre del servicio en los mensajes de log
    requests_made: int = 0
    batch_paused_total: float = 0.0

    def _scaled(self, bounds: tuple[float, float]) -> tuple[float, float]:
        return bounds[0] * self.factor, bounds[1] * self.factor

    def _pause(self, bounds: tuple[float, float]) -> float:
        low, high = self._scaled(bounds)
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
        low, high = self._scaled(self.batch_pause_range)
        seconds = self.rng.uniform(low, high) if high > low else low
        log.info("Fin de lote: pausa larga de %s", format_duration(seconds))
        if seconds > 0:
            self.sleep(seconds)
        self.batch_paused_total += seconds
        return seconds

    # --- ritmo adaptativo ---------------------------------------------------

    def _notify(self) -> None:
        if self.on_change is not None:
            self.on_change(self)

    def slow_down(self, *, new_block: bool = True) -> None:
        """Garmin está limitando: doblar todas las pausas.

        ``new_block=False`` cuando es el mismo bloqueo que sigue (enfriamiento):
        frena, pero no cuenta como un bloqueo más.
        """
        if new_block:
            self.rate_limits += 1
        self.success_streak = 0
        previous = self.factor
        self.factor = min(self.max_factor, self.factor * 2)
        if self.factor != previous:
            log.warning(
                "%s está limitando las peticiones: se reduce el ritmo (pausas ×%g)",
                self.service,
                self.factor,
            )
        self._notify()

    def record_success(self) -> None:
        """Una descarga completa sin bloqueos; tras una racha, acelerar."""
        self.success_streak += 1
        if self.factor > 1 and self.success_streak >= self.speedup_after:
            self.factor = max(1.0, self.factor / 2)
            self.success_streak = 0
            log.info(
                "%d descargas seguidas sin bloqueos: se recupera ritmo (pausas ×%g)",
                self.speedup_after,
                self.factor,
            )
            self._notify()

    def mean_item_delay(self) -> float:
        return sum(self.item_delay) / 2 * self.factor

    def mean_request_delay(self) -> float:
        return sum(self.request_delay) / 2 * self.factor

    def mean_batch_pause(self) -> float:
        return sum(self.batch_pause_range) / 2 * self.factor


@dataclass
class RetryingCaller:
    """Ejecuta llamadas a la API con pausa previa y reintentos.

    Los ``TransientError`` se reintentan según su categoría. Ante un bloqueo
    (``rate_limited``):

    1. el primer 429 de una llamada frena el ritmo (``Pacer.slow_down``);
    2. se reintenta con backoff exponencial;
    3. si se agotan los reintentos y quedan ``max_cooldowns``, se hace un
       *enfriamiento* (pausa larga), se frena otra vez y se vuelve a empezar;
    4. si no quedan, se lanza ``RetriesExhaustedError``.

    El contador de enfriamientos se reinicia con cada llamada que funciona:
    ``max_cooldowns`` son enfriamientos *seguidos* sin avanzar.
    Cualquier otra excepción se propaga sin reintentar.
    """

    pacer: Pacer
    policies: dict[str, RetryPolicy] = field(
        default_factory=lambda: {
            "rate_limited": DEFAULT_RATE_LIMIT_POLICY,
            "server_error": DEFAULT_SERVER_POLICY,
        }
    )
    max_cooldowns: int = 0
    cooldown_range: tuple[float, float] = (1800.0, 3600.0)
    retries_total: int = 0
    cooldowns_total: int = 0
    _cooldowns_in_a_row: int = 0

    def __call__(self, fn: Callable[[], T], what: str = "petición") -> T:
        attempt = 0
        slowed = False  # una llamada frena una vez por el 1.er 429 (+1 por enfriamiento)
        while True:
            self.pacer.before_request()
            try:
                result = fn()
            except TransientError as e:
                policy = self.policies.get(e.category, DEFAULT_SERVER_POLICY)
                limited = e.category == "rate_limited"
                if limited and not slowed:
                    self.pacer.slow_down()
                    slowed = True
                too_long = e.retry_after is not None and e.retry_after > policy.max_delay
                if attempt >= policy.max_retries or too_long:
                    if limited and self._can_cool_down(e):
                        self._cool_down(e, what)
                        attempt = 0
                        continue
                    raise RetriesExhaustedError(e.category, e, attempt + 1) from e
                delay = policy.delay(attempt, self.pacer.rng)
                if e.retry_after is not None:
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
            else:
                self._cooldowns_in_a_row = 0
                return result

    def _can_cool_down(self, e: TransientError) -> bool:
        if self._cooldowns_in_a_row >= self.max_cooldowns:
            return False
        # Si el servidor pide esperar más que un enfriamiento, mejor parar.
        return e.retry_after is None or e.retry_after <= self.cooldown_range[1]

    def _cool_down(self, e: TransientError, what: str) -> None:
        self._cooldowns_in_a_row += 1
        self.cooldowns_total += 1
        wait = max(self.pacer.rng.uniform(*self.cooldown_range), e.retry_after or 0.0)
        self.pacer.slow_down(new_block=False)
        log.warning(
            "%s: %s sigue bloqueando. Enfriamiento %d/%d: pausa de %s y se "
            "continúa más despacio (pausas ×%g)",
            what,
            self.pacer.service,
            self._cooldowns_in_a_row,
            self.max_cooldowns,
            format_duration(wait),
            self.pacer.factor,
        )
        self.pacer.sleep(wait)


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
