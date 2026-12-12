"""Orquestación de una ejecución de ``sync``.

Fases:
1. **Listado**: descubre actividades nuevas y las registra como ``pending``.
   - Incremental: para en la primera conocida; commit único al final (si se
     corta a medias no queda un hueco que la parada incremental saltaría).
   - ``--full``: recorre todo; commit por página y guarda el offset en
     ``sync_state`` para continuar en la siguiente ejecución.
2. **Descarga**: vacía la cola (``pending`` + ``error`` reintentables) hasta
   ``--limit``, con pausas entre actividades y entre lotes.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from ...common import db
from ...common.fsutil import RunLock
from ...common.pacing import (
    Pacer,
    RetriesExhaustedError,
    RetryingCaller,
    SleepFn,
    TransientError,
    format_duration,
)
from .client import AuthRequiredError, GarminSource, SourceError
from .download import download_activity
from .listing import list_new_activities
from .models import SOURCE, Format, RemoteActivity, SyncOptions, SyncResult

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ITEMS_FAILED = 1  # terminó, pero alguna actividad falló (se reintentará)
EXIT_USAGE = 2
EXIT_AUTH = 3  # hay que ejecutar `login`
EXIT_LOCKED = 4  # ya hay otra ejecución en curso
EXIT_TEMPFAIL = 75  # rate limit / Garmin caído: reintentar más tarde (EX_TEMPFAIL)
EXIT_INTERRUPTED = 130

STATE_BACKFILL_OFFSET = "backfill_next_start"
STATE_BACKFILL_COMPLETE = "backfill_complete"
STATE_PACE_FACTOR = "pace_factor"
STATE_PACE_STREAK = "pace_success_streak"

SourceFactory = Callable[[], GarminSource]
Clock = Callable[[], float]


def _make_caller(options: SyncOptions, sleep: SleepFn, rng: random.Random) -> RetryingCaller:
    pacer = Pacer(
        request_delay=(options.request_delay_min, options.request_delay_max),
        item_delay=(options.min_delay, options.max_delay),
        batch_pause_range=(options.batch_pause_min, options.batch_pause_max),
        sleep=sleep,
        rng=rng,
        max_factor=options.max_pace_factor,
        speedup_after=options.speedup_after,
    )
    return RetryingCaller(
        pacer=pacer,
        max_cooldowns=options.max_cooldowns,
        cooldown_range=(options.cooldown_min, options.cooldown_max),
    )


def _load_pace(conn: sqlite3.Connection, pacer: Pacer) -> None:
    """Retoma el ritmo de la ejecución anterior (si hubo bloqueos recientes)."""
    try:
        factor = float(db.get_state(conn, SOURCE, STATE_PACE_FACTOR) or 1.0)
        streak = int(db.get_state(conn, SOURCE, STATE_PACE_STREAK) or 0)
    except ValueError:
        return
    pacer.factor = min(max(1.0, factor), pacer.max_factor)
    pacer.success_streak = max(0, streak)
    if pacer.factor > 1:
        log.info(
            "Ritmo reducido por bloqueos recientes de Garmin: pausas ×%g "
            "(se recupera tras %d descargas seguidas sin bloqueos)",
            pacer.factor,
            pacer.speedup_after,
        )


def _save_pace(conn: sqlite3.Connection, pacer: Pacer) -> None:
    with conn:
        db.set_state(conn, SOURCE, STATE_PACE_FACTOR, f"{pacer.factor:g}")
        db.set_state(conn, SOURCE, STATE_PACE_STREAK, str(pacer.success_streak))


def run_sync(
    options: SyncOptions,
    source_factory: SourceFactory,
    *,
    sleep: SleepFn = time.sleep,
    rng: random.Random | None = None,
    clock: Clock = time.monotonic,
) -> SyncResult:
    """Ejecuta un ``sync`` (o ``--dry-run``) y devuelve el resultado.

    Puede lanzar ``AlreadyRunningError`` si el data-dir está bloqueado.
    """
    rng = rng or random.Random()
    caller = _make_caller(options, sleep, rng)
    if options.dry_run:
        return _run_dry(options, source_factory, caller, clock)
    return _run_real(options, source_factory, caller, clock)


# --------------------------------------------------------------------------- #
# Dry-run: solo lectura
# --------------------------------------------------------------------------- #


def _run_dry(
    options: SyncOptions, source_factory: SourceFactory, caller: RetryingCaller, clock: Clock
) -> SyncResult:
    started = clock()
    result = SyncResult(mode="dry-run")
    conn: sqlite3.Connection | None = None
    path = db.db_path(options.data_dir)
    if path.exists():
        conn = db.connect(path, readonly=True)
        version = db.get_schema_version(conn)
        if version == 0:
            conn.close()
            conn = None
        elif version > db.SCHEMA_VERSION:
            conn.close()
            raise db.SchemaTooNewError(
                f"BD en versión {version}; este código conoce hasta la {db.SCHEMA_VERSION}"
            )
        else:
            _load_pace(conn, caller.pacer)  # solo lectura: no se guarda nada

    def is_known(ids: list[str]) -> set[str]:
        return db.known_ids(conn, SOURCE, ids) if conn is not None else set()

    queued: list[sqlite3.Row] = []
    try:
        source = source_factory()
        listing = list_new_activities(
            source,
            caller,
            is_known=is_known,
            full=options.full,
            page_size=options.page_size,
            since=options.since,
            until=options.until,
        )
        result.found = len(listing.new)
        result.would_sync = listing.new
        if conn is not None:
            queued = db.queue(
                conn,
                SOURCE,
                max_attempts=options.max_attempts,
                since=options.since,
                until=options.until,
            )
    except BaseException as e:  # noqa: BLE001 - se clasifica en _classify
        _classify(e, result)
    finally:
        if conn is not None:
            conn.close()

    result.pending = result.found + len(queued)
    result.remaining = result.pending
    _fill_pace(result, caller)
    result.elapsed_s = clock() - started
    result.estimated_remaining_s = _estimate(result.pending, options, caller.pacer, None)
    _report_dry_run(result, queued, options)
    return result


def _report_dry_run(result: SyncResult, queued: list[sqlite3.Row], options: SyncOptions) -> None:
    if result.stopped_reason:
        return
    log.info("")
    log.info("[dry-run] No se ha descargado ni escrito nada.")
    log.info("Actividades nuevas en Garmin: %d", len(result.would_sync))
    for a in result.would_sync:
        log.info("  %s", _describe(a.activity_id, a.start_time_local, a.activity_type, a.name))
    if queued:
        log.info("Pendientes de ejecuciones anteriores (pending/error): %d", len(queued))
        for row in queued:
            extra = f"  [error x{row['attempts']}]" if row["status"] == "error" else ""
            log.info(
                "  %s%s",
                _describe(row["activity_id"], row["start_time_local"], row["activity_type"], row["name"]),
                extra,
            )
    total = result.pending
    if options.limit is not None and options.limit < total:
        log.info("Se sincronizarían %d (de %d) por --limit %d.", options.limit, total, options.limit)
    else:
        log.info("Se sincronizarían %d actividades.", total)


# --------------------------------------------------------------------------- #
# Sync real
# --------------------------------------------------------------------------- #


def _run_real(
    options: SyncOptions, source_factory: SourceFactory, caller: RetryingCaller, clock: Clock
) -> SyncResult:
    started = clock()
    options.data_dir.mkdir(parents=True, exist_ok=True)
    result = SyncResult(mode="sync")

    with RunLock(options.data_dir / ".lock"):
        conn = db.connect(db.db_path(options.data_dir))
        try:
            db.migrate(conn)
            run_id = db.start_run(conn, SOURCE, "sync", options.args_for_log())
            _load_pace(conn, caller.pacer)
            # Cada cambio de ritmo se guarda al momento: aunque el proceso muera,
            # la siguiente ejecución no arranca a toda velocidad contra un bloqueo.
            caller.pacer.on_change = lambda p: _save_pace(conn, p)
            measured: float | None = None
            try:
                source = source_factory()
                _listing_phase(conn, source, caller, options, result)
                measured = _download_phase(conn, source, caller, options, result, clock)
            except BaseException as e:  # noqa: BLE001 - se clasifica en _classify
                _classify(e, result)
            else:
                result.exit_code = EXIT_ITEMS_FAILED if result.failed else EXIT_OK

            result.remaining = db.queue_count(
                conn,
                SOURCE,
                max_attempts=options.max_attempts,
                since=options.since,
                until=options.until,
            )
            caller.pacer.on_change = None
            _save_pace(conn, caller.pacer)  # incluye la racha sin bloqueos
            _fill_pace(result, caller)
            result.elapsed_s = clock() - started
            result.estimated_remaining_s = _estimate(
                result.remaining, options, caller.pacer, measured
            )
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


def _fill_pace(result: SyncResult, caller: RetryingCaller) -> None:
    result.rate_limits = caller.pacer.rate_limits
    result.cooldowns = caller.cooldowns_total
    result.pace_factor = caller.pacer.factor


def _classify(exc: BaseException, result: SyncResult) -> None:
    """Traduce la excepción que paró la ejecución a ``stopped_reason`` + exit code."""
    if isinstance(exc, KeyboardInterrupt):
        result.stopped_reason, result.exit_code = "interrupted", EXIT_INTERRUPTED
        log.warning("Interrumpido. El progreso está guardado; la próxima ejecución continúa.")
    elif isinstance(exc, AuthRequiredError):
        result.stopped_reason, result.exit_code = "auth_required", EXIT_AUTH
        log.error(
            "No hay una sesión válida de Garmin (%s). Ejecuta uno de estos:\n"
            "  python -m trail_harvest.collectors.garmin api-key   # clave de la Personal API\n"
            "  python -m trail_harvest.collectors.garmin login     # email + contraseña",
            exc,
        )
    elif isinstance(exc, RetriesExhaustedError):
        result.stopped_reason, result.exit_code = exc.category, EXIT_TEMPFAIL
        log.error(
            "Garmin sigue respondiendo con error (%s) tras %d intentos. Progreso "
            "guardado; vuelve a intentarlo más tarde.",
            exc.last,
            exc.attempts,
        )
    elif isinstance(exc, TransientError):
        # Fuera del RetryingCaller (p. ej. durante el login): no se reintenta.
        result.stopped_reason, result.exit_code = exc.category, EXIT_TEMPFAIL
        log.error("Garmin no está disponible ahora (%s). Inténtalo más tarde.", exc)
    elif isinstance(exc, SourceError):
        result.stopped_reason, result.exit_code = "source_error", EXIT_ITEMS_FAILED
        log.error("Error de Garmin: %s", exc)
    elif isinstance(exc, Exception):
        result.stopped_reason, result.exit_code = f"crash: {type(exc).__name__}", EXIT_ITEMS_FAILED
        log.exception("Error inesperado: %s", exc)
    else:
        raise exc


def _listing_phase(
    conn: sqlite3.Connection,
    source: GarminSource,
    caller: RetryingCaller,
    options: SyncOptions,
    result: SyncResult,
) -> None:
    def is_known(ids: list[str]) -> set[str]:
        return db.known_ids(conn, SOURCE, ids)

    common: dict[str, Any] = {
        "is_known": is_known,
        "page_size": options.page_size,
        "since": options.since,
        "until": options.until,
    }
    filtered = options.since is not None or options.until is not None
    log.info("Listando actividades en Garmin%s...", " (histórico completo)" if options.full else "")

    if not options.full:
        listing = list_new_activities(source, caller, full=False, **common)
        with conn:
            result.found = db.insert_pending(conn, [a.to_record() for a in listing.new])
        log.info("Nuevas: %d (%d páginas)", result.found, listing.pages)
        if (
            not filtered
            and db.get_state(conn, SOURCE, STATE_BACKFILL_OFFSET) is not None
            and db.get_state(conn, SOURCE, STATE_BACKFILL_COMPLETE) != "1"
        ):
            log.info("Aviso: hay un backfill a medias; ejecuta con --full para continuarlo.")
        return

    # ---- --full ----
    # result.found se actualiza tras cada commit: si la ejecución se corta,
    # el resumen refleja lo que sí quedó guardado.
    result.found = 0
    saved = None if filtered else db.get_state(conn, SOURCE, STATE_BACKFILL_OFFSET)
    start = 0
    if saved is not None:
        # Primero lo nuevo desde la última vez (commit único, como en incremental)...
        head = list_new_activities(source, caller, full=False, **common)
        with conn:
            result.found += db.insert_pending(conn, [a.to_record() for a in head.new])
        # ...y luego seguimos el backfill donde se quedó. Las actividades nuevas
        # solo desplazan los offsets hacia delante: se releen algunas, nunca se
        # salta ninguna.
        start = int(saved)
        log.info("Continuando el histórico desde la posición %d", start)

    def commit_page(page_new: list[RemoteActivity], next_start: int) -> None:
        with conn:
            inserted = db.insert_pending(conn, [a.to_record() for a in page_new])
            if not filtered:
                db.set_state(conn, SOURCE, STATE_BACKFILL_OFFSET, str(next_start))
                db.set_state(conn, SOURCE, STATE_BACKFILL_COMPLETE, "0")
        result.found += inserted
        log.info("  posición %d: +%d nuevas (total %d)", next_start, inserted, result.found)

    listing = list_new_activities(
        source, caller, full=True, start=start, on_page=commit_page, **common
    )
    if listing.exhausted and not filtered:
        with conn:
            db.set_state(conn, SOURCE, STATE_BACKFILL_OFFSET, None)
            db.set_state(conn, SOURCE, STATE_BACKFILL_COMPLETE, "1")
        log.info("Histórico listado por completo.")
    log.info("Nuevas: %d", result.found)


def _download_phase(
    conn: sqlite3.Connection,
    source: GarminSource,
    caller: RetryingCaller,
    options: SyncOptions,
    result: SyncResult,
    clock: Clock,
) -> float | None:
    """Descarga la cola. Devuelve el tiempo medio medido por actividad (sin
    contar pausas de lote), o ``None`` si no se descargó nada."""
    q = {"max_attempts": options.max_attempts, "since": options.since, "until": options.until}
    result.pending = db.queue_count(conn, SOURCE, **q)
    if options.limit == 0:
        log.info("--limit 0: solo listado. Pendientes en cola: %d", result.pending)
        return None
    rows = db.queue(conn, SOURCE, limit=options.limit, **q)
    if not rows:
        log.info("Nada que descargar.")
        return None
    total = len(rows)
    log.info("Descargando %d de %d pendientes...", total, result.pending)

    pacer = caller.pacer
    phase_start = clock()
    batch_paused_before = pacer.batch_paused_total
    processed = 0
    for i, row in enumerate(rows, start=1):
        if i > 1:
            if (i - 1) % options.batch_size == 0:
                pacer.batch_pause()
            else:
                pacer.between_items()
        activity_id = row["activity_id"]
        log.info(
            "[%d/%d] %s",
            i,
            total,
            _describe(activity_id, row["start_time_local"], row["activity_type"], row["name"]),
        )
        try:
            outcome = download_activity(source, caller, row, options.formats, options.data_dir)
        except (RetriesExhaustedError, AuthRequiredError, TransientError, OSError):
            # Parar: no es culpa de esta actividad (o el disco falla).
            # Su estado no cambia y se reintentará en la próxima ejecución.
            raise
        except Exception as e:  # noqa: BLE001 - fallo de una actividad: registrar y seguir
            db.mark_error(conn, SOURCE, activity_id, f"{type(e).__name__}: {e}")
            result.failed += 1
            processed += 1
            log.warning("  ✗ error: %s", e)
            continue
        db.mark_done(conn, SOURCE, activity_id, local_path=outcome.rel_dir, files=outcome.files)
        result.downloaded += 1
        processed += 1
        pacer.record_success()
        ok = [f.format for f in outcome.files if f.status == "done" and f.format != "summary"]
        missing = [f.format for f in outcome.files if f.status == "unavailable"]
        log.info(
            "  ✓ %s%s",
            ", ".join(ok) or "solo resumen",
            f" (no disponible: {', '.join(missing)})" if missing else "",
        )

    active = clock() - phase_start - (pacer.batch_paused_total - batch_paused_before)
    return active / processed if processed else None


# --------------------------------------------------------------------------- #
# Estimación y resumen
# --------------------------------------------------------------------------- #


def _estimate(
    remaining: int, options: SyncOptions, pacer: Pacer, measured_per_item: float | None
) -> float:
    if remaining <= 0:
        return 0.0
    if measured_per_item and measured_per_item > 0:
        per_item = measured_per_item
    else:
        requests = max(1, len(options.formats))
        per_item = requests * (pacer.mean_request_delay() + 1.0) + pacer.mean_item_delay()
    batches = (remaining - 1) // max(1, options.batch_size)
    return remaining * per_item + batches * pacer.mean_batch_pause()


def _describe(activity_id: str, start_local: str | None, activity_type: str | None, name: str | None) -> str:
    when = (start_local or "????-??-??T??:??")[:16].replace("T", " ")
    return f"{activity_id}  {when}  {activity_type or '-':<18} {name or ''}".rstrip()


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    log.info("")
    log.info("── Resumen (%s) ─────────────────────────", result.mode)
    log.info("Nuevas encontradas : %d", result.found)
    log.info("Pendientes         : %d", result.pending)
    if result.mode == "sync":
        log.info("Descargadas        : %d", result.downloaded)
        log.info("Fallidas           : %d", result.failed)
        log.info("Quedan en cola     : %d", result.remaining)
    log.info("Tiempo total       : %s", format_duration(result.elapsed_s))
    if result.rate_limits or result.pace_factor > 1:
        log.info(
            "Bloqueos de Garmin : %d (enfriamientos: %d) · ritmo actual: pausas ×%g",
            result.rate_limits,
            result.cooldowns,
            result.pace_factor,
        )
    if result.remaining and result.estimated_remaining_s is not None:
        msg = f"Estimación restante: ~{format_duration(result.estimated_remaining_s)} de descarga"
        if options.limit:
            runs = -(-result.remaining // options.limit)
            msg += f" (≈{runs} ejecuciones más con --limit {options.limit})"
        log.info(msg)
    if result.stopped_reason:
        log.info("Parada             : %s (código %d)", result.stopped_reason, result.exit_code)


def formats_from_strings(values: list[str]) -> tuple[Format, ...]:
    """``["original,gpx", "json"]`` → ``(ORIGINAL, GPX, JSON)`` sin duplicados."""
    out: list[Format] = []
    for value in values:
        for part in value.split(","):
            part = part.strip().lower()
            if not part:
                continue
            fmt = Format(part)  # ValueError si no es válido
            if fmt not in out:
                out.append(fmt)
    if not out:
        raise ValueError("--formats vacío")
    return tuple(out)
