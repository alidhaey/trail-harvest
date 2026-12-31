"""Base común de una ejecución de ``sync`` (F-006).

Lo que comparten todos los recolectores vive aquí: lock, migraciones,
``sync_runs``, ritmo adaptativo persistido, ``RetryingCaller``, clasificación
de la parada, códigos de salida, dry-run, descarga de la cola, estimación y
resumen. Cada recolector hereda de :class:`Collector` y solo aporta:

- su listado (``listing_phase`` y ``dry_listing``): qué es nuevo y cómo se
  registra en la BD;
- la descarga de un elemento de la cola (``download``) y, si quiere,
  ``before_item``/``after_done``;
- sus textos (servicio, ayuda de autenticación, informe del dry-run) y su
  estimación por elemento.

Un recolector sin cola en dos fases (el listado ya trae el dato entero, como
las partidas de ajedrez) puede hacerlo todo en ``listing_phase`` y redefinir
``download_phase`` y ``remaining``.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Protocol, TypeVar

from . import db
from .fsutil import RunLock, make_private_dir
from .pacing import (
    DEFAULT_RATE_LIMIT_POLICY,
    DEFAULT_SERVER_POLICY,
    Pacer,
    RetriesExhaustedError,
    RetryingCaller,
    RetryPolicy,
    SleepFn,
    TransientError,
    format_duration,
)

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ITEMS_FAILED = 1  # terminó, pero algún elemento falló (se reintentará)
EXIT_USAGE = 2
EXIT_AUTH = 3  # hay que autenticarse de nuevo
EXIT_LOCKED = 4  # ya hay otra ejecución en curso
EXIT_TEMPFAIL = 75  # rate limit / servicio caído: reintentar más tarde (EX_TEMPFAIL)
EXIT_INTERRUPTED = 130

STATE_BACKFILL_COMPLETE = "backfill_complete"
STATE_PACE_FACTOR = "pace_factor"
STATE_PACE_STREAK = "pace_success_streak"

Clock = Callable[[], float]
SourceFactory = Callable[[], Any]
E = TypeVar("E", bound=Enum)


class RunOptions(Protocol):
    """Lo que el runner necesita de las ``SyncOptions`` de cada recolector."""

    @property
    def data_dir(self) -> Path: ...
    @property
    def dry_run(self) -> bool: ...
    @property
    def limit(self) -> int | None: ...
    @property
    def since(self) -> date | None: ...
    @property
    def until(self) -> date | None: ...
    @property
    def full(self) -> bool: ...
    @property
    def min_delay(self) -> float: ...
    @property
    def max_delay(self) -> float: ...
    @property
    def batch_size(self) -> int: ...
    @property
    def batch_pause_min(self) -> float: ...
    @property
    def batch_pause_max(self) -> float: ...
    @property
    def max_cooldowns(self) -> int: ...
    @property
    def max_attempts(self) -> int: ...
    @property
    def request_delay_min(self) -> float: ...
    @property
    def request_delay_max(self) -> float: ...
    @property
    def cooldown_min(self) -> float: ...
    @property
    def cooldown_max(self) -> float: ...
    @property
    def max_pace_factor(self) -> float: ...
    @property
    def speedup_after(self) -> int: ...

    def args_for_log(self) -> dict[str, Any]: ...


@dataclass
class RunResult:
    mode: str
    found: int = 0  # elementos nuevos descubiertos en el listado
    pending: int = 0  # cola de descarga al empezar la fase de descarga
    downloaded: int = 0
    failed: int = 0
    remaining: int = 0  # cola que queda al terminar
    stopped_reason: str | None = None
    exit_code: int = 0
    elapsed_s: float = 0.0
    estimated_remaining_s: float | None = None
    rate_limits: int = 0  # bloqueos (429) recibidos en esta ejecución
    cooldowns: int = 0  # enfriamientos hechos en esta ejecución
    pace_factor: float = 1.0  # factor de ritmo al terminar
    would_sync: list[Any] = field(default_factory=list)  # solo dry-run: lo que se descargaría


class Downloaded(Protocol):
    """Resultado de descargar un elemento de la cola."""

    @property
    def rel_dir(self) -> str: ...
    @property
    def files(self) -> list[db.FileRecord]: ...


class Collector(ABC):
    """Un recolector concreto. Una instancia por ejecución."""

    source: ClassVar[str]  # valor de la columna ``source``: 'garmin', 'strava'…
    service: ClassVar[str]  # nombre para los mensajes: 'Garmin', 'Strava'…
    lock_filename: ClassVar[str] = ".lock"
    auth_error: ClassVar[type[BaseException]]
    source_error: ClassVar[type[BaseException]]
    extra_policies: ClassVar[dict[str, RetryPolicy]] = {}
    # Textos de la fase de descarga
    queue_label: ClassVar[str] = "Pendientes en cola"
    pending_label: ClassVar[str] = "pendientes"
    # False en los recolectores sin cola de descarga (ajedrez): el resumen no
    # muestra «Descargadas» ni «Quedan en cola».
    has_queue: ClassVar[bool] = True

    def __init__(self, options: Any) -> None:
        self.options = options

    # ---- obligatorio ----------------------------------------------------- #

    @abstractmethod
    def new_result(self, mode: str) -> RunResult: ...

    @abstractmethod
    def auth_message(self, exc: BaseException) -> str:
        """Mensaje de error cuando no hay sesión o autorización válida."""

    @abstractmethod
    def dry_listing(
        self, conn: sqlite3.Connection | None, source: Any, caller: RetryingCaller, result: RunResult
    ) -> None:
        """Lista sin escribir nada; rellena ``result.found`` y ``result.would_sync``."""

    @abstractmethod
    def listing_phase(
        self, conn: sqlite3.Connection, source: Any, caller: RetryingCaller, result: RunResult
    ) -> None:
        """Lista y registra en la BD lo nuevo; rellena ``result.found``."""

    @abstractmethod
    def download(self, source: Any, caller: RetryingCaller, row: sqlite3.Row) -> Downloaded:
        """Descarga un elemento de la cola. Si falla por sí mismo, lanza una excepción."""

    @abstractmethod
    def report_dry_run(self, result: RunResult, queued: list[sqlite3.Row]) -> None: ...

    @abstractmethod
    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        """Segundos estimados por elemento (sin las pausas de lote)."""

    # ---- opcional -------------------------------------------------------- #

    def before_item(
        self, conn: sqlite3.Connection, row: sqlite3.Row, result: RunResult, label: str
    ) -> bool:
        """``True`` si el elemento ya no hay que descargarlo (y se ha resuelto aquí)."""
        return False

    def after_done(self, conn: sqlite3.Connection, row: sqlite3.Row, outcome: Any) -> str:
        """Tras ``mark_done``. Devuelve un sufijo para la línea de log."""
        return ""

    def summary_counts(self, result: RunResult) -> list[str]:
        return [f"Pendientes         : {result.pending}"]

    def estimate_hint(self, result: RunResult) -> str:
        limit = self.options.limit
        if limit:
            runs = -(-result.remaining // limit)
            return f" (≈{runs} ejecuciones más con --limit {limit})"
        return ""

    def remaining(self, conn: sqlite3.Connection) -> int:
        return db.queue_count(conn, self.source, **self._queue_filter())

    def queued(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return db.queue(conn, self.source, **self._queue_filter())

    # ---- ritmo ------------------------------------------------------------ #

    def make_caller(self, sleep: SleepFn, rng: random.Random) -> RetryingCaller:
        o = self.options
        pacer = Pacer(
            request_delay=(o.request_delay_min, o.request_delay_max),
            item_delay=(o.min_delay, o.max_delay),
            batch_pause_range=(o.batch_pause_min, o.batch_pause_max),
            sleep=sleep,
            rng=rng,
            max_factor=o.max_pace_factor,
            speedup_after=o.speedup_after,
            service=self.service,
        )
        policies = {
            "rate_limited": DEFAULT_RATE_LIMIT_POLICY,
            "server_error": DEFAULT_SERVER_POLICY,
            **self.extra_policies,
        }
        return RetryingCaller(
            pacer=pacer,
            policies=policies,
            max_cooldowns=o.max_cooldowns,
            cooldown_range=(o.cooldown_min, o.cooldown_max),
        )

    def load_pace(self, conn: sqlite3.Connection, pacer: Pacer) -> None:
        """Retoma el ritmo de la ejecución anterior (si hubo bloqueos recientes)."""
        try:
            factor = float(db.get_state(conn, self.source, STATE_PACE_FACTOR) or 1.0)
            streak = int(db.get_state(conn, self.source, STATE_PACE_STREAK) or 0)
        except ValueError:
            return
        pacer.factor = min(max(1.0, factor), pacer.max_factor)
        pacer.success_streak = max(0, streak)
        if pacer.factor > 1:
            log.info(
                "Ritmo reducido por bloqueos recientes de %s: pausas ×%g "
                "(se recupera tras %d descargas seguidas sin bloqueos)",
                self.service,
                pacer.factor,
                pacer.speedup_after,
            )

    def save_pace(self, conn: sqlite3.Connection, pacer: Pacer) -> None:
        with conn:
            db.set_state(conn, self.source, STATE_PACE_FACTOR, f"{pacer.factor:g}")
            db.set_state(conn, self.source, STATE_PACE_STREAK, str(pacer.success_streak))

    # ---- fase de descarga ------------------------------------------------- #

    def download_phase(
        self,
        conn: sqlite3.Connection,
        source: Any,
        caller: RetryingCaller,
        result: RunResult,
        clock: Clock,
    ) -> float | None:
        """Descarga la cola. Devuelve el tiempo medio medido por elemento (sin
        contar pausas de lote), o ``None`` si no se descargó nada."""
        o = self.options
        q = self._queue_filter()
        result.pending = db.queue_count(conn, self.source, **q)
        if o.limit == 0:
            log.info("--limit 0: solo listado. %s: %d", self.queue_label, result.pending)
            return None
        rows = db.queue(conn, self.source, limit=o.limit, **q)
        if not rows:
            log.info("Nada que descargar.")
            return None
        total = len(rows)
        log.info("Descargando %d de %d %s...", total, result.pending, self.pending_label)

        pacer = caller.pacer
        phase_start = clock()
        batch_paused_before = pacer.batch_paused_total
        processed = 0
        for i, row in enumerate(rows, start=1):
            item_id = row["activity_id"]
            label = describe(item_id, row["start_time_local"], row["activity_type"], row["name"])
            if self.before_item(conn, row, result, f"[{i}/{total}] {label}"):
                continue
            if processed:
                if processed % o.batch_size == 0:
                    pacer.batch_pause()
                else:
                    pacer.between_items()
            log.info("[%d/%d] %s", i, total, label)
            try:
                outcome = self.download(source, caller, row)
            except (RetriesExhaustedError, self.auth_error, TransientError, OSError):
                # Parar: no es culpa de este elemento (o el disco falla).
                # Su estado no cambia y se reintentará en la próxima ejecución.
                raise
            except Exception as e:  # noqa: BLE001 - fallo de un elemento: registrar y seguir
                db.mark_error(conn, self.source, item_id, f"{type(e).__name__}: {e}")
                result.failed += 1
                processed += 1
                log.warning("  ✗ error: %s", e)
                continue
            db.mark_done(conn, self.source, item_id, local_path=outcome.rel_dir, files=outcome.files)
            suffix = self.after_done(conn, row, outcome)
            result.downloaded += 1
            processed += 1
            pacer.record_success()
            ok = [f.format for f in outcome.files if f.status == "done" and f.format != "summary"]
            missing = [f.format for f in outcome.files if f.status == "unavailable"]
            log.info(
                "  ✓ %s%s%s",
                ", ".join(ok) or "solo resumen",
                f" (no disponible: {', '.join(missing)})" if missing else "",
                suffix,
            )

        active = clock() - phase_start - (pacer.batch_paused_total - batch_paused_before)
        return active / processed if processed else None

    # ---- clasificación de la parada ---------------------------------------- #

    def classify(self, exc: BaseException, result: RunResult) -> None:
        """Traduce la excepción que paró la ejecución a ``stopped_reason`` + exit code."""
        if isinstance(exc, KeyboardInterrupt):
            result.stopped_reason, result.exit_code = "interrupted", EXIT_INTERRUPTED
            log.warning("Interrumpido. El progreso está guardado; la próxima ejecución continúa.")
        elif isinstance(exc, self.auth_error):
            result.stopped_reason, result.exit_code = "auth_required", EXIT_AUTH
            log.error("%s", self.auth_message(exc))
        elif isinstance(exc, RetriesExhaustedError):
            result.stopped_reason, result.exit_code = exc.category, EXIT_TEMPFAIL
            if exc.category == "daily_limit":
                # Presupuesto agotado: no es un error, se sigue otro día.
                log.warning("%s. Progreso guardado; la próxima ejecución continúa.", exc.last)
            else:
                log.error(
                    "%s sigue respondiendo con error (%s) tras %d intentos. Progreso "
                    "guardado; vuelve a intentarlo más tarde.",
                    self.service,
                    exc.last,
                    exc.attempts,
                )
        elif isinstance(exc, TransientError):
            # Fuera del RetryingCaller (p. ej. durante el login): no se reintenta.
            result.stopped_reason, result.exit_code = exc.category, EXIT_TEMPFAIL
            log.error("%s no está disponible ahora (%s). Inténtalo más tarde.", self.service, exc)
        elif isinstance(exc, self.source_error):
            result.stopped_reason, result.exit_code = "source_error", EXIT_ITEMS_FAILED
            log.error("Error de %s: %s", self.service, exc)
        elif isinstance(exc, Exception):
            result.stopped_reason, result.exit_code = f"crash: {type(exc).__name__}", EXIT_ITEMS_FAILED
            log.exception("Error inesperado: %s", exc)
        else:
            raise exc

    # ---- estimación y resumen --------------------------------------------- #

    def estimate(self, remaining: int, pacer: Pacer, measured: float | None) -> float:
        if remaining <= 0:
            return 0.0
        per_item = self.per_item_estimate(pacer, measured)
        batches = (remaining - 1) // max(1, self.options.batch_size)
        return remaining * per_item + batches * pacer.mean_batch_pause()

    def report_summary(self, result: RunResult) -> None:
        log.info("")
        log.info("── Resumen (%s) ─────────────────────────", result.mode)
        log.info("Nuevas encontradas : %d", result.found)
        for line in self.summary_counts(result):
            log.info("%s", line)
        if result.mode == "sync":
            if self.has_queue:
                log.info("Descargadas        : %d", result.downloaded)
            log.info("Fallidas           : %d", result.failed)
            if self.has_queue:
                log.info("Quedan en cola     : %d", result.remaining)
        log.info("Tiempo total       : %s", format_duration(result.elapsed_s))
        if result.rate_limits or result.pace_factor > 1:
            log.info(
                "%-19s: %d (enfriamientos: %d) · ritmo actual: pausas ×%g",
                f"Bloqueos de {self.service}",
                result.rate_limits,
                result.cooldowns,
                result.pace_factor,
            )
        if self.has_queue and result.remaining and result.estimated_remaining_s is not None:
            log.info(
                "Estimación restante: ~%s de descarga%s",
                format_duration(result.estimated_remaining_s),
                self.estimate_hint(result),
            )
        if result.stopped_reason:
            log.info("Parada             : %s (código %d)", result.stopped_reason, result.exit_code)

    # ---- interno ----------------------------------------------------------- #

    def _queue_filter(self) -> dict[str, Any]:
        o = self.options
        return {"max_attempts": o.max_attempts, "since": o.since, "until": o.until}


# --------------------------------------------------------------------------- #
# Ejecución
# --------------------------------------------------------------------------- #


def run(
    collector: Collector,
    source_factory: SourceFactory,
    *,
    sleep: SleepFn = time.sleep,
    rng: random.Random | None = None,
    clock: Clock = time.monotonic,
) -> RunResult:
    """Ejecuta un ``sync`` (o ``--dry-run``) y devuelve el resultado.

    Puede lanzar ``AlreadyRunningError`` si el data-dir está bloqueado y
    ``SchemaTooNewError`` si la BD es de una versión más nueva.
    """
    caller = collector.make_caller(sleep, rng or random.Random())
    if collector.options.dry_run:
        return _run_dry(collector, source_factory, caller, clock)
    return _run_real(collector, source_factory, caller, clock)


def _run_dry(
    collector: Collector, source_factory: SourceFactory, caller: RetryingCaller, clock: Clock
) -> RunResult:
    options = collector.options
    started = clock()
    result = collector.new_result("dry-run")
    conn: sqlite3.Connection | None = None
    path = db.db_path(options.data_dir)
    if path.exists():
        conn = db.connect(path, readonly=True)
        version = db.get_schema_version(conn)
        if version > db.SCHEMA_VERSION:
            conn.close()
            raise db.SchemaTooNewError(
                f"BD en versión {version}; este código conoce hasta la {db.SCHEMA_VERSION}"
            )
        if version == 0:  # BD vacía: como si no existiera
            conn.close()
            conn = None
        else:
            collector.load_pace(conn, caller.pacer)  # solo lectura: no se guarda nada

    queued: list[sqlite3.Row] = []
    try:
        source = source_factory()
        collector.dry_listing(conn, source, caller, result)
        if conn is not None:
            queued = collector.queued(conn)
    except BaseException as e:  # noqa: BLE001 - se clasifica en classify
        collector.classify(e, result)
    finally:
        if conn is not None:
            conn.close()

    result.pending = len(result.would_sync) + len(queued)
    result.remaining = result.pending
    _fill_pace(result, caller)
    result.elapsed_s = clock() - started
    result.estimated_remaining_s = collector.estimate(result.pending, caller.pacer, None)
    if not result.stopped_reason:
        collector.report_dry_run(result, queued)
    return result


def _run_real(
    collector: Collector, source_factory: SourceFactory, caller: RetryingCaller, clock: Clock
) -> RunResult:
    options = collector.options
    started = clock()
    make_private_dir(options.data_dir)
    result = collector.new_result("sync")

    with RunLock(options.data_dir / collector.lock_filename):
        conn = db.connect(db.db_path(options.data_dir))
        try:
            db.migrate(conn)
            run_id = db.start_run(conn, collector.source, "sync", options.args_for_log())
            collector.load_pace(conn, caller.pacer)
            # Cada cambio de ritmo se guarda al momento: aunque el proceso muera,
            # la siguiente ejecución no arranca a toda velocidad contra un bloqueo.
            caller.pacer.on_change = lambda p: collector.save_pace(conn, p)
            measured: float | None = None
            try:
                source = source_factory()
                collector.listing_phase(conn, source, caller, result)
                measured = collector.download_phase(conn, source, caller, result, clock)
            except BaseException as e:  # noqa: BLE001 - se clasifica en classify
                collector.classify(e, result)
            else:
                result.exit_code = EXIT_ITEMS_FAILED if result.failed else EXIT_OK

            result.remaining = collector.remaining(conn)
            caller.pacer.on_change = None
            collector.save_pace(conn, caller.pacer)  # incluye la racha sin bloqueos
            _fill_pace(result, caller)
            result.elapsed_s = clock() - started
            result.estimated_remaining_s = collector.estimate(result.remaining, caller.pacer, measured)
            db.finish_run(
                conn,
                run_id,
                found=result.found,
                downloaded=result.downloaded,
                failed=result.failed,
                pending_remaining=result.remaining,
                stopped_reason=result.stopped_reason,
                exit_code=result.exit_code,
            )
        finally:
            conn.close()
    return result


def _fill_pace(result: RunResult, caller: RetryingCaller) -> None:
    result.rate_limits = caller.pacer.rate_limits
    result.cooldowns = caller.cooldowns_total
    result.pace_factor = caller.pacer.factor


# --------------------------------------------------------------------------- #
# Utilidades para los recolectores
# --------------------------------------------------------------------------- #


def describe(item_id: str, start_local: str | None, item_type: str | None, name: str | None) -> str:
    """Línea de log de un elemento: ``id  AAAA-MM-DD HH:MM  tipo  nombre``."""
    when = (start_local or "????-??-??T??:??")[:16].replace("T", " ")
    return f"{item_id}  {when}  {item_type or '-':<18} {name or ''}".rstrip()


def log_queued(queued: list[sqlite3.Row]) -> None:
    """Dry-run: lista lo que quedó en cola de ejecuciones anteriores."""
    if not queued:
        return
    log.info("Pendientes de ejecuciones anteriores (pending/error): %d", len(queued))
    for row in queued:
        extra = f"  [error x{row['attempts']}]" if row["status"] == "error" else ""
        log.info(
            "  %s%s",
            describe(row["activity_id"], row["start_time_local"], row["activity_type"], row["name"]),
            extra,
        )


def parse_formats(values: Iterable[str], enum: type[E]) -> tuple[E, ...]:
    """``["original,gpx", "json"]`` → ``(ORIGINAL, GPX, JSON)`` sin duplicados.

    ``ValueError`` si algún valor no es válido o no queda ninguno.
    """
    out: list[E] = []
    for value in values:
        for part in value.split(","):
            part = part.strip().lower()
            if not part:
                continue
            fmt = enum(part)
            if fmt not in out:
                out.append(fmt)
    if not out:
        raise ValueError("--formats vacío")
    return tuple(out)


def counts_text(source: str, found: int, downloaded: int, failed: int, failed_types: str = "") -> str:
    """Novedades de una ejecución, para los resúmenes de ``sync --all``, ``status`` y las notificaciones.

    En ``garmin-health`` se cuentan días, y a un día «fallido» solo le falta
    algún tipo: el resto está guardado (B-012).
    """
    if source != "garmin-health":
        text = f"{found} nuevas, {downloaded} descargadas"
        return text + (f", {failed} fallidas" if failed else "")

    def days(n: int, adjective: str) -> str:
        return f"{n} día {adjective}" if n == 1 else f"{n} días {adjective}s"

    text = days(found, "nuevo")
    if downloaded > found:
        text += f", {downloaded - found} actualizados" if downloaded - found > 1 else ", 1 actualizado"
    if failed:
        text += f", {days(failed, 'incompleto')}" + (f" (falta: {failed_types})" if failed_types else "")
    return text
