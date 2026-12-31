"""Sincronización de partidas de Chess.com (F-011).

La parte común (lock, ``sync_runs``, ritmo, parada, resumen) está en
:mod:`trail_harvest.common.runner`. Como en Lichess, no hay cola: el archivo
mensual ya trae las partidas enteras.

**Cursor.** ``sync_state['month_cursor:<cuenta>']`` = primer mes (``YYYY/MM``)
que aún puede cambiar. Cada ejecución pide la lista de meses y vuelve a pedir
todos los meses desde el cursor:

- el mes en curso cambia mientras juegas;
- un mes recién terminado también: Chess.com archiva por mes de **fin** y
  refresca sus datos cada 12–24 h. Se da por **cerrado** cuando han pasado
  ``settle_days`` (2) desde su fin, y solo entonces el cursor pasa de él.

Las partidas por correspondencia no necesitan nada especial: solo aparecen
en el archivo cuando terminan, en el mes en que terminan.

**Ficheros.** ``chess/chesscom/<cuenta>/YYYY/MM.json`` es la respuesta del
mes tal cual. Se reescribe (de forma atómica) solo si ha cambiado, y nunca con
una respuesta ilegible o sin alguna partida que el fichero ya tenía (B-017).
Una partida ya guardada no se modifica, ni en la BD ni en el fichero: si
Chess.com da otra versión, se avisa y en el fichero va la guardada (F-058).

**Comprobación.** Al terminar se compara la suma de ``record`` (victorias,
derrotas y tablas) de ``/stats`` con las partidas puntuables de la BD. Solo
avisa: Chess.com no documenta si ese número incluye las amistosas.
"""

from __future__ import annotations

import contextlib
import json
import logging
import random
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from ...common import db, differences, runner
from ...common.fsutil import atomic_write_bytes
from ...common.pacing import Pacer, RetriesExhaustedError, RetryingCaller, SleepFn
from ...common.runner import (  # noqa: F401 - API pública del módulo
    EXIT_AUTH,
    EXIT_INTERRUPTED,
    EXIT_ITEMS_FAILED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    EXIT_USAGE,
)
from .client import ChesscomSource, SourceError, UserNotFoundError
from .models import SOURCE, ChesscomGame, SyncOptions, SyncResult

log = logging.getLogger(__name__)

LOCK_FILENAME = ".lock-chesscom"
STATE_CURSOR_PREFIX = "month_cursor:"

SourceFactory = Callable[[], ChesscomSource]
Clock = Callable[[], float]
Now = Callable[[], datetime]


def cursor_key(account: str) -> str:
    return STATE_CURSOR_PREFIX + account.casefold()


def next_month(month: str) -> str:
    yyyy, mm = (int(x) for x in month.split("/"))
    return f"{yyyy + mm // 12}/{mm % 12 + 1:02d}"


def month_settled(month: str, now: datetime, settle_days: int) -> bool:
    """¿Han pasado ``settle_days`` desde que terminó ``month`` (UTC)?"""
    yyyy, mm = (int(x) for x in next_month(month).split("/"))
    end = datetime(yyyy, mm, 1, tzinfo=UTC)
    return now >= end + timedelta(days=settle_days)


