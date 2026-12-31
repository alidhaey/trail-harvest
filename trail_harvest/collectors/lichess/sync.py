"""Sincronización de partidas de Lichess (F-010).

La parte común (lock, ``sync_runs``, ritmo, parada, resumen) está en
:mod:`trail_harvest.common.runner`. Lichess no tiene cola de descarga: la
exportación ya trae la partida entera, así que todo ocurre en el listado.

**Cursor.** ``sync_state['cursor_ms:<cuenta>']`` guarda desde qué instante
(``createdAt``, ms) hay que pedir en la siguiente ejecución. Se pide en
orden ascendente, por tandas de ``batch_size``, incluyendo las partidas en
curso (``ongoing=true``):

- las **terminadas** nuevas se escriben en el NDJSON de su mes y en
  ``chess_games`` (commit por tanda);
- las **en curso** no se guardan, pero el cursor **no pasa de la más antigua
  de ellas**. Así una partida larga (correspondencia) que empezó antes que
  otras ya guardadas vuelve a pedirse hasta que termina. Las ya guardadas
  que se repiten se ignoran.

**Comprobación.** Al terminar se compara ``count.all`` del perfil con las
partidas de la cuenta en la BD. Solo avisa: Lichess no documenta qué
cuenta exactamente ese número.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from typing import Any

from ...common import chess, db, differences, runner
from ...common.pacing import Pacer, RetryingCaller, SleepFn
from ...common.runner import (  # noqa: F401 - API pública del módulo
    EXIT_AUTH,
    EXIT_INTERRUPTED,
    EXIT_ITEMS_FAILED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    EXIT_USAGE,
)
from .client import AuthRequiredError, LichessSource, SourceError
from .models import RAW_EXT, SOURCE, LichessGame, SyncOptions, SyncResult

log = logging.getLogger(__name__)

LOCK_FILENAME = ".lock-lichess"
STATE_CURSOR_PREFIX = "cursor_ms:"

SourceFactory = Callable[[], LichessSource]
Clock = Callable[[], float]


def cursor_key(account: str) -> str:
    return STATE_CURSOR_PREFIX + account.casefold()


def _ms_label(ms: int | None) -> str:
    if ms is None:
        return "el principio"
    return (chess.epoch_to_iso(ms / 1000) or "?")[:10]


class LichessCollector(runner.Collector):
    source = SOURCE
    service = "Lichess"
    lock_filename = LOCK_FILENAME
    auth_error = AuthRequiredError
    source_error = SourceError
    has_queue = False
    options: SyncOptions

    def new_result(self, mode: str) -> SyncResult:
        return SyncResult(mode=mode)

    def auth_message(self, exc: BaseException) -> str:
        return f"Sin acceso a Lichess: {exc}"

    # ---- listado (todo el trabajo) ----------------------------------------- #

    def dry_listing(
        self, conn: sqlite3.Connection | None, source: LichessSource, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        self._scan(conn, source, caller, result, write=False)

    def listing_phase(
        self, conn: sqlite3.Connection, source: LichessSource, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        self._scan(conn, source, caller, result, write=True)

    def _profile(self, source: LichessSource, caller: RetryingCaller) -> dict[str, Any]:
        user = self.options.user
        if user:
            return caller(lambda: source.user(user), "perfil")
        if not source.authenticated:
            raise SourceError("Indica la cuenta con --user o guarda un token con `token`")
        return caller(source.account, "perfil")

    def _scan(
        self,
        conn: sqlite3.Connection | None,
        source: LichessSource,
        caller: RetryingCaller,
        result: runner.RunResult,
        *,
        write: bool,
    ) -> None:
        assert isinstance(result, SyncResult)
        o = self.options
        profile = self._profile(source, caller)
        account = str(profile.get("username") or o.user or "")
        if not account:
            raise SourceError("El perfil de Lichess no trae el nombre de usuario")
        result.account = account
        count = profile.get("count")
        if isinstance(count, dict) and isinstance(count.get("all"), int):
            result.platform_total = count["all"]

        key = cursor_key(account)
        saved = db.get_state(conn, SOURCE, key) if conn is not None else None
        since = None if o.full or saved is None else int(saved)
        log.info(
            "Exportando partidas de %s en Lichess desde %s%s (%s)...",
            account,
            _ms_label(since),
            " (histórico completo)" if o.full else "",
            "con token" if source.authenticated else "sin token: más despacio",
        )

        oldest_ongoing: int | None = None
        remaining = o.limit
        first = True
        while True:
            if not first:
                caller.pacer.between_items()
            first = False
            lines = caller(partial(source.export_games, account, since, o.batch_size), "exportación")
            games: list[LichessGame] = []
            for line in lines:
                try:
                    games.append(LichessGame.parse(line))
                except ValueError as e:
                    result.failed += 1
                    log.warning("  ✗ línea ilegible en la exportación (%s); se ignora", e)

            known = db.known_game_ids(conn, SOURCE, [g.game_id for g in games]) if conn is not None else set()
            again = [g for g in games if g.game_id in known]
            different = differences.check(conn, SOURCE, "Lichess", again, account) if conn is not None else {}
            new: list[LichessGame] = []
            next_since = since
            limited = False
            for g in games:
                if g.ongoing:
                    result.ongoing += 1
                    oldest_ongoing = g.created_at_ms if oldest_ongoing is None else min(oldest_ongoing, g.created_at_ms)
                elif g.game_id not in known:
                    if remaining is not None and len(new) >= remaining:
                        limited = True
                        break
                    new.append(g)
                result.received += 1
                next_since = g.created_at_ms + 1
            # El cursor no pasa de la partida en curso más antigua.
            cursor = next_since if oldest_ongoing is None or next_since is None else min(next_since, oldest_ongoing)

            if write:
                assert conn is not None
                self._store(conn, account, new, key, cursor, result)
                with conn:
                    differences.record(conn, SOURCE, known, different)
            else:
                result.found += len(new)
                result.would_sync.extend(new)
            caller.pacer.record_success()
            log.info(
                "  hasta %s: %d recibidas, +%d nuevas%s · total %d",
                _ms_label(next_since),
                len(games),
                len(new),
                f", {result.ongoing} en curso" if result.ongoing else "",
                result.found,
            )

            if remaining is not None:
                remaining -= len(new)
            if limited or (remaining is not None and remaining <= 0):
                log.info("--limit %d alcanzado.", o.limit)
                return
            if len(lines) < o.batch_size or next_since == since:
                break
            since = next_since

        if conn is not None:
            result.db_total = db.chess_game_count(conn, SOURCE, account) + (0 if write else result.found)
        self._check_total(result)

    def _store(
        self,
        conn: sqlite3.Connection,
        account: str,
        new: list[LichessGame],
        key: str,
        cursor: int | None,
        result: SyncResult,
    ) -> None:
        """Ficheros primero (atómicos; repetir no duplica), luego la BD y el
        cursor en una transacción: si se corta entre medias, la siguiente
        ejecución vuelve a pedir esta tanda."""
        by_file: dict[str, list[bytes]] = defaultdict(list)
        records: list[db.ChessGameRecord] = []
        for g in new:
            by_file[chess.raw_rel_path(SOURCE, account, g.played_at_utc, RAW_EXT)].append(g.raw_line)
            try:
                records.append(g.to_record(account))
            except Exception as e:  # noqa: BLE001 - una partida rara no para el resto
                result.failed += 1
                log.warning("  ✗ partida %s: %s: %s (queda en el fichero en bruto)", g.game_id, type(e).__name__, e)
        for rel, lines in by_file.items():
            chess.merge_ndjson(self.options.data_dir / rel, lines)
        with conn:
            inserted = db.insert_chess_games(conn, records)
            if cursor is not None:
                db.set_state(conn, SOURCE, key, str(cursor))
        result.found += inserted
        result.downloaded += inserted

    def _check_total(self, result: SyncResult) -> None:
        if result.platform_total is None or result.db_total is None:
            return
        have = result.db_total + result.ongoing
        if have < result.platform_total:
            log.warning(
                "Lichess cuenta %d partidas de %s; en la BD hay %d (+%d en curso). Si no "
                "es por --limit, prueba con --full para repasar todo el histórico.",
                result.platform_total,
                result.account,
                result.db_total,
                result.ongoing,
            )
        else:
            log.info(
                "Recuento: Lichess %d · BD %d (+%d en curso).",
                result.platform_total,
                result.db_total,
                result.ongoing,
            )

    # ---- sin cola ----------------------------------------------------------- #

    def download_phase(self, *args: Any) -> None:
        return None

    def remaining(self, conn: sqlite3.Connection) -> int:
        return 0

    def queued(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return []

    def download(self, source: LichessSource, caller: RetryingCaller, row: sqlite3.Row) -> Any:
        raise AssertionError("Lichess no tiene cola de descarga")

    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        return 0.0

    # ---- informes ----------------------------------------------------------- #

    def report_dry_run(self, result: runner.RunResult, queued: list[sqlite3.Row]) -> None:
        assert isinstance(result, SyncResult)
        log.info("")
        log.info("[dry-run] No se ha escrito nada.")
        log.info("Partidas nuevas de %s en Lichess: %d", result.account, len(result.would_sync))
        for g in result.would_sync[-20:]:
            rec = g.to_record(result.account or "")
            log.info(
                "  %s  %s  %-14s %s - %s  %s",
                g.game_id,
                (rec.played_at_utc or "????-??-??T??:??")[:16].replace("T", " "),
                rec.speed or "-",
                rec.white or "?",
                rec.black or "?",
                rec.result,
            )
        if len(result.would_sync) > 20:
            log.info("  … y %d más antiguas", len(result.would_sync) - 20)
        if result.ongoing:
            log.info("En curso (se guardarán al terminar): %d", result.ongoing)

    def summary_counts(self, result: runner.RunResult) -> list[str]:
        assert isinstance(result, SyncResult)
        lines = [
            f"Partidas recibidas : {result.received}",
            f"En curso           : {result.ongoing} (se guardarán al terminar)",
        ]
        if result.platform_total is not None and result.db_total is not None:
            lines.append(f"Lichess / BD       : {result.platform_total} / {result.db_total}")
        return lines

    def estimate_hint(self, result: runner.RunResult) -> str:
        return ""


def run_sync(
    options: SyncOptions,
    source_factory: SourceFactory,
    *,
    sleep: SleepFn = time.sleep,
    rng: random.Random | None = None,
    clock: Clock = time.monotonic,
) -> SyncResult:
    result = runner.run(LichessCollector(options), source_factory, sleep=sleep, rng=rng, clock=clock)
    assert isinstance(result, SyncResult)
    return result


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    LichessCollector(options).report_summary(result)
