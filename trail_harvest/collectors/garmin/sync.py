"""Orquestación de una ejecución de ``sync`` de Garmin.

La parte común (lock, ``sync_runs``, ritmo, parada, descarga de la cola,
resumen) está en :mod:`trail_harvest.common.runner`. Aquí solo va lo propio
de Garmin:

1. **Listado**: descubre actividades nuevas y las registra como ``pending``.
   - Incremental: hasta 30 días antes de la primera conocida (B-014); commit
     único al final (si se corta a medias no queda un hueco).
   - ``--full``: recorre todo; commit por página y guarda el offset en
     ``sync_state`` para continuar en la siguiente ejecución.
2. **Descarga** de cada actividad de la cola: formatos pedidos y ``summary.json``.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from ...common import db, differences, runner
from ...common.pacing import Pacer, RetryingCaller, SleepFn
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
from .client import AuthRequiredError, GarminSource, SourceError
from .download import DownloadOutcome, download_activity
from .listing import list_new_activities
from .models import SOURCE, Format, RemoteActivity, SyncOptions, SyncResult

log = logging.getLogger(__name__)

STATE_BACKFILL_OFFSET = "backfill_next_start"

SourceFactory = Callable[[], GarminSource]
Clock = Callable[[], float]


class GarminCollector(runner.Collector):
    source = SOURCE
    service = "Garmin"
    auth_error = AuthRequiredError
    source_error = SourceError
    options: SyncOptions

    def new_result(self, mode: str) -> SyncResult:
        return SyncResult(mode=mode)

    def auth_message(self, exc: BaseException) -> str:
        return (
            f"No hay una sesión válida de Garmin ({exc}). Ejecuta uno de estos:\n"
            "  python -m trail_harvest.collectors.garmin api-key   # clave de la Personal API\n"
            "  python -m trail_harvest.collectors.garmin login     # email + contraseña"
        )

    # ---- listado ---------------------------------------------------------- #

    def _listing_args(self, is_known: Callable[[list[str]], set[str]]) -> dict[str, Any]:
        o = self.options
        return {"is_known": is_known, "page_size": o.page_size, "since": o.since, "until": o.until}

    def dry_listing(
        self,
        conn: sqlite3.Connection | None,
        source: GarminSource,
        caller: RetryingCaller,
        result: runner.RunResult,
    ) -> None:
        def is_known(ids: list[str]) -> set[str]:
            return db.known_ids(conn, SOURCE, ids) if conn is not None else set()

        listing = list_new_activities(source, caller, full=self.options.full, **self._listing_args(is_known))
        if conn is not None:
            differences.check_activities(conn, SOURCE, "Garmin", listing.known, save=False)
        result.found = len(listing.new)
        result.would_sync = listing.new

    def listing_phase(
        self,
        conn: sqlite3.Connection,
        source: GarminSource,
        caller: RetryingCaller,
        result: runner.RunResult,
    ) -> None:
        options = self.options

        def is_known(ids: list[str]) -> set[str]:
            return db.known_ids(conn, SOURCE, ids)

        common = self._listing_args(is_known)
        filtered = options.since is not None or options.until is not None
        log.info("Listando actividades en Garmin%s...", " (histórico completo)" if options.full else "")

        if not options.full:
            listing = list_new_activities(source, caller, full=False, **common)
            with conn:
                result.found = db.insert_pending(conn, [a.to_record() for a in listing.new])
            log.info("Nuevas: %d (%d páginas)", result.found, listing.pages)
            differences.check_activities(conn, SOURCE, "Garmin", listing.known)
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
        seen: list[RemoteActivity] = []
        if saved is not None:
            # Primero lo nuevo desde la última vez (commit único, como en incremental)...
            head = list_new_activities(source, caller, full=False, **common)
            seen = head.known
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

        listing = list_new_activities(source, caller, full=True, start=start, on_page=commit_page, **common)
        differences.check_activities(conn, SOURCE, "Garmin", [*seen, *listing.known])
        if listing.exhausted and not filtered:
            with conn:
                db.set_state(conn, SOURCE, STATE_BACKFILL_OFFSET, None)
                db.set_state(conn, SOURCE, STATE_BACKFILL_COMPLETE, "1")
            log.info("Histórico listado por completo.")
        log.info("Nuevas: %d", result.found)

    # ---- descarga --------------------------------------------------------- #

    def download(self, source: GarminSource, caller: RetryingCaller, row: sqlite3.Row) -> DownloadOutcome:
        return download_activity(source, caller, row, self.options.formats, self.options.data_dir)

    # ---- informes y estimación -------------------------------------------- #

    def report_dry_run(self, result: runner.RunResult, queued: list[sqlite3.Row]) -> None:
        log.info("")
        log.info("[dry-run] No se ha descargado ni escrito nada.")
        log.info("Actividades nuevas en Garmin: %d", len(result.would_sync))
        for a in result.would_sync:
            log.info("  %s", describe(a.activity_id, a.start_time_local, a.activity_type, a.name))
        log_queued(queued)
        total = result.pending
        limit = self.options.limit
        if limit is not None and limit < total:
            log.info("Se sincronizarían %d (de %d) por --limit %d.", limit, total, limit)
        else:
            log.info("Se sincronizarían %d actividades.", total)

    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        if measured and measured > 0:
            return measured
        requests = max(1, len(self.options.formats))
        return requests * (pacer.mean_request_delay() + 1.0) + pacer.mean_item_delay()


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
    result = runner.run(GarminCollector(options), source_factory, sleep=sleep, rng=rng, clock=clock)
    assert isinstance(result, SyncResult)
    return result


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    GarminCollector(options).report_summary(result)


def formats_from_strings(values: list[str]) -> tuple[Format, ...]:
    """``["original,gpx", "json"]`` → ``(ORIGINAL, GPX, JSON)`` sin duplicados."""
    return runner.parse_formats(values, Format)