class ChesscomCollector(runner.Collector):
    source = SOURCE
    service = "Chess.com"
    lock_filename = LOCK_FILENAME
    # Sin autenticación: un usuario inexistente es lo más parecido (código 3).
    auth_error = UserNotFoundError
    source_error = SourceError
    has_queue = False
    options: SyncOptions

    def __init__(self, options: SyncOptions, now: Now | None = None) -> None:
        super().__init__(options)
        self.now = now or (lambda: datetime.now(UTC))

    def new_result(self, mode: str) -> SyncResult:
        return SyncResult(mode=mode)

    def auth_message(self, exc: BaseException) -> str:
        return (
            f"Chess.com no encuentra el usuario ({exc}). Revisa el nombre y guárdalo con "
            "`python -m trail_harvest.collectors.chesscom user NOMBRE`."
        )

    # ---- listado (todo el trabajo) ----------------------------------------- #

    def dry_listing(
        self, conn: sqlite3.Connection | None, source: ChesscomSource, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        self._scan(conn, source, caller, result, write=False)

    def listing_phase(
        self, conn: sqlite3.Connection, source: ChesscomSource, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        self._scan(conn, source, caller, result, write=True)

    def _scan(
        self,
        conn: sqlite3.Connection | None,
        source: ChesscomSource,
        caller: RetryingCaller,
        result: runner.RunResult,
        *,
        write: bool,
    ) -> None:
        assert isinstance(result, SyncResult)
        o = self.options
        user = o.user
        if not user:
            raise SourceError("Falta el usuario: guárdalo con `user NOMBRE` o usa --user")
        profile = caller(lambda: source.player(user), "perfil")
        account = str(profile.get("username") or user)
        result.account = account

        key = cursor_key(account)
        saved = db.get_state(conn, SOURCE, key) if conn is not None else None
        cursor = None if o.full else saved
        months = caller(lambda: source.archives(account), "lista de meses")
        todo = [m for m in months if cursor is None or m >= cursor]
        log.info(
            "Chess.com: %d meses con partidas de %s; se piden %d (desde %s)%s.",
            len(months),
            account,
            len(todo),
            todo[0] if todo else "-",
            " (histórico completo)" if o.full else "",
        )

        now = self.now()
        # El cursor avanza mes a mes hasta el primero que aún puede cambiar (no
        # cerrado) o que ha fallado; de ahí ya no pasa en esta ejecución.
        pin: str | None = None
        for i, month in enumerate(todo):
            if i:
                caller.pacer.between_items()
            body = caller(partial(source.month, account, month), f"partidas de {month}")
            games, bad = self._parse(body, month, result)
            keep_file = games is None  # ilegible: ni sustituye al fichero ni lo crea
            games = games or []
            lost = set() if keep_file else self._saved_ids(account, month) - {g.game_id for g in games}
            if lost:
                keep_file = bad = True
                result.failed += 1
                log.warning(
                    "  ✗ %s: a la respuesta le faltan %d partidas que ya estaban en el fichero (%s%s); se conserva el anterior",
                    month,
                    len(lost),
                    ", ".join(sorted(lost)[:3]),
                    "…" if len(lost) > 3 else "",
                )
            known = db.known_game_ids(conn, SOURCE, [g.game_id for g in games]) if conn is not None else set()
            new = [g for g in games if g.game_id not in known]
            different: dict[str, differences.Difference] = {}
            if conn is not None:
                again = [g for g in games if g.game_id in known]
                different = differences.check(conn, SOURCE, "Chess.com", again, account)
                if different:
                    body = self._with_stored(conn, body, month, set(different))
            if lost:
                text = f"{month}: faltan {len(lost)} partidas que ya tenías"
                different[f"mes {month}"] = differences.Difference(differences.fingerprint(sorted(lost)), text)
            result.months += 1
            result.received += len(games)

            settled = month_settled(month, now, o.settle_days)
            if pin is None and (bad or not settled):
                pin = month
            if write:
                assert conn is not None
                changed = self._store(
                    conn, account, month, None if keep_file else body, new, key, pin or next_month(month), result
                )
                if not (keep_file and not lost):  # una respuesta ilegible no dice nada de lo guardado
                    with conn:
                        differences.record(conn, SOURCE, [*known, f"mes {month}"], different)
            else:
                changed = not keep_file and self._would_change(account, month, body)
                result.found += len(new)
                result.would_sync.extend(new)
            caller.pacer.record_success()
            log.info(
                "  %s: %d partidas, +%d nuevas%s%s",
                month,
                len(games),
                len(new),
                " · fichero actualizado" if changed else "",
                "" if settled else " · mes abierto",
            )

        if conn is not None:
            result.db_rated = db.chess_game_count(conn, SOURCE, account, rated=True) + (
                0 if write else sum(1 for g in result.would_sync if g.data.get("rated") is True)
            )
        self._check_total(source, caller, account, result)

    def _parse(self, body: bytes, month: str, result: SyncResult) -> tuple[list[ChesscomGame] | None, bool]:
        """Partidas de la respuesta (``None`` si es ilegible) y si algo ha fallado."""
        try:
            data = json.loads(body)
            items = data["games"]
            if not isinstance(items, list):
                raise TypeError("games no es una lista")
        except (ValueError, KeyError, TypeError) as e:
            result.failed += 1
            log.warning("  ✗ %s: respuesta ilegible (%s); se reintentará en la próxima ejecución", month, e)
            return None, True
        games: list[ChesscomGame] = []
        bad = False
        for item in items:
            try:
                games.append(ChesscomGame.parse(item, month))
            except ValueError as e:
                result.failed += 1
                bad = True
                log.warning("  ✗ %s: partida ilegible (%s); queda en el fichero en bruto", month, e)
        return games, bad

    @staticmethod
    def _with_stored(conn: sqlite3.Connection, body: bytes, month: str, ids: set[str]) -> bytes:
        """La respuesta del mes con las partidas ``ids`` tal como están guardadas en la BD."""
        rows = db.select_by_ids(conn, "SELECT game_id, raw_json FROM chess_games WHERE source = ?", SOURCE, sorted(ids))
        stored = {r["game_id"]: json.loads(r["raw_json"]) for r in rows}
        data = json.loads(body)
        for i, item in enumerate(data["games"]):
            with contextlib.suppress(ValueError):
                data["games"][i] = stored.get(ChesscomGame.parse(item, month).game_id, item)
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()

    def _saved_ids(self, account: str, month: str) -> set[str]:
        """Partidas legibles del fichero del mes; ninguna si no existe o no se lee."""
        path = self.options.data_dir / ChesscomGame("x", month, {}).raw_path(account)
        try:
            items = json.loads(path.read_bytes())["games"]
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return set()
        ids: set[str] = set()
        for item in items if isinstance(items, list) else []:
            with contextlib.suppress(ValueError):
                ids.add(ChesscomGame.parse(item, month).game_id)
        return ids

    def _would_change(self, account: str, month: str, body: bytes) -> bool:
        path = self.options.data_dir / ChesscomGame("x", month, {}).raw_path(account)
        return not path.is_file() or path.read_bytes() != body

    def _store(
        self,
        conn: sqlite3.Connection,
        account: str,
        month: str,
        body: bytes | None,
        new: list[ChesscomGame],
        key: str,
        cursor: str,
        result: SyncResult,
    ) -> bool:
        """Fichero primero (solo si ha cambiado; ``body=None`` lo deja como está),
        luego filas y cursor en una transacción. Devuelve si se ha (re)escrito."""
        changed = body is not None and self._would_change(account, month, body)
        if changed:
            assert body is not None
            path = self.options.data_dir / ChesscomGame("x", month, {}).raw_path(account)
            atomic_write_bytes(path, body)
            result.files_written += 1
        records: list[db.ChessGameRecord] = []
        for g in new:
            try:
                records.append(g.to_record(account))
            except Exception as e:  # noqa: BLE001 - una partida rara no para el resto
                result.failed += 1
                log.warning("  ✗ partida %s: %s: %s (queda en el fichero en bruto)", g.game_id, type(e).__name__, e)
        with conn:
            inserted = db.insert_chess_games(conn, records)
            db.set_state(conn, SOURCE, key, cursor)
        result.found += inserted
        result.downloaded += inserted
        return changed

    def _check_total(self, source: ChesscomSource, caller: RetryingCaller, account: str, result: SyncResult) -> None:
        if result.db_rated is None:
            return
        try:
            stats = caller(lambda: source.stats(account), "estadísticas")
        except (SourceError, RetriesExhaustedError) as e:
            log.info("No se ha podido comprobar el recuento (%s).", e)
            return
        total = 0
        for name, value in stats.items():
            record = value.get("record") if name.startswith("chess") and isinstance(value, dict) else None
            if isinstance(record, dict):
                total += sum(int(record.get(k) or 0) for k in ("win", "loss", "draw"))
        result.platform_rated = total
        if result.db_rated < total:
            log.warning(
                "Chess.com cuenta %d partidas en sus estadísticas; en la BD hay %d puntuables. "
                "Si no cuadra con el tiempo, prueba con --full.",
                total,
                result.db_rated,
            )
        else:
            log.info("Recuento: Chess.com %d (estadísticas) · BD %d puntuables.", total, result.db_rated)

    # ---- sin cola ----------------------------------------------------------- #

    def download_phase(self, *args: Any) -> None:
        return None

    def remaining(self, conn: sqlite3.Connection) -> int:
        return 0

    def queued(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return []

    def download(self, source: ChesscomSource, caller: RetryingCaller, row: sqlite3.Row) -> Any:
        raise AssertionError("Chess.com no tiene cola de descarga")

    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        return 0.0

    # ---- informes ----------------------------------------------------------- #

    def report_dry_run(self, result: runner.RunResult, queued: list[sqlite3.Row]) -> None:
        assert isinstance(result, SyncResult)
        log.info("")
        log.info("[dry-run] No se ha escrito nada.")
        log.info("Partidas nuevas de %s en Chess.com: %d", result.account, len(result.would_sync))
        for g in result.would_sync[-20:]:
            rec = g.to_record(result.account or "")
            log.info(
                "  %-16s %s  %-14s %s - %s  %s",
                g.game_id,
                (rec.played_at_utc or "????-??-??T??:??")[:16].replace("T", " "),
                rec.speed or "-",
                rec.white or "?",
                rec.black or "?",
                rec.result,
            )
        if len(result.would_sync) > 20:
            log.info("  … y %d más antiguas", len(result.would_sync) - 20)

    def summary_counts(self, result: runner.RunResult) -> list[str]:
        assert isinstance(result, SyncResult)
        lines = [
            f"Meses pedidos      : {result.months}",
            f"Partidas recibidas : {result.received}",
        ]
        if result.mode == "sync":
            lines.append(f"Ficheros escritos  : {result.files_written}")
        if result.platform_rated is not None and result.db_rated is not None:
            lines.append(f"Chess.com / BD     : {result.platform_rated} / {result.db_rated} puntuables")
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
    now: Now | None = None,
) -> SyncResult:
    result = runner.run(ChesscomCollector(options, now), source_factory, sleep=sleep, rng=rng, clock=clock)
    assert isinstance(result, SyncResult)
    return result


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    ChesscomCollector(options).report_summary(result)
