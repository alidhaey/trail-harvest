"""``sync`` de los datos diarios de salud de Garmin (F-048).

De lo más reciente a lo más antiguo, porque Garmin borra el detalle con el
tiempo. No hay cola: cada día se pide, se escribe su fichero y se registra;
lo que falte (por ``--limit`` o por un corte) se calcula en la siguiente
ejecución a partir del índice.

Vacío y denegado no son lo mismo. Un día ya cerrado que vino vacío
(``no_data``) es definitivo; si Garmin denegó el acceso a un tipo
(``unavailable``, 403), se vuelve a pedir cuando lo dé (B-021).
"""

from __future__ import annotations

import logging
import random
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from ...common import db, runner
from ...common.pacing import Pacer, RetriesExhaustedError, RetryingCaller, SleepFn
from ..garmin.client import AuthRequiredError, NotAvailableError, SourceError
from ..garmin.models import AuthMode
from .metrics import (
    DAILY,
    METRICS,
    RANGE,
    RANGE_DAYS,
    SNAPSHOT,
    Metric,
    UnsplittableError,
    has_data,
    loses_data,
    split_by_day,
)
from .store import SOURCE, DayFileError, checked_at, denied, load_day, write_day

log = logging.getLogger(__name__)

RUN_SOURCE = "garmin-health"  # en sync_runs y sync_state: no se mezcla con las actividades
DEFAULT_LIMIT = 30
DEFAULT_HISTORY_DAYS = 365  # si no hay actividades que digan desde cuándo
RECHECK_AFTER = timedelta(hours=12)
MAX_CONSECUTIVE_ERRORS = 3  # un tipo que falla tantas veces seguidas se deja para otra ejecución
MAX_TYPES_DOWN = 3  # tantos tipos caídos seguidos, sin ninguna respuesta entre medias: es Garmin entero


class HealthSource(Protocol):
    def get_json(self, path: str, params: dict[str, str]) -> Any:
        """Respuesta JSON, o ``None`` si viene sin contenido (204)."""
        ...


@dataclass(frozen=True)
class SyncOptions:
    data_dir: Path
    dry_run: bool = False
    limit: int | None = DEFAULT_LIMIT  # días
    since: date | None = None
    until: date | None = None
    recheck: bool = False  # volver a pedir también lo definitivo (gráficos recargados en el móvil)
    refresh_days: int = 5  # un día no es definitivo hasta pasados estos (el reloj sincroniza tarde)
    max_cooldowns: int = 1
    tokens_dir: Path = Path("~/.garminconnect")
    auth: AuthMode = AuthMode.API_KEY
    api_key_file: Path | None = None
    # Valores internos (no expuestos en la CLI)
    full: bool = False
    min_delay: float = 0.0
    max_delay: float = 0.0
    batch_size: int = 50
    batch_pause_min: float = 0.0
    batch_pause_max: float = 0.0
    max_attempts: int = 5
    request_delay_min: float = 1.0
    request_delay_max: float = 2.0
    cooldown_min: float = 1800.0
    cooldown_max: float = 3600.0
    max_pace_factor: float = 16.0
    speedup_after: int = 50

    def args_for_log(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "limit": self.limit,
            "since": self.since.isoformat() if self.since else None,
            "until": self.until.isoformat() if self.until else None,
            "recheck": self.recheck,
            "refresh_days": self.refresh_days,
            "max_cooldowns": self.max_cooldowns,
            "auth": self.auth.value,
        }


@dataclass
class SyncResult(runner.RunResult):
    unavailable: set[str] = field(default_factory=set)  # tipos a los que la clave no da acceso
    failed_types: set[str] = field(default_factory=set)  # tipos que han fallado: quedan pendientes


@dataclass(frozen=True)
class Answer:
    status: str  # 'data' | 'no_data' | 'unavailable'
    response: Any = None


