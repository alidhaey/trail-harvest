"""Orquestación de una ejecución de ``sync`` de Strava.

La parte común (lock, ``sync_runs``, ritmo, parada, descarga de la cola,
resumen) está en :mod:`trail_harvest.common.runner`. Aquí solo va lo propio
de Strava:

1. **Listado**: descubre actividades nuevas. Cada una se compara con las de
   Garmin ya en la BD: si es la misma, se registra como ``done`` con un
   enlace en ``activity_links`` y no se descarga; si es exclusiva, queda
   ``pending``.
   - Incremental: hasta 30 días antes de la primera conocida (B-014);
     commit único al final.
   - ``--full``: recorre todo; commit por página y guarda el cursor en
     ``sync_state`` para continuar en la siguiente ejecución.
2. **Descarga**: solo de las exclusivas, hasta ``--limit``. Antes de cada una
   se vuelve a buscar en Garmin, y se recalcula el origen con el detalle.
3. **Presupuesto**: el límite diario (``daily_limit``) para la ejecución sin
   reintentos.
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from ...common import db, differences, runner
from ...common.pacing import Pacer, RetryingCaller, RetryPolicy, SleepFn
from ...common.runner import (  # noqa: F401 - API pública del módulo
    EXIT_AUTH,
    EXIT_INTERRUPTED,
    EXIT_ITEMS_FAILED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    EXIT_USAGE,
    STATE_BACKFILL_COMPLETE,
    STATE_PACE_FACTOR,
    STATE_PACE_STREAK,
    describe,
    log_queued,
)
from .client import AuthRequiredError, SourceError, StravaSource
from .download import DownloadOutcome, download_activity
from .listing import GARMIN, find_garmin_duplicate, list_new_activities
from .models import SOURCE, Format, RemoteActivity, SyncOptions, SyncResult

log = logging.getLogger(__name__)

STATE_BACKFILL_BEFORE = "backfill_before"

LOCK_FILENAME = ".lock-strava"
# Lecturas por actividad exclusiva (detalle + streams + vueltas) y ritmo que
# permite el presupuesto de 15 min (100 lecturas, menos el margen).
READS_PER_ACTIVITY = 3
SECONDS_PER_READ = 900 / 97

SourceFactory = Callable[[], StravaSource]
Clock = Callable[[], float]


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


def _epoch_label(epoch: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(epoch))


class StravaCollector(runner.Collector):
    source = SOURCE
    service = "Strava"
    lock_filename = LOCK_FILENAME
    auth_error = AuthRequiredError
    source_error = SourceError
    # El presupuesto diario no se recupera esperando unos minutos: parar.
    extra_policies = {"daily_limit": RetryPolicy(max_retries=0, base_delay=0.0, max_delay=0.0)}
    queue_label = "Exclusivas en cola"
    pending_label = "exclusivas pendientes"
    options: SyncOptions

    def new_result(self, mode: str) -> SyncResult:
        return SyncResult(mode=mode)

    def auth_message(self, exc: BaseException) -> str:
        message = str(exc)
        if "strava auth" not in message:
            message += ". Ejecuta `python -m trail_harvest.collectors.strava auth`."
        return f"Sin autorización válida de Strava: {message}"

    # ---- listado ---------------------------------------------------------- #

    def _listing_args(self, is_known: Callable[[list[str]], set[str]]) -> dict[str, Any]:
        o = self.options
        return {"is_known": is_known, "per_page": o.per_page, "since": o.since, "until": o.until}

    def dry_listing(
        self,
        conn: sqlite3.Connection | None,
        source: StravaSource,
        caller: RetryingCaller,
        result: runner.RunResult,
    ) -> None:
        assert isinstance(result, SyncResult)

        def is_known(ids: list[str]) -> set[str]:
            return db.known_ids(conn, SOURCE, ids) if conn is not None else set()

        listing = list_new_activities(source, caller, full=self.options.full, **self._listing_args(is_known))
        if conn is not None:
            differences.check_activities(conn, SOURCE, "Strava", listing.known, save=False)
        result.found = len(listing.new)
        result.would_sync, result.would_link = _split(conn, listing.new)
        result.linked = len(result.would_link)

    def listing_phase(
        self,
        conn: sqlite3.Connection,
        source: StravaSource,
        caller: RetryingCaller,
        result: runner.RunResult,
    ) -> None:
        assert isinstance(result, SyncResult)
        options = self.options

        def is_known(ids: list[str]) -> set[str]:
            return db.known_ids(conn, SOURCE, ids)

        common = self._listing_args(is_known)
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
            differences.check_activities(conn, SOURCE, "Strava", listing.known)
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
        seen: list[RemoteActivity] = []
        if saved is not None:
            head = list_new_activities(source, caller, full=False, **common)
            seen = head.known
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
        differences.check_activities(conn, SOURCE, "Strava", [*seen, *listing.known])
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

    # ---- descarga --------------------------------------------------------- #

    def before_item(
        self, conn: sqlite3.Connection, row: sqlite3.Row, result: runner.RunResult, label: str
    ) -> bool:
        # Garmin puede haberla traído después del listado (el timer ejecuta
        # Garmin antes, pero también se lanzan a mano): se comprueba otra vez
        # antes de gastar peticiones.
        assert isinstance(result, SyncResult)
        match = find_garmin_duplicate(conn, RemoteActivity.from_api(json.loads(row["summary_json"])))
        if match is None:
            return False
        db.mark_linked(conn, SOURCE, row["activity_id"], GARMIN, match[0], match[1])
        result.linked += 1
        log.info("%s → ya está en Garmin (%s): enlazada", label, match[0])
        return True

    def download(self, source: StravaSource, caller: RetryingCaller, row: sqlite3.Row) -> DownloadOutcome:
        return download_activity(source, caller, row, self.options.formats, self.options.data_dir)

    def after_done(self, conn: sqlite3.Connection, row: sqlite3.Row, outcome: DownloadOutcome) -> str:
        if outcome.origin != row["origin"]:
            with conn:
                db.set_origin(conn, SOURCE, row["activity_id"], outcome.origin)
        return f" · origen: {outcome.origin}" if outcome.origin else ""

    # ---- informes y estimación -------------------------------------------- #

    def report_dry_run(self, result: runner.RunResult, queued: list[sqlite3.Row]) -> None:
        assert isinstance(result, SyncResult)
        log.info("")
        log.info("[dry-run] No se ha descargado ni escrito nada.")
        log.info(
            "Actividades nuevas en Strava: %d (exclusivas: %d, ya en Garmin: %d)",
            result.found,
            len(result.would_sync),
            result.linked,
        )
        for a in result.would_sync:
            log.info("  %s", describe(a.activity_id, a.start_time_local, a.activity_type, a.name))
        if result.would_link:
            log.info("Ya en Garmin (se enlazarían, sin descargar): %d", result.linked)
            for a, garmin_id, method in result.would_link:
                log.debug(
                    "  %s → garmin %s (%s)",
                    describe(a.activity_id, a.start_time_local, a.activity_type, a.name),
                    garmin_id,
                    method,
                )
        log_queued(queued)
        total = result.pending
        limit = self.options.limit
        if limit is not None and limit < total:
            log.info("Se descargarían %d (de %d) por --limit %d.", limit, total, limit)
        else:
            log.info("Se descargarían %d actividades exclusivas.", total)

    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        reads = _reads_per_activity(self.options)
        paced = reads * (pacer.mean_request_delay() + 0.5) + pacer.mean_item_delay()
        return max(measured or 0.0, paced, reads * SECONDS_PER_READ)

    def summary_counts(self, result: runner.RunResult) -> list[str]:
        assert isinstance(result, SyncResult)
        return [
            f"  ya en Garmin     : {result.linked} (enlazadas, no se descargan)",
            f"Exclusivas en cola : {result.pending}",
        ]

    def estimate_hint(self, result: runner.RunResult) -> str:
        per_day = max(1, 997 // _reads_per_activity(self.options))
        if result.remaining > per_day:
            return f" (límite diario de Strava: ~{per_day} actividades/día)"
        return ""


def _reads_per_activity(options: SyncOptions) -> int:
    reads = sum(1 for f in (Format.DETAIL, Format.LAPS) if f in options.formats)
    if Format.STREAMS in options.formats or Format.GPX in options.formats:
        reads += 1
    return max(1, reads)


def run_sync(
    options: SyncOptions,
    source_factory: SourceFactory,
    *,
    sleep: SleepFn = time.sleep,
    rng: random.Random | None = None,
    clock: Clock = time.monotonic,
) -> SyncResult:
    result = runner.run(StravaCollector(options), source_factory, sleep=sleep, rng=rng, clock=clock)
    assert isinstance(result, SyncResult)
    return result


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    StravaCollector(options).report_summary(result)


def formats_from_strings(values: list[str]) -> tuple[Format, ...]:
    return runner.parse_formats(values, Format)
