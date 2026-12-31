"""Sincronización de partidas de FICS desde ficsgames.org (F-031).

La parte común (lock, ``sync_runs``, ritmo, parada, resumen) está en
:mod:`trail_harvest.common.runner`. Como en Lichess y Chess.com, no hay cola:
la descarga de un año ya trae las partidas enteras.

**Años.** ficsgames.org da las partidas de un jugador por año completo. Cada
ejecución recorre los años del actual hacia atrás:

- un año **cerrado** (pasaron ``settle_days`` desde su fin) que ya se pidió
  no se vuelve a pedir (``sync_state['years_done:<cuenta>']``);
- el año en curso se pide como mucho cada ``min_hours`` (12 h);
- entre años, pausas de 45–90 s (la web limita: 429);
- la primera vez, la vuelta atrás **para** en el primer año cerrado sin
  pedir si la BD ya tiene tantas puntuables como dice ``finger`` (sin
  bughouse): así no se piden los años anteriores a la cuenta. Si ``finger``
  falla o no cuadra, se sigue hasta 1999. Al terminar la vuelta se guarda
  el año más antiguo que cuenta (``sync_state['oldest:<cuenta>']``) y las
  siguientes ejecuciones no bajan de él (ni consultan ``finger`` para eso);
- ``--full`` pide todos, desde 1999.

**Ficheros.** ``chess/fics/<cuenta>/YYYY/MM.pgn`` por mes UTC de inicio:
las partidas como llegan (fin de línea ``\\n``), ordenadas por inicio. Una
partida que vuelve a llegar sustituye a la anterior en el fichero; el
fichero solo se reescribe si cambia. En la BD, una partida ya guardada no se
modifica.

**Respaldo por GameBot (F-032).** Si la web no responde (reintentos
agotados por 5xx o red), se traen por GameBot, en el servidor de juego, las
partidas más recientes que la última guardada, sin tiempos por jugada
(``raw_json.via = 'gamebot'``), y la ejecución termina igualmente con código
75. Cuando la web vuelve a dar ese año, sus partidas **sustituyen** a las de
GameBot en la BD y en el fichero. Solo en sync real y solo si ya hay
partidas de la cuenta (el histórico se trae de la web).

**Comprobación.** Si se ha pedido algún año, al terminar se compara la suma
de puntuables de ``finger`` (sin bughouse) con las puntuables de la BD. Solo
avisa.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from ...common import chess, db, differences, runner
from ...common.pacing import Pacer, RetriesExhaustedError, RetryingCaller, SleepFn, TransientError
from ...common.runner import (  # noqa: F401 - API pública del módulo
    EXIT_AUTH,
    EXIT_INTERRUPTED,
    EXIT_ITEMS_FAILED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    EXIT_USAGE,
)
from .client import FicsSource, Finger, GameBotGame, SourceError, UserNotFoundError
from .models import ID_TAG, SOURCE, FicsGame, SyncOptions, SyncResult

log = logging.getLogger(__name__)

LOCK_FILENAME = ".lock-fics"
STATE_DONE_PREFIX = "years_done:"
STATE_FETCHED_PREFIX = "year_fetched_at:"
STATE_OLDEST_PREFIX = "oldest:"

SourceFactory = Callable[[], FicsSource]
Clock = Callable[[], float]
Now = Callable[[], datetime]


def done_key(account: str) -> str:
    return STATE_DONE_PREFIX + account.casefold()


def oldest_key(account: str) -> str:
    return STATE_OLDEST_PREFIX + account.casefold()


def fetched_key(account: str, year: int) -> str:
    return f"{STATE_FETCHED_PREFIX}{account.casefold()}:{year}"


def year_settled(year: int, now: datetime, settle_days: int) -> bool:
    """¿Han pasado ``settle_days`` desde que terminó ``year`` (UTC)?"""
    return now >= datetime(year + 1, 1, 1, tzinfo=UTC) + timedelta(days=settle_days)


def _parse_years(value: str | None) -> set[int]:
    return {int(y) for y in (value or "").split(",") if y.strip().isdigit()}


class FicsCollector(runner.Collector):
    source = SOURCE
    service = "ficsgames.org"
    lock_filename = LOCK_FILENAME
    # Sin autenticación: un usuario inexistente es lo más parecido (código 3).
    auth_error = UserNotFoundError
    source_error = SourceError
    has_queue = False
    options: SyncOptions

    def __init__(self, options: SyncOptions, now: Now | None = None) -> None:
        super().__init__(options)
        self.now = now or (lambda: datetime.now(UTC))
        self._finger: Finger | None = None
        self._finger_tried = False

    def new_result(self, mode: str) -> SyncResult:
        return SyncResult(mode=mode)

    def auth_message(self, exc: BaseException) -> str:
        return (
            f"FICS no encuentra el usuario ({exc}). Revisa el nombre y guárdalo con "
            "`python -m trail_harvest.collectors.fics user NOMBRE`."
        )

    # ---- listado (todo el trabajo) ----------------------------------------- #

    def dry_listing(
        self, conn: sqlite3.Connection | None, source: FicsSource, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        self._scan(conn, source, caller, result, write=False)

    def listing_phase(
        self, conn: sqlite3.Connection, source: FicsSource, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        self._scan(conn, source, caller, result, write=True)

    def _get_finger(self, source: FicsSource, user: str) -> Finger | None:
        """``finger`` una vez por ejecución; ``None`` si falla (salvo usuario
        inexistente, que para la ejecución)."""
        if not self._finger_tried:
            self._finger_tried = True
            try:
                self._finger = source.finger(user)
            except UserNotFoundError:
                raise
            except (SourceError, TransientError) as e:
                log.info("No se ha podido consultar finger en FICS (%s).", e)
        return self._finger

    def _rated_in_db(self, conn: sqlite3.Connection | None, account: str, result: SyncResult) -> int:
        stored = db.chess_game_count(conn, SOURCE, account, rated=True) if conn is not None else 0
        return stored + sum(1 for g in result.would_sync if g.rated)

    def _scan(
        self,
        conn: sqlite3.Connection | None,
        source: FicsSource,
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
        # Como en Chess.com, la cuenta en minúsculas: FICS no distingue mayúsculas.
        account = user.casefold()
        result.account = account
        now = self.now()

        state = (lambda key: db.get_state(conn, SOURCE, key)) if conn is not None else (lambda key: None)
        done = _parse_years(state(done_key(account)))
        saved_oldest = state(oldest_key(account))
        oldest = o.first_year if o.full or not saved_oldest else max(int(saved_oldest), o.first_year)
        walking = o.full or not saved_oldest  # vuelta atrás aún sin terminar
        stop: int | None = oldest if walking else None  # año más antiguo que cuenta
        for year in range(now.year, oldest - 1, -1):
            settled = year_settled(year, now, o.settle_days)
            if not o.full:
                if settled and year in done:
                    continue
                if not settled and self._fetched_recently(conn, account, year, now):
                    log.info("FICS: %d ya se pidió hace menos de %g h; no se vuelve a pedir.", year, o.min_hours)
                    continue
                if settled and walking:
                    f = self._get_finger(source, user)
                    if f is not None and self._rated_in_db(conn, account, result) >= f.rated_in_games_db:
                        log.info(
                            "FICS: la BD ya tiene las %d puntuables de finger; no se piden años anteriores a %d.",
                            f.rated_in_games_db,
                            year + 1,
                        )
                        stop = year + 1
                        break
            if result.years:
                caller.pacer.between_items()
            try:
                self._year(conn, source, caller, result, account, year, settled=settled, now=now, write=write)
            except RetriesExhaustedError as e:
                if write and e.category == "server_error":
                    assert conn is not None
                    self._fallback(conn, source, caller, result, account, user)
                raise
            caller.pacer.record_success()
        if write and walking and stop is not None and result.failed == 0:
            assert conn is not None
            with conn:
                db.set_state(conn, SOURCE, oldest_key(account), str(stop))

        if result.years:
            self._check_total(conn, source, user, account, result)
        else:
            log.info("FICS: nada que pedir en esta ejecución.")

    def _fetched_recently(self, conn: sqlite3.Connection | None, account: str, year: int, now: datetime) -> bool:
        value = db.get_state(conn, SOURCE, fetched_key(account, year)) if conn is not None else None
        if not value:
            return False
        try:
            when = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except ValueError:
            return False
        return now - when < timedelta(hours=self.options.min_hours)

    def _year(
        self,
        conn: sqlite3.Connection | None,
        source: FicsSource,
        caller: RetryingCaller,
        result: SyncResult,
        account: str,
        year: int,
        *,
        settled: bool,
        now: datetime,
        write: bool,
    ) -> None:
        text = caller(lambda: source.year(account, year), f"partidas de {year}")
        result.years.append(year)
        games, bad = self._parse(text or "", year, result)
        known = db.known_game_ids(conn, SOURCE, [g.game_id for g in games]) if conn is not None else set()
        via_gamebot = self._via_gamebot(conn, known) if conn is not None else set()
        different: dict[str, differences.Difference] = {}
        if conn is not None:
            games, different = self._different(conn, games, known - via_gamebot, account)
        new = [g for g in games if g.game_id not in known]
        result.received += len(games)

        if write:
            assert conn is not None
            upgrade = [g for g in games if g.game_id in via_gamebot]
            written = self._store(
                conn, account, year, games, new + upgrade, settled=settled and not bad, now=now, result=result,
                replace=via_gamebot,
            )  # fmt: skip
            with conn:
                differences.record(conn, SOURCE, known, different)
        else:
            written = self._would_write(account, games)
            result.found += len(new)
            result.would_sync.extend(new)
        log.info(
            "  %d: %d partidas, +%d nuevas%s%s",
            year,
            len(games),
            len(new),
            f" · {written} ficheros de mes actualizados" if written else "",
            "" if settled else " · año abierto",
        )

    def _parse(self, text: str, year: int, result: SyncResult) -> tuple[list[FicsGame], bool]:
        games: list[FicsGame] = []
        bad = False
        for chunk in chess.split_pgn(text):
            try:
                games.append(FicsGame.parse(chunk))
            except ValueError as e:
                result.failed += 1
                bad = True
                log.warning("  ✗ %d: partida ilegible (%s); se reintentará en la próxima ejecución", year, e)
        return games, bad

    @staticmethod
    def _different(
        conn: sqlite3.Connection, games: list[FicsGame], ids: set[str], account: str
    ) -> tuple[list[FicsGame], dict[str, differences.Difference]]:
        """``games`` con las ya guardadas (``ids``) tal como están en la BD, y cuáles eran distintas.

        Una partida terminada no cambia: si la web da otra versión se avisa
        (F-058), y el fichero y la BD siguen teniendo la misma (B-022)."""
        again = [g for g in games if g.game_id in ids]
        found = differences.check(conn, SOURCE, "ficsgames.org", again, account)
        query = "SELECT game_id, pgn, played_at_utc FROM chess_games WHERE source = ? AND pgn IS NOT NULL"
        stored = {r["game_id"]: r for r in db.select_by_ids(conn, query, SOURCE, [g.game_id for g in again])}
        changed = [g for g in again if g.game_id in stored and stored[g.game_id]["pgn"].strip() != g.pgn]
        others = {}
        for g in changed:
            if g.game_id not in found:  # ni las jugadas ni lo demás que se compara
                text = differences.game_text(g.game_id, stored[g.game_id]["played_at_utc"], ["otro dato del PGN"])
                others[g.game_id] = differences.Difference(differences.fingerprint(g.pgn), text)
        differences.log_found(others, "ficsgames.org")
        keep = {g.game_id: FicsGame.parse(stored[g.game_id]["pgn"]) for g in changed}
        return [keep.get(g.game_id, g) for g in games], found | others

    def _by_file(self, account: str, games: list[FicsGame]) -> dict[str, dict[str, str]]:
        files: dict[str, dict[str, str]] = defaultdict(dict)
        for g in games:
            files[g.raw_path(account)][g.game_id] = g.pgn
        return files

    def _would_write(self, account: str, games: list[FicsGame]) -> int:
        n = 0
        for rel, chunks in self._by_file(account, games).items():
            path = self.options.data_dir / rel
            old = chess.split_pgn(path.read_text(encoding="utf-8")) if path.is_file() else []
            have = {chess.pgn_tags(c).get(ID_TAG): c for c in old}
            n += any(have.get(gid) != pgn for gid, pgn in chunks.items())
        return n

    def _store(
        self,
        conn: sqlite3.Connection,
        account: str,
        year: int,
        games: list[FicsGame],
        new: list[FicsGame],
        *,
        settled: bool,
        now: datetime,
        result: SyncResult,
        replace: set[str] = frozenset(),  # type: ignore[assignment]
    ) -> int:
        """Ficheros primero (solo si cambian), luego filas y estado en una
        transacción. ``replace``: ids guardados antes por GameBot, que se
        sustituyen. Devuelve cuántos ficheros se han (re)escrito."""
        written = 0
        for rel, chunks in self._by_file(account, games).items():
            if chess.merge_pgn(self.options.data_dir / rel, chunks, ID_TAG):
                written += 1
        result.files_written += written
        records: list[db.ChessGameRecord] = []
        for g in new:
            try:
                records.append(g.to_record(account))
            except Exception as e:  # noqa: BLE001 - una partida rara no para el resto
                result.failed += 1
                settled = False
                log.warning("  ✗ partida %s: %s: %s (queda en el fichero en bruto)", g.game_id, type(e).__name__, e)
        with conn:
            completed = db.replace_chess_games(conn, [r for r in records if r.game_id in replace])
            inserted = db.insert_chess_games(conn, [r for r in records if r.game_id not in replace])
            if settled:
                done = _parse_years(db.get_state(conn, SOURCE, done_key(account))) | {year}
                db.set_state(conn, SOURCE, done_key(account), ",".join(str(y) for y in sorted(done)))
            else:
                db.set_state(conn, SOURCE, fetched_key(account, year), now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        result.found += inserted
        result.downloaded += inserted
        result.completed += completed
        if completed:
            log.info("  %d partidas traídas antes por GameBot, completadas con los tiempos de la web", completed)
        return written

    @staticmethod
    def _via_gamebot(conn: sqlite3.Connection, ids: set[str]) -> set[str]:
        if not ids:
            return set()
        rows = conn.execute(
            "SELECT game_id FROM chess_games WHERE source = ? AND json_extract(raw_json, '$.via') = 'gamebot'",
            (SOURCE,),
        )
        return {r[0] for r in rows} & ids

    def _fallback(
        self,
        conn: sqlite3.Connection,
        source: FicsSource,
        caller: RetryingCaller,
        result: SyncResult,
        account: str,
        user: str,
    ) -> None:
        """Respaldo: las partidas nuevas por GameBot, una a una, guardando cada
        una al llegar. Un fallo de GameBot solo corta el respaldo."""
        if db.chess_game_count(conn, SOURCE, account) == 0:
            log.warning("ficsgames.org no responde y la BD no tiene partidas de %s: sin respaldo por GameBot.", account)
            return
        log.warning("ficsgames.org no responde: se traen las partidas nuevas por GameBot, sin tiempos por jugada.")
        pacer = caller.pacer

        def is_known(game_id: str) -> bool:
            return bool(db.known_game_ids(conn, SOURCE, [game_id]))

        def on_game(game: GameBotGame) -> None:
            g = FicsGame.from_gamebot(game)
            chess.merge_pgn(self.options.data_dir / g.raw_path(account), {g.game_id: g.pgn}, ID_TAG)
            with conn:
                n = db.insert_chess_games(conn, [g.to_record(account)])
            result.found += n
            result.downloaded += n
            result.via_gamebot += n
            log.info("  GameBot: %s %s - %s %s", g.game_id, g.tags.get("White"), g.tags.get("Black"), g.tags.get("Result"))

        def pause() -> None:
            pacer.sleep(pacer.rng.uniform(*self.options.gamebot_delay))

        try:
            source.gamebot_new(user, is_known, on_game, pause=pause, max_games=self.options.gamebot_max_games)
        except (SourceError, TransientError, OSError) as e:
            log.warning("El respaldo por GameBot se ha cortado (%s); lo traído queda guardado.", e)
        log.info("GameBot: %d partidas nuevas (sin tiempos; se completarán cuando vuelva la web).", result.via_gamebot)

    def _check_total(
        self, conn: sqlite3.Connection | None, source: FicsSource, user: str, account: str, result: SyncResult
    ) -> None:
        f = self._get_finger(source, user)
        result.db_rated = self._rated_in_db(conn, account, result)
        if f is None:
            return
        result.platform_rated = f.rated_in_games_db
        detail = ", ".join(f"{k} {n}" for k, n in f.rated.items())
        if result.db_rated < result.platform_rated:
            log.warning(
                "finger cuenta %d puntuables (%s); en la BD hay %d. Si no cuadra con el tiempo, prueba con --full.",
                result.platform_rated,
                detail,
                result.db_rated,
            )
        else:
            log.info("Recuento: finger %d puntuables (%s) · BD %d.", result.platform_rated, detail, result.db_rated)

    # ---- sin cola ----------------------------------------------------------- #

    def download_phase(self, *args: Any) -> None:
        return None

    def remaining(self, conn: sqlite3.Connection) -> int:
        return 0

    def queued(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return []

    def download(self, source: FicsSource, caller: RetryingCaller, row: sqlite3.Row) -> Any:
        raise AssertionError("FICS no tiene cola de descarga")

    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        return 0.0

    # ---- informes ----------------------------------------------------------- #

    def report_dry_run(self, result: runner.RunResult, queued: list[sqlite3.Row]) -> None:
        assert isinstance(result, SyncResult)
        log.info("")
        log.info("[dry-run] No se ha escrito nada.")
        log.info("Partidas nuevas de %s en FICS: %d", result.account, len(result.would_sync))
        for g in result.would_sync[:20]:
            rec = g.to_record(result.account or "")
            log.info(
                "  %-10s %s  %-10s %s - %s  %s",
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
        years = ", ".join(str(y) for y in result.years) or "-"
        lines = [
            f"Años pedidos       : {len(result.years)} ({years})",
            f"Partidas recibidas : {result.received}",
        ]
        if result.mode == "sync":
            lines.append(f"Ficheros escritos  : {result.files_written}")
        if result.via_gamebot:
            lines.append(f"Por GameBot        : {result.via_gamebot} (sin tiempos por jugada)")
        if result.completed:
            lines.append(f"Completadas (web)  : {result.completed}")
        if result.platform_rated is not None and result.db_rated is not None:
            lines.append(f"finger / BD        : {result.platform_rated} / {result.db_rated} puntuables")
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
    result = runner.run(FicsCollector(options, now), source_factory, sleep=sleep, rng=rng, clock=clock)
    assert isinstance(result, SyncResult)
    return result


def report_summary(result: SyncResult, options: SyncOptions) -> None:
    FicsCollector(options).report_summary(result)
