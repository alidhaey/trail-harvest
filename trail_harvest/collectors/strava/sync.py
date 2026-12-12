"""Orquestación de una ejecución de ``sync`` de Strava.

Fases (igual que Garmin):
1. **Listado**: descubre actividades nuevas. Cada una se compara con las de
   Garmin ya en la BD: si es la misma, se registra como ``done`` con un
   enlace en ``activity_links`` y no se descarga; si es exclusiva, queda
   ``pending``.
   - Incremental: para en la primera conocida; commit único al final.
   - ``--full``: recorre todo; commit por página y guarda el cursor en
     ``sync_state`` para continuar en la siguiente ejecución.
2. **Descarga**: solo de las exclusivas, hasta ``--limit``.

Nota: la orquestación duplica a propósito la de Garmin; se unificará en
``common`` (F-006).
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from ...common import db
from ...common.fsutil import RunLock
from ...common.pacing import (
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
from .client import AuthRequiredError, SourceError, StravaSource
from .download import download_activity
from .listing import GARMIN, find_garmin_duplicate, list_new_activities
from .models import SOURCE, Format, RemoteActivity, SyncOptions, SyncResult

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ITEMS_FAILED = 1
EXIT_USAGE = 2
EXIT_AUTH = 3  # hay que ejecutar `auth`
EXIT_LOCKED = 4
EXIT_TEMPFAIL = 75  # límite de Strava (15 min o diario) o Strava caído
EXIT_INTERRUPTED = 130

STATE_BACKFILL_BEFORE = "backfill_before"
STATE_BACKFILL_COMPLETE = "backfill_complete"
STATE_PACE_FACTOR = "pace_factor"
STATE_PACE_STREAK = "pace_success_streak"

LOCK_FILENAME = ".lock-strava"
# Lecturas por actividad exclusiva (detalle + streams + vueltas) y ritmo que
# permite el presupuesto de 15 min (100 lecturas, menos el margen).
READS_PER_ACTIVITY = 3
SECONDS_PER_READ = 900 / 97

SourceFactory = Callable[[], StravaSource]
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
        service="Strava",
    )
    return RetryingCaller(
        pacer=pacer,
        policies={
            "rate_limited": DEFAULT_RATE_LIMIT_POLICY,
            "server_error": DEFAULT_SERVER_POLICY,
            # El presupuesto diario no se recupera esperando unos minutos: parar.
            "daily_limit": RetryPolicy(max_retries=0, base_delay=0.0, max_delay=0.0),
        },
        max_cooldowns=options.max_cooldowns,
        cooldown_range=(options.cooldown_min, options.cooldown_max),
    )


def _load_pace(conn: sqlite3.Connection, pacer: Pacer) -> None:
    try:
        factor = float(db.get_state(conn, SOURCE, STATE_PACE_FACTOR) or 1.0)
        streak = int(db.get_state(conn, SOURCE, STATE_PACE_STREAK) or 0)
    except ValueError:
        return
    pacer.factor = min(max(1.0, factor), pacer.max_factor)
    pacer.success_streak = max(0, streak)
    if pacer.factor > 1:
        log.info("Ritmo reducido por bloqueos recientes de Strava: pausas ×%g", pacer.factor)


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
    rng = rng or random.Random()
    caller = _make_caller(options, sleep, rng)
    if options.dry_run:
        return _run_dry(options, source_factory, caller, clock)
    return _run_real(options, source_factory, caller, clock)


def _split(
    conn: sqlite3.Connection | None, activities: list[RemoteActivity]
) -> tuple[list[RemoteActivity], list[tuple[RemoteActivity, str, str]]]:
    """Separa exclusivas de duplicados de Garmin: ``(exclusivas, [(a, garmin_id, método)])``."""
    exclusive: list[RemoteActivity] = []
    linked: list[tuple[RemoteActivity, str, str]] = []
    for a in activities:
        match = find_garmin_duplicate(conn, a) if conn is not None else None
        if match is None:
            exclusive.append(a)
        else:
            linked.append((a, *match))
    return exclusive, linked


def _store(conn: sqlite3.Connection, activities: list[RemoteActivity]) -> tuple[int, int]:
    """Registra actividades nuevas (sin commit). Devuelve ``(nuevas, enlazadas)``."""
    exclusive, linked = _split(conn, activities)
    inserted = db.insert_pending(conn, [a.to_record() for a in exclusive])
    linked_new = db.insert_pending(conn, [a.to_record() for a, _, _ in linked], status="done")
    for a, garmin_id, method in linked:
        db.add_link(conn, SOURCE, a.activity_id, GARMIN, garmin_id, method)
    return inserted + linked_new, len(linked)


# --------------------------------------------------------------------------- #
# Dry-run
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
        if version > db.SCHEMA_VERSION:
            conn.close()
            raise db.SchemaTooNewError(
                f"BD en versión {version}; este código conoce hasta la {db.SCHEMA_VERSION}"
            )
        if version == 0:  # BD vacía: como si no existiera
            conn.close()
            conn = None
        else:
            _load_pace(conn, caller.pacer)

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
            per_page=options.per_page,
            since=options.since,
            until=options.until,
        )
        result.found = len(listing.new)
        result.would_sync, result.would_link = _split(conn, listing.new)
        result.linked = len(result.would_link)
        if conn is not None:
            queued = db.queue(
                conn, SOURCE, max_attempts=options.max_attempts, since=options.since, until=options.until
            )
    except BaseException as e:  # noqa: BLE001
        _classify(e, result)
    finally:
        if conn is not None:
            conn.close()

    result.pending = len(result.would_sync) + len(queued)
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
    log.info(
        "Actividades nuevas en Strava: %d (exclusivas: %d, ya en Garmin: %d)",
        result.found,
        len(result.would_sync),
        result.linked,
    )
    for a in result.would_sync:
        log.info("  %s", _describe(a.activity_id, a.start_time_local, a.activity_type, a.name))
    if result.would_link:
        log.info("Ya en Garmin (se enlazarían, sin descargar): %d", result.linked)
        for a, garmin_id, method in result.would_link:
            log.debug(
                "  %s → garmin %s (%s)",
                _describe(a.activity_id, a.start_time_local, a.activity_type, a.name),
                garmin_id,
                method,
            )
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
        log.info("Se descargarían %d (de %d) por --limit %d.", options.limit, total, options.limit)
    else:
        log.info("Se descargarían %d actividades exclusivas.", total)


# --------------------------------------------------------------------------- #
# Sync real
# --------------------------------------------------------------------------- #


def _run_real(
    options: SyncOptions, source_factory: SourceFactory, caller: RetryingCaller, clock: Clock
) -> SyncResult:
    started = clock()
    options.data_dir.mkdir(parents=True, exist_ok=True)
    result = SyncResult(mode="sync")

    with RunLock(options.data_dir / LOCK_FILENAME):
        conn = db.connect(db.db_path(options.data_dir))
        try:
            db.migrate(conn)
            run_id = db.start_run(conn, SOURCE, "sync", options.args_for_log())
            _load_pace(conn, caller.pacer)
            caller.pacer.on_change = lambda p: _save_pace(conn, p)
            measured: float | None = None
            try:
                source = source_factory()
                _listing_phase(conn, source, caller, options, result)
                measured = _download_phase(conn, source, caller, options, result, clock)
            except BaseException as e:  # noqa: BLE001
                _classify(e, result)
            else:
                result.exit_code = EXIT_ITEMS_FAILED if result.failed else EXIT_OK

            result.remaining = db.queue_count(
                conn, SOURCE, max_attempts=options.max_attempts, since=options.since, until=options.until
            )
            caller.pacer.on_change = None
            _save_pace(conn, caller.pacer)
            _fill_pace(result, caller)
            result.elapsed_s = clock() - started
            result.estimated_remaining_s = _estimate(result.remaining, options, caller.pacer, measured)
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
    if isinstance(exc, KeyboardInterrupt):
        result.stopped_reason, result.exit_code = "interrupted", EXIT_INTERRUPTED
        log.warning("Interrumpido. El progreso está guardado; la próxima ejecución continúa.")
    elif isinstance(exc, AuthRequiredError):
        result.stopped_reason, result.exit_code = "auth_required", EXIT_AUTH
        message = str(exc)
        if "strava auth" not in message:
            message += ". Ejecuta `python -m trail_harvest.collectors.strava auth`."
        log.error("Sin autorización válida de Strava: %s", message)
    elif isinstance(exc, RetriesExhaustedError):
        result.stopped_reason, result.exit_code = exc.category, EXIT_TEMPFAIL
        if exc.category == "daily_limit":
            log.warning("%s. Progreso guardado; la próxima ejecución continúa.", exc.last)
        else:
            log.error(
                "Strava sigue respondiendo con error (%s) tras %d intentos. Progreso "
                "guardado; vuelve a intentarlo más tarde.",
                exc.last,
                exc.attempts,
            )
    elif isinstance(exc, TransientError):
        result.stopped_reason, result.exit_code = exc.category, EXIT_TEMPFAIL
        log.error("Strava no está disponible ahora (%s). Inténtalo más tarde.", exc)
    elif isinstance(exc, SourceError):
        result.stopped_reason, result.exit_code = "source_error", EXIT_ITEMS_FAILED
        log.error("Error de Strava: %s", exc)
    elif isinstance(exc, Exception):
        result.stopped_reason, result.exit_code = f"crash: {type(exc).__name__}", EXIT_ITEMS_FAILED
        log.exception("Error inesperado: %s", exc)
    else:
        raise exc


def _listing_phase(
    conn: sqlite3.Connection,
    source: StravaSource,
    caller: RetryingCaller,
    options: SyncOptions,
    result: SyncResult,
) -> None:
    def is_known(ids: list[str]) -> set[str]:
        return db.known_ids(conn, SOURCE, ids)

    common: dict[str, Any] = {
        "is_known": is_known,
        "per_page": options.per_page,
        "since": options.since,
        "until": options.until,
    }
    filtered = options.since is not None or options.until is not None
    log.info("Listando actividades en Strava%s...", " (histórico completo)" if options.full else "")

    if not options.full:
        listing = list_new_activities(source, caller, full=False, **common)
        with conn:
            result.found, result.linked = _store(conn, listing.new)
        log.info(
            "Nuevas: %d (ya en Garmin: %d, exclusivas: %d)",
            result.found,
            result.linked,
            result.found - result.linked,
        )
        if (
            not filtered
            and db.get_state(conn, SOURCE, STATE_BACKFILL_BEFORE) is not None
            and db.get_state(conn, SOURCE, STATE_BACKFILL_COMPLETE) != "1"
        ):
            log.info("Aviso: hay un histórico a medias; ejecuta con --full para continuarlo.")
        return

    result.found = result.linked = 0
    saved = None if filtered else db.get_state(conn, SOURCE, STATE_BACKFILL_BEFORE)
    before: int | None = None
    if saved is not None:
        head = list_new_activities(source, caller, full=False, **common)
        with conn:
            found, linked = _store(conn, head.new)
        result.found += found
        result.linked += linked
        before = int(saved)
        log.info("Continuando el histórico desde antes de %s", _epoch_label(before))

    def commit_page(page_new: list[RemoteActivity], next_before: int) -> None:
        with conn:
            found, linked = _store(conn, page_new)
            if not filtered:
                db.set_state(conn, SOURCE, STATE_BACKFILL_BEFORE, str(next_before))
                db.set_state(conn, SOURCE, STATE_BACKFILL_COMPLETE, "0")
        result.found += found
        result.linked += linked
        log.info(
            "  hasta %s: +%d nuevas (%d ya en Garmin) · total %d",
            _epoch_label(next_before),
            found,
            linked,
            result.found,
        )

    listing = list_new_activities(source, caller, full=True, before=before, on_page=commit_page, **common)
    if listing.exhausted and not filtered:
        with conn:
            db.set_state(conn, SOURCE, STATE_BACKFILL_BEFORE, None)
            db.set_state(conn, SOURCE, STATE_BACKFILL_COMPLETE, "1")
        log.info("Histórico listado por completo.")
    log.info(
        "Nuevas: %d (ya en Garmin: %d, exclusivas: %d)",
        result.found,
        result.linked,
        result.found - result.linked,
    )


def _epoch_label(epoch: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(epoch))


def _download_phase(
    conn: sqlite3.Connection,
    source: StravaSource,
    caller: RetryingCaller,
    options: SyncOptions,
    result: SyncResult,
    clock: Clock,
) -> float | None:
    q = {"max_attempts": options.max_attempts, "since": options.since, "until": options.until}
    result.pending = db.queue_count(conn, SOURCE, **q)
    if options.limit == 0:
        log.info("--limit 0: solo listado. Exclusivas en cola: %d", result.pending)
        return None
    rows = db.queue(conn, SOURCE, limit=options.limit, **q)
    if not rows:
        log.info("Nada que descargar.")
        return None
    total = len(rows)
    log.info("Descargando %d de %d exclusivas pendientes...", total, result.pending)

    pacer = caller.pacer
    phase_start = clock()
    batch_paused_before = pacer.batch_paused_total
    processed = 0
    for i, row in enumerate(rows, start=1):
        activity_id = row["activity_id"]
        label = _describe(activity_id, row["start_time_local"], row["activity_type"], row["name"])
        # Garmin puede haberla traído después del listado (los crons van por
        # separado): se comprueba otra vez antes de gastar peticiones.
        match = find_garmin_duplicate(conn, RemoteActivity.from_api(json.loads(row["summary_json"])))
        if match is not None:
            db.mark_linked(conn, SOURCE, activity_id, GARMIN, match[0], match[1])
            result.linked += 1
            log.info("[%d/%d] %s → ya está en Garmin (%s): enlazada", i, total, label, match[0])
            continue
        if processed:
            if processed % options.batch_size == 0:
                pacer.batch_pause()
            else:
                pacer.between_items()
        log.info("[%d/%d] %s", i, total, label)
        try:
            outcome = download_activity(source, caller, row, options.formats, options.data_dir)
        except (RetriesExhaustedError, AuthRequiredError, TransientError, OSError):
            raise
        except Exception as e:  # noqa: BLE001
            db.mark_error(conn, SOURCE, activity_id, f"{type(e).__name__}: {e}")
            result.failed += 1
            processed += 1
            log.warning("  ✗ error: %s", e)
            continue
        db.mark_done(conn, SOURCE, activity_id, local_path=outcome.rel_dir, files=outcome.files)
        if outcome.origin != row["origin"]:
            with conn:
                db.set_origin(conn, SOURCE, activity_id, outcome.origin)
        result.downloaded += 1
        processed += 1
        pacer.record_success()
        ok = [f.format for f in outcome.files if f.status == "done" and f.format != "summary"]
        missing = [f.format for f in outcome.files if f.status == "unavailable"]
        log.info(
            "  ✓ %s%s%s",
            ", ".join(ok) or "solo resumen",
            f" (no disponible: {', '.join(missing)})" if missing else "",
            f" · origen: {outcome.origin}" if outcome.origin else "",
        )

    active = clock() - phase_start - (pacer.batch_paused_total - batch_paused_before)
    return active / processed if processed else None


# --------------------------------------------------------------------------- #
# Estimación y resumen
# --------------------------------------------------------------------------- #


def _reads_per_activity(options: SyncOptions) -> int:
    reads = sum(1 for f in (Format.DETAIL, Format.LAPS) if f in options.formats)
    if Format.STREAMS in options.formats or Format.GPX in options.formats:
        reads += 1
    return max(1, reads)


def _estimate(remaining: int, options: SyncOptions, pacer: Pacer, measured_per_item: float | None) -> float:
    if remaining <= 0:
        return 0.0
    reads = _reads_per_activity(options)
    paced = reads * (pacer.mean_request_delay() + 0.5) + pacer.mean_item_delay()
    per_item = max(measured_per_item or 0.0, paced, reads * SECONDS_PER_READ)
    batches = (remaining - 1) // max(1, options.batch_size)
    return remaining * per_item + batches * pacer.mean_batch_pause()


def _describe(activity_id: str, start_local: str | None, activity_type: str | None, name: str | None) -> str:
    when = (start_local or "????-??-??T??:??")[:16].replace("T", " ")
    return f"{activity_id}  {when}  {activity_type or '-':<18} {name or ''}".rstrip()


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    log.info("")
    log.info("── Resumen (%s) ─────────────────────────", result.mode)
    log.info("Nuevas encontradas : %d", result.found)
    log.info("  ya en Garmin     : %d (enlazadas, no se descargan)", result.linked)
    log.info("Exclusivas en cola : %d", result.pending)
    if result.mode == "sync":
        log.info("Descargadas        : %d", result.downloaded)
        log.info("Fallidas           : %d", result.failed)
        log.info("Quedan en cola     : %d", result.remaining)
    log.info("Tiempo total       : %s", format_duration(result.elapsed_s))
    if result.rate_limits or result.pace_factor > 1:
        log.info(
            "Bloqueos de Strava : %d (enfriamientos: %d) · ritmo actual: pausas ×%g",
            result.rate_limits,
            result.cooldowns,
            result.pace_factor,
        )
    if result.remaining and result.estimated_remaining_s is not None:
        msg = f"Estimación restante: ~{format_duration(result.estimated_remaining_s)} de descarga"
        reads = _reads_per_activity(options)
        per_day = max(1, 997 // reads)
        if result.remaining > per_day:
            msg += f" (límite diario de Strava: ~{per_day} actividades/día)"
        log.info(msg)
    if result.stopped_reason:
        log.info("Parada             : %s (código %d)", result.stopped_reason, result.exit_code)


def formats_from_strings(values: list[str]) -> tuple[Format, ...]:
    out: list[Format] = []
    for value in values:
        for part in value.split(","):
            part = part.strip().lower()
            if not part:
                continue
            fmt = Format(part)
            if fmt not in out:
                out.append(fmt)
    if not out:
        raise ValueError("--formats vacío")
    return tuple(out)