def _answer(payload: Any) -> Answer:
    return Answer("data" if has_data(payload) else "no_data", payload)


def _is_forbidden(e: AuthRequiredError) -> bool:
    return "403" in str(e)


class Fetcher:
    """Pide los tipos de una ejecución y recuerda cuáles están fallando."""

    def __init__(self, source: HealthSource, caller: RetryingCaller) -> None:
        self._source = source
        self._caller = caller
        self._errors: Counter[str] = Counter()  # seguidos, por tipo
        self.forbidden: set[str] = set()
        self.down: set[str] = set()  # agotaron los reintentos: no se piden más en esta ejecución
        self._down_in_a_row = 0
        self._anything_allowed = False

    def _get(self, metric: Metric, start: date, end: date) -> Any:
        path, params = metric.request(start, end)
        try:
            payload = self._caller(lambda: self._source.get_json(path, params), f"{metric.name} {start}")
        except SourceError:
            self._down_in_a_row = 0  # ha respondido, aunque sea rechazando la petición
            raise
        except RetriesExhaustedError as e:
            self._mark_down(metric, e)
            raise
        self._down_in_a_row = 0
        self._anything_allowed = True
        return payload

    def _mark_down(self, metric: Metric, e: RetriesExhaustedError) -> None:
        """Un error del servidor es de ese tipo, no de Garmin; salvo que caigan varios seguidos (B-011)."""
        if e.category != "server_error":  # un límite afecta a todos: hay que parar
            return
        self._down_in_a_row += 1
        if self._down_in_a_row < MAX_TYPES_DOWN:
            self.down.add(metric.name)
            log.warning("%s sigue fallando (%s); queda pendiente y se sigue con los demás tipos", metric.name, e.last)

    def _check_access(self, metric: Metric, e: AuthRequiredError) -> None:
        """Un 403 es de ese tipo, no de la sesión; salvo que lo den todos."""
        if not _is_forbidden(e):
            raise e
        self.forbidden.add(metric.name)
        if not self._anything_allowed and len(self.forbidden) >= MAX_CONSECUTIVE_ERRORS:
            raise e
        log.warning("Garmin no da acceso a %s con esta clave; no se vuelve a pedir en esta ejecución", metric.name)

    def day(self, metric: Metric, day: date) -> Answer | None:
        """``None`` si ha fallado: queda pendiente para otra ejecución."""
        if metric.name in self.forbidden:
            return Answer("unavailable")
        if metric.name in self.down or self._errors[metric.name] >= MAX_CONSECUTIVE_ERRORS:
            return None
        try:
            answer = _answer(self._get(metric, day, day))
        except NotAvailableError:
            answer = Answer("no_data")
        except AuthRequiredError as e:
            self._check_access(metric, e)
            return Answer("unavailable")
        except SourceError as e:
            self._errors[metric.name] += 1
            log.warning("  ✗ %s %s: %s", day, metric.name, e)
            return None
        except RetriesExhaustedError:
            if metric.name not in self.down:
                raise
            return None
        self._errors[metric.name] = 0
        return answer

    def range(self, metric: Metric, days: list[date]) -> dict[date, Answer]:
        """Los días que se han podido resolver con una sola petición."""
        if metric.name in self.forbidden:
            return dict.fromkeys(days, Answer("unavailable"))
        if metric.name in self.down:
            return {}
        try:
            by_day = split_by_day(self._get(metric, min(days), max(days)))
        except NotAvailableError:
            by_day = {}
        except AuthRequiredError as e:
            self._check_access(metric, e)
            return dict.fromkeys(days, Answer("unavailable"))
        except (SourceError, UnsplittableError) as e:
            log.info("%s no se puede pedir por rango (%s): se pide día a día", metric.name, e)
            return {}
        except RetriesExhaustedError:
            if metric.name not in self.down:
                raise
            return {}
        return {d: _answer(by_day.get(d.isoformat())) for d in days}


class HealthCollector(runner.Collector):
    source = RUN_SOURCE
    service = "Garmin"
    lock_filename = ".lock-garmin-health"
    auth_error = AuthRequiredError
    source_error = SourceError
    has_queue = False
    options: SyncOptions

    def __init__(self, options: SyncOptions, *, now: Callable[[], datetime], today: Callable[[], date]) -> None:
        super().__init__(options)
        self._now = now
        self._today = today
        self._started = now().replace(microsecond=0)

    def new_result(self, mode: str) -> SyncResult:
        return SyncResult(mode=mode)

    def auth_message(self, exc: BaseException) -> str:
        return (
            f"No hay una sesión válida de Garmin ({exc}). Ejecuta:\n"
            "  python -m trail_harvest.collectors.garmin api-key   # clave de la Personal API"
        )

    # ---- qué falta --------------------------------------------------------- #

    def _first_day(self, conn: sqlite3.Connection | None, yesterday: date) -> date:
        if self.options.since is not None:
            return self.options.since
        if conn is not None:
            row = conn.execute(
                "SELECT MIN(start_time_local) FROM activities WHERE source = ?", (SOURCE,)
            ).fetchone()
            if row[0]:
                return date.fromisoformat(row[0][:10])
        return yesterday - timedelta(days=DEFAULT_HISTORY_DAYS - 1)

    def _is_settled(self, day: date, at: datetime) -> bool:
        """Lo pedido en ``at`` es definitivo: el reloj ya tuvo tiempo de sincronizar."""
        end = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1 + self.options.refresh_days)
        return at >= end

    def due(self, conn: sqlite3.Connection | None) -> dict[date, set[str]]:
        """Días con algo por pedir, del más reciente al más antiguo. Hoy no: está a medias."""
        yesterday = self._today() - timedelta(days=1)
        last = min(self.options.until or yesterday, yesterday)
        seen, now = checked_at(conn), self._now()
        out: dict[date, set[str]] = {}
        day, first = last, self._first_day(conn, yesterday)
        while day >= first:
            names = set()
            for metric in METRICS:
                if metric.kind == SNAPSHOT and day != yesterday:
                    continue
                stamp = seen.get((day.isoformat(), metric.name))
                if stamp is not None:
                    at = datetime.fromisoformat(stamp)
                    if self.options.recheck:
                        if at >= self._started:  # ya pedido en esta misma ejecución
                            continue
                    elif self._is_settled(day, at) or now - at < RECHECK_AFTER:
                        continue
                names.add(metric.name)
            if names:
                out[day] = names
            day -= timedelta(days=1)
        return out

    def denied_before(self, conn: sqlite3.Connection, due: dict[date, set[str]]) -> dict[date, set[str]]:
        """Lo ya cerrado que Garmin denegó, fuera de ``due``, del más reciente al más antiguo (B-021)."""
        yesterday = self._today() - timedelta(days=1)
        first, last = self._first_day(conn, yesterday), min(self.options.until or yesterday, yesterday)
        kinds, now = {m.name: m.kind for m in METRICS}, self._now()
        out: dict[date, set[str]] = {}
        for (iso, name), stamp in sorted(denied(conn).items(), reverse=True):
            day = date.fromisoformat(iso)
            if not first <= day <= last or kinds.get(name, SNAPSHOT) == SNAPSHOT or name in due.get(day, ()):
                continue
            if now - datetime.fromisoformat(stamp) >= RECHECK_AFTER:
                out.setdefault(day, set()).add(name)
        return out

    def remaining(self, conn: sqlite3.Connection) -> int:
        return len(self.due(conn))

    def queued(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return []

    # ---- ejecución --------------------------------------------------------- #

    def dry_listing(self, conn: Any, source: Any, caller: RetryingCaller, result: runner.RunResult) -> None:
        result.would_sync = list(self.due(conn))
        result.found = len(result.would_sync)

    def listing_phase(
        self, conn: sqlite3.Connection, source: HealthSource, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        assert isinstance(result, SyncResult)
        due = self.due(conn)
        retry = self.denied_before(conn, due)
        selected = list(due)[: self.options.limit]
        result.pending = len(due)
        if not selected:
            log.info("Nada que pedir.")
            return
        log.info("Pidiendo %d de %d días (del %s hacia atrás)...", len(selected), len(due), selected[0])
        known = {r[0] for r in conn.execute("SELECT day FROM health_files WHERE source = ?", (SOURCE,))}
        fetcher = Fetcher(source, caller)
        try:
            self._fetch_days(conn, fetcher, {d: due[d] for d in selected}, known, caller, result)
            # Después de lo pendiente: así ya se sabe qué tipos siguen denegados,
            # y no se gasta ninguna petición en ellos.
            blocked = fetcher.forbidden | fetcher.down
            again = {d: left for d, names in retry.items() if (left := names - blocked)}
            room = None if self.options.limit is None else self.options.limit - len(selected)
            again = {d: again[d] for d in list(again)[:room]}
            if again:
                log.info("Garmin ya da acceso a %s: se piden %d días antiguos.", _names(again), len(again))
                self._fetch_days(conn, fetcher, again, known, caller, result)
        finally:
            result.unavailable = fetcher.forbidden
            result.failed_types |= fetcher.down
            with conn:
                db.set_state(conn, RUN_SOURCE, db.STATE_FAILED_TYPES, ", ".join(sorted(result.failed_types)) or None)

    def _fetch_days(
        self,
        conn: sqlite3.Connection,
        fetcher: Fetcher,
        todo: dict[date, set[str]],
        known: set[str],
        caller: RetryingCaller,
        result: SyncResult,
    ) -> None:
        for window in _windows(todo):
            ranges = {
                m.name: fetcher.range(m, days)
                for m in METRICS
                if m.kind == RANGE and (days := [d for d in window if m.name in todo[d]])
            }
            for day in window:
                answers, failed = self._fetch_day(conn, fetcher, day, todo[day], ranges)
                result.failed_types.update(failed)
                self._save_day(conn, day, answers, failed, result, new=day.isoformat() not in known)
                if not failed:
                    caller.pacer.record_success()

    def _fetch_day(
        self, conn: sqlite3.Connection, fetcher: Fetcher, day: date, names: set[str], ranges: dict[str, dict[date, Answer]]
    ) -> tuple[dict[str, Answer], list[str]]:
        answers: dict[str, Answer] = {}
        failed: list[str] = []
        old = self._is_settled(day, self._now())
        for metric in METRICS:  # los de rango van antes: hacen de `gate`
            if metric.name not in names:
                continue
            answer = ranges.get(metric.name, {}).get(day)
            if answer is None and old and not self.options.recheck and metric.gate and self._gate_closed(conn, metric.gate, day, answers):
                answer = Answer("no_data")
            if answer is None:
                answer = fetcher.day(metric, day)
            if answer is None:
                failed.append(metric.name)
            else:
                answers[metric.name] = answer
        return answers, failed

    @staticmethod
    def _gate_closed(conn: sqlite3.Connection, gate: str, day: date, answers: dict[str, Answer]) -> bool:
        if gate in answers:
            return answers[gate].status == "no_data"
        row = conn.execute(
            "SELECT status FROM health_metrics WHERE source = ? AND day = ? AND metric = ?",
            (SOURCE, day.isoformat(), gate),
        ).fetchone()
        return row is not None and row[0] == "no_data"

    def _save_day(
        self, conn: sqlite3.Connection, day: date, answers: dict[str, Answer], failed: list[str], result: SyncResult, *, new: bool
    ) -> None:
        iso, stamp = day.isoformat(), self._now().strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            stored = load_day(self.options.data_dir, iso)
        except DayFileError as e:
            log.warning("  ✗ %s", e)
            result.failed += 1
            return
        metrics, statuses, kept = dict(stored), {}, []
        for name, answer in answers.items():
            old = stored.get(name, {}).get("response")
            if old is not None and loses_data(old, answer.response):
                kept.append(name)
                statuses[name] = "data" if has_data(old) else "no_data"
                continue
            statuses[name] = answer.status
            if answer.response is not None and answer.response != old:
                metrics[name] = {"fetched_at": stamp, "response": answer.response}
        if statuses:
            # Se registra siempre: un corte pudo dejar el fichero nuevo con el hash antiguo en la BD.
            record, written = write_day(self.options.data_dir, iso, metrics)
            db.save_health_day(conn, SOURCE, iso, record, statuses, stamp)
            result.found += new
            result.downloaded += written
        result.failed += bool(failed)
        with_data = sorted(n for n, s in statuses.items() if s == "data")
        log.info(
            "  %s %s: %s%s%s",
            "✗" if failed else "✓",
            iso,
            ", ".join(with_data) or "sin datos",
            f" (se conserva lo guardado: {', '.join(kept)})" if kept else "",
            f" (pendientes: {', '.join(failed)})" if failed else "",
        )

    def download(self, source: Any, caller: RetryingCaller, row: sqlite3.Row) -> runner.Downloaded:
        raise NotImplementedError("sin cola de descarga")

    def download_phase(self, *args: Any, **kwargs: Any) -> float | None:
        return None

    # ---- informes ----------------------------------------------------------- #

    def summary_counts(self, result: runner.RunResult) -> list[str]:
        assert isinstance(result, SyncResult)
        lines = [f"Días escritos      : {result.downloaded}", f"Días por pedir     : {result.remaining}"]
        if result.unavailable:
            lines.append(f"Sin acceso         : {', '.join(sorted(result.unavailable))}")
        if result.failed_types:
            lines.append(f"Tipos con fallos   : {', '.join(sorted(result.failed_types))} (quedan pendientes)")
        if result.remaining and result.mode == "sync":
            lines.append("Para seguir con el histórico, repite (o usa un --limit mayor).")
        return lines

    def report_dry_run(self, result: runner.RunResult, queued: list[sqlite3.Row]) -> None:
        days = result.would_sync
        log.info("[dry-run] No se ha pedido ni escrito nada.")
        if days:
            log.info("Días por pedir: %d (%s … %s)", len(days), days[-1], days[0])
            if self.options.limit is not None and self.options.limit < len(days):
                log.info("Se pedirían los %d más recientes por --limit.", self.options.limit)

    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        daily = sum(m.kind == DAILY for m in METRICS)
        return daily * (pacer.mean_request_delay() + 0.5)


def _names(todo: dict[date, set[str]]) -> str:
    return ", ".join(sorted(set().union(*todo.values())))


def _windows(days: Iterable[date]) -> list[list[date]]:
    """Agrupa días (de más reciente a más antiguo) en tramos de ``RANGE_DAYS``."""
    out: list[list[date]] = []
    for day in days:
        if out and (out[-1][0] - day).days < RANGE_DAYS:
            out[-1].append(day)
        else:
            out.append([day])
    return out


def _utc_now() -> datetime:
    return datetime.now(UTC)


def run_sync(
    options: SyncOptions,
    source_factory: Callable[[], HealthSource],
    *,
    sleep: SleepFn = time.sleep,
    rng: random.Random | None = None,
    now: Callable[[], datetime] = _utc_now,
    today: Callable[[], date] = date.today,
) -> SyncResult:
    collector = HealthCollector(options, now=now, today=today)
    result = runner.run(collector, source_factory, sleep=sleep, rng=rng)
    assert isinstance(result, SyncResult)
    return result


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    HealthCollector(options, now=_utc_now, today=date.today).report_summary(result)
