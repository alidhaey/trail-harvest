"""Índice SQLite compartido por todos los recolectores.

El esquema está versionado con ``PRAGMA user_version``: cada entrada de
``MIGRATIONS`` lleva la BD de la versión ``i`` a la ``i+1``. La app que lee
los datos debe comprobar ``user_version`` antes de consultar.

Convenciones de formato (estables, documentadas en el README):
- Instantes en UTC: ISO 8601 con ``Z`` (``2026-12-12T08:30:00Z``).
- Hora local de la actividad: ISO 8601 sin zona (``2026-12-12T09:30:00``).
- Rutas: relativas a ``--data-dir`` y con ``/`` como separador.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .fsutil import make_private_dir

DB_FILENAME = "trail-harvest.db"
BUSY_TIMEOUT_S = 30.0  # lo que se espera a que otro recolector termine de escribir

MIGRATIONS: list[str] = [
    # --- v1 -----------------------------------------------------------------
    """
    CREATE TABLE activities (
        source            TEXT    NOT NULL,
        activity_id       TEXT    NOT NULL,
        start_time_utc    TEXT,
        start_time_local  TEXT,
        activity_type     TEXT,
        name              TEXT,
        distance_m        REAL,
        duration_s        REAL,
        summary_json      TEXT    NOT NULL,
        local_path        TEXT,
        status            TEXT    NOT NULL DEFAULT 'pending'
                                  CHECK (status IN ('pending', 'done', 'error')),
        error_msg         TEXT,
        attempts          INTEGER NOT NULL DEFAULT 0,
        first_seen_at     TEXT    NOT NULL,
        last_attempt_at   TEXT,
        downloaded_at     TEXT,
        PRIMARY KEY (source, activity_id)
    );
    CREATE INDEX idx_activities_status ON activities (source, status);
    CREATE INDEX idx_activities_start  ON activities (source, start_time_utc);

    CREATE TABLE files (
        source       TEXT    NOT NULL,
        activity_id  TEXT    NOT NULL,
        format       TEXT    NOT NULL,
        rel_path     TEXT,
        size_bytes   INTEGER,
        sha256       TEXT,
        status       TEXT    NOT NULL CHECK (status IN ('done', 'unavailable')),
        created_at   TEXT    NOT NULL,
        PRIMARY KEY (source, activity_id, format),
        FOREIGN KEY (source, activity_id)
            REFERENCES activities (source, activity_id) ON DELETE CASCADE
    );

    CREATE TABLE sync_runs (
        id                 INTEGER PRIMARY KEY AUTOINCREMENT,
        source             TEXT    NOT NULL,
        started_at         TEXT    NOT NULL,
        finished_at        TEXT,
        mode               TEXT    NOT NULL CHECK (mode IN ('dry-run', 'sync')),
        found              INTEGER NOT NULL DEFAULT 0,
        downloaded         INTEGER NOT NULL DEFAULT 0,
        failed             INTEGER NOT NULL DEFAULT 0,
        pending_remaining  INTEGER,
        stopped_reason     TEXT,
        exit_code          INTEGER,
        args_json          TEXT
    );

    CREATE TABLE sync_state (
        source      TEXT NOT NULL,
        key         TEXT NOT NULL,
        value       TEXT,
        updated_at  TEXT NOT NULL,
        PRIMARY KEY (source, key)
    );
    """,
    # --- v2: enlaces entre fuentes (F-014) y origen de la grabación ------------
    """
    ALTER TABLE activities ADD COLUMN origin TEXT;

    CREATE TABLE activity_links (
        source              TEXT NOT NULL,
        activity_id         TEXT NOT NULL,
        linked_source       TEXT NOT NULL,
        linked_activity_id  TEXT NOT NULL,
        method              TEXT NOT NULL
                                 CHECK (method IN ('external_id', 'start_time', 'manual')),
        created_at          TEXT NOT NULL,
        PRIMARY KEY (source, activity_id, linked_source, linked_activity_id),
        FOREIGN KEY (source, activity_id)
            REFERENCES activities (source, activity_id) ON DELETE CASCADE,
        FOREIGN KEY (linked_source, linked_activity_id)
            REFERENCES activities (source, activity_id) ON DELETE CASCADE
    );
    CREATE INDEX idx_links_target ON activity_links (linked_source, linked_activity_id);
    """,
    # --- v3: partidas de ajedrez (F-009) ---------------------------------------
    """
    CREATE TABLE chess_games (
        source         TEXT    NOT NULL,
        game_id        TEXT    NOT NULL,
        account        TEXT    NOT NULL,
        played_at_utc  TEXT,
        white          TEXT,
        black          TEXT,
        my_color       TEXT    CHECK (my_color IN ('white', 'black')),
        result         TEXT,
        my_result      TEXT    CHECK (my_result IN ('win', 'draw', 'loss')),
        speed          TEXT,
        time_control   TEXT,
        rated          INTEGER CHECK (rated IN (0, 1)),
        variant        TEXT,
        eco            TEXT,
        opening        TEXT,
        my_rating      INTEGER,
        opp_rating     INTEGER,
        url            TEXT,
        pgn            TEXT,
        raw_json       TEXT    NOT NULL,
        raw_path       TEXT,
        fetched_at     TEXT    NOT NULL,
        PRIMARY KEY (source, game_id)
    );
    CREATE INDEX idx_chess_played ON chess_games (source, account, played_at_utc);
    """,
    # --- v4: índice de los datos diarios de salud (F-048), sin ningún valor ------
    """
    CREATE TABLE health_files (
        source      TEXT    NOT NULL,
        day         TEXT    NOT NULL,
        rel_path    TEXT    NOT NULL,
        size_bytes  INTEGER NOT NULL,
        sha256      TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL,
        PRIMARY KEY (source, day)
    );

    CREATE TABLE health_metrics (
        source      TEXT NOT NULL,
        day         TEXT NOT NULL,
        metric      TEXT NOT NULL,
        status      TEXT NOT NULL CHECK (status IN ('data', 'no_data', 'unavailable')),
        checked_at  TEXT NOT NULL,
        PRIMARY KEY (source, day, metric),
        FOREIGN KEY (source, day) REFERENCES health_files (source, day) ON DELETE CASCADE
    );
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)


class SchemaTooNewError(RuntimeError):
    """La BD fue creada por una versión más nueva del código."""


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def db_path(data_dir: Path) -> Path:
    return data_dir / DB_FILENAME


def _use_wal(conn: sqlite3.Connection) -> None:
    """Pasa la BD a WAL. SQLite no espera aquí si otro proceso la está usando: se reintenta (B-023)."""
    deadline = time.monotonic() + BUSY_TIMEOUT_S
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    """Abre la BD. En ``readonly`` no se crea ni se modifica nada."""
    if readonly:
        # En modo WAL, incluso una conexión de solo lectura crea -wal/-shm.
        # Si no existe -wal no hay ningún escritor activo y podemos abrir como
        # "immutable" (no toca nada en disco). Si existe, un escritor está
        # trabajando: abrimos en ro normal, que reutiliza esos ficheros.
        wal = path.with_name(path.name + "-wal")
        flags = "mode=ro" if wal.exists() else "mode=ro&immutable=1"
        conn = sqlite3.connect(f"file:{path}?{flags}", uri=True)
    else:
        make_private_dir(path.parent)
        conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_S)
        # WAL: la app puede leer mientras el recolector escribe.
        _use_wal(conn)
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Aplica las migraciones pendientes. Devuelve la versión final.

    Dos recolectores pueden llegar aquí a la vez: el primero reserva la BD y
    el otro espera y vuelve a mirar la versión (B-023).
    """
    current = get_schema_version(conn)
    if current > SCHEMA_VERSION:
        raise SchemaTooNewError(
            f"La BD está en la versión {current} del esquema y este código "
            f"solo conoce hasta la {SCHEMA_VERSION}. Actualiza trail-harvest."
        )
    while current < SCHEMA_VERSION:
        # Cada migración es su propia transacción. Sin executescript: haría un
        # COMMIT antes de empezar y soltaría la reserva.
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = get_schema_version(conn)
            if current < SCHEMA_VERSION:
                for statement in _statements(MIGRATIONS[current]):
                    conn.execute(statement)
                current += 1
                conn.execute(f"PRAGMA user_version = {current}")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    return current


def _statements(script: str) -> list[str]:
    """Las sentencias de un script SQL, una a una."""
    out, pending = [], ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            out.append(pending)
            pending = ""
    return [*out, pending] if pending.strip() else out


# --------------------------------------------------------------------------- #
# Registros
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ActivityRecord:
    source: str
    activity_id: str
    start_time_utc: str | None
    start_time_local: str | None
    activity_type: str | None
    name: str | None
    distance_m: float | None
    duration_s: float | None
    summary: dict[str, Any]
    origin: str | None = None  # quién grabó la actividad, si se sabe (v2)


@dataclass(frozen=True)
class FileRecord:
    format: str
    rel_path: str | None
    size_bytes: int | None
    sha256: str | None
    status: str  # 'done' | 'unavailable'


@dataclass(frozen=True)
class ChessGameRecord:
    """Una partida de ajedrez (v3). ``common/chess.py`` ayuda a rellenarla."""

    source: str  # 'lichess' | 'chesscom' | 'fics'
    game_id: str
    account: str  # cuenta propia con la que se descargó
    played_at_utc: str | None
    white: str | None
    black: str | None
    my_color: str | None  # 'white' | 'black'
    result: str | None  # '1-0' | '0-1' | '1/2-1/2' | '*'
    my_result: str | None  # 'win' | 'draw' | 'loss'; None si no terminó
    speed: str | None  # bullet, blitz, rapid, classical, correspondence…
    time_control: str | None  # tal cual la plataforma: '300+3', '1/86400'…
    rated: bool | None
    variant: str | None
    eco: str | None
    opening: str | None
    my_rating: int | None
    opp_rating: int | None
    url: str | None
    pgn: str | None
    raw: dict[str, Any]
    raw_path: str | None = None  # fichero en bruto, relativo a data-dir


# --------------------------------------------------------------------------- #
# Actividades
# --------------------------------------------------------------------------- #


def known_ids(conn: sqlite3.Connection, source: str, ids: Sequence[str]) -> set[str]:
    """Subconjunto de ``ids`` que ya está en la BD (en cualquier estado)."""
    if not ids:
        return set()
    found: set[str] = set()
    # SQLite limita el número de parámetros: troceamos.
    for i in range(0, len(ids), 500):
        chunk = list(ids[i : i + 500])
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"SELECT activity_id FROM activities WHERE source = ? AND activity_id IN ({marks})",
            [source, *chunk],
        )
        found.update(row[0] for row in rows)
    return found


def insert_pending(
    conn: sqlite3.Connection,
    records: Iterable[ActivityRecord],
    now: str | None = None,
    *,
    status: str = "pending",
) -> int:
    """Registra actividades nuevas como ``pending``. Ignora las ya conocidas.

    ``status="done"`` registra actividades que no hay que descargar (p. ej.
    duplicados de otra fuente, ver ``activity_links``).

    No hace commit: el llamador decide la transacción.
    """
    now = now or utc_now_iso()
    downloaded_at = now if status == "done" else None
    inserted = 0
    for r in records:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO activities (
                source, activity_id, start_time_utc, start_time_local,
                activity_type, name, distance_m, duration_s, summary_json,
                origin, status, first_seen_at, downloaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r.source,
                r.activity_id,
                r.start_time_utc,
                r.start_time_local,
                r.activity_type,
                r.name,
                r.distance_m,
                r.duration_s,
                json.dumps(r.summary, ensure_ascii=False, sort_keys=True),
                r.origin,
                status,
                now,
                downloaded_at,
            ),
        )
        inserted += cur.rowcount
    return inserted


def add_link(
    conn: sqlite3.Connection,
    source: str,
    activity_id: str,
    linked_source: str,
    linked_activity_id: str,
    method: str,
    now: str | None = None,
) -> None:
    """Registra que dos actividades son la misma. No hace commit."""
    conn.execute(
        """
        INSERT OR IGNORE INTO activity_links (source, activity_id, linked_source,
                                              linked_activity_id, method, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (source, activity_id, linked_source, linked_activity_id, method, now or utc_now_iso()),
    )


def set_origin(conn: sqlite3.Connection, source: str, activity_id: str, origin: str | None) -> None:
    """Actualiza el origen probable de una actividad. No hace commit."""
    conn.execute(
        "UPDATE activities SET origin = ? WHERE source = ? AND activity_id = ?",
        (origin, source, activity_id),
    )


def set_labels(
    conn: sqlite3.Connection, source: str, activity_id: str, *, name: str | None, activity_type: str | None, summary: dict[str, Any]
) -> None:
    """Pone al día el nombre y el deporte, que se corrigen en la web (F-058). No hace commit."""
    conn.execute(
        "UPDATE activities SET name = ?, activity_type = ?, summary_json = ? WHERE source = ? AND activity_id = ?",
        (name, activity_type, json.dumps(summary, ensure_ascii=False, sort_keys=True), source, activity_id),
    )


def find_by_id(conn: sqlite3.Connection, source: str, activity_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM activities WHERE source = ? AND activity_id = ?", (source, activity_id)
    ).fetchone()
    return row


def has_done_file(
    conn: sqlite3.Connection, source: str, activity_id: str, formats: Sequence[str]
) -> bool:
    """``True`` si la actividad está ``done`` y tiene en ``files`` alguno de
    ``formats`` en estado ``done`` (no comprueba el disco: eso es de ``verify``)."""
    marks = ",".join("?" * len(formats))
    row = conn.execute(
        f"""
        SELECT 1 FROM activities a
          JOIN files f ON f.source = a.source AND f.activity_id = a.activity_id
         WHERE a.source = ? AND a.activity_id = ? AND a.status = 'done'
           AND f.status = 'done' AND f.format IN ({marks})
         LIMIT 1
        """,
        (source, activity_id, *formats),
    ).fetchone()
    return row is not None


def find_near_start(
    conn: sqlite3.Connection, source: str, start_from_utc: str, start_to_utc: str
) -> list[sqlite3.Row]:
    """Actividades de ``source`` que empiezan entre dos instantes ISO ``Z`` (incluidos)."""
    return list(
        conn.execute(
            """
            SELECT * FROM activities
             WHERE source = ? AND start_time_utc BETWEEN ? AND ?
             ORDER BY start_time_utc
            """,
            (source, start_from_utc, start_to_utc),
        )
    )


def _queue_where(
    since: date | None, until: date | None
) -> tuple[str, list[Any]]:
    clauses = ["source = ?", "(status = 'pending' OR (status = 'error' AND attempts < ?))"]
    params: list[Any] = []
    day = "substr(coalesce(start_time_local, start_time_utc), 1, 10)"
    if since is not None:
        clauses.append(f"{day} >= ?")
        params.append(since.isoformat())
    if until is not None:
        clauses.append(f"{day} <= ?")
        params.append(until.isoformat())
    return " AND ".join(clauses), params


def queue(
    conn: sqlite3.Connection,
    source: str,
    *,
    max_attempts: int,
    limit: int | None = None,
    since: date | None = None,
    until: date | None = None,
) -> list[sqlite3.Row]:
    """Actividades por descargar (pendientes y errores reintentables),
    de la más reciente a la más antigua."""
    where, extra = _queue_where(since, until)
    sql = f"SELECT * FROM activities WHERE {where} ORDER BY start_time_utc DESC, activity_id DESC"
    params: list[Any] = [source, max_attempts, *extra]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return list(conn.execute(sql, params))


def queue_count(
    conn: sqlite3.Connection,
    source: str,
    *,
    max_attempts: int,
    since: date | None = None,
    until: date | None = None,
) -> int:
    where, extra = _queue_where(since, until)
    row = conn.execute(
        f"SELECT COUNT(*) FROM activities WHERE {where}", [source, max_attempts, *extra]
    ).fetchone()
    return int(row[0])


def mark_done(
    conn: sqlite3.Connection,
    source: str,
    activity_id: str,
    *,
    local_path: str,
    files: Sequence[FileRecord],
    now: str | None = None,
) -> None:
    """Marca la actividad como ``done`` y registra sus ficheros, en una transacción."""
    now = now or utc_now_iso()
    with conn:
        conn.execute(
            "DELETE FROM files WHERE source = ? AND activity_id = ?", (source, activity_id)
        )
        conn.executemany(
            """
            INSERT INTO files (source, activity_id, format, rel_path, size_bytes,
                               sha256, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (source, activity_id, f.format, f.rel_path, f.size_bytes, f.sha256, f.status, now)
                for f in files
            ],
        )
        conn.execute(
            """
            UPDATE activities
               SET status = 'done', error_msg = NULL, local_path = ?,
                   attempts = attempts + 1, last_attempt_at = ?, downloaded_at = ?
             WHERE source = ? AND activity_id = ?
            """,
            (local_path, now, now, source, activity_id),
        )


def add_files(
    conn: sqlite3.Connection,
    source: str,
    activity_id: str,
    files: Sequence[FileRecord],
    *,
    now: str | None = None,
) -> None:
    """Añade (o sustituye) ficheros de una actividad sin tocar los demás ni su estado.

    Para mantenimiento local (F-020): ``mark_done`` rehace la lista entera y
    cuenta un intento; aquí solo cambian las filas de los formatos dados.
    """
    now = now or utc_now_iso()
    with conn:
        conn.executemany(
            """
            INSERT INTO files (source, activity_id, format, rel_path, size_bytes,
                               sha256, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, activity_id, format) DO UPDATE SET
                rel_path = excluded.rel_path, size_bytes = excluded.size_bytes,
                sha256 = excluded.sha256, status = excluded.status,
                created_at = excluded.created_at
            """,
            [
                (source, activity_id, f.format, f.rel_path, f.size_bytes, f.sha256, f.status, now)
                for f in files
            ],
        )


def mark_linked(
    conn: sqlite3.Connection,
    source: str,
    activity_id: str,
    linked_source: str,
    linked_activity_id: str,
    method: str,
    now: str | None = None,
) -> None:
    """Una actividad de la cola resulta ser un duplicado: se enlaza y queda
    ``done`` sin ficheros (``local_path`` NULL), en una transacción."""
    now = now or utc_now_iso()
    with conn:
        add_link(conn, source, activity_id, linked_source, linked_activity_id, method, now)
        conn.execute(
            """
            UPDATE activities
               SET status = 'done', error_msg = NULL, local_path = NULL, downloaded_at = ?
             WHERE source = ? AND activity_id = ?
            """,
            (now, source, activity_id),
        )


def mark_error(
    conn: sqlite3.Connection,
    source: str,
    activity_id: str,
    message: str,
    now: str | None = None,
) -> None:
    now = now or utc_now_iso()
    with conn:
        conn.execute(
            """
            UPDATE activities
               SET status = 'error', error_msg = ?, attempts = attempts + 1,
                   last_attempt_at = ?
             WHERE source = ? AND activity_id = ?
            """,
            (message[:2000], now, source, activity_id),
        )


# --------------------------------------------------------------------------- #
# Partidas de ajedrez (v3)
# --------------------------------------------------------------------------- #

_CHESS_COLUMNS = (
    "source", "game_id", "account", "played_at_utc", "white", "black", "my_color",
    "result", "my_result", "speed", "time_control", "rated", "variant", "eco",
    "opening", "my_rating", "opp_rating", "url", "pgn", "raw_json", "raw_path",
    "fetched_at",
)  # fmt: skip


def insert_chess_games(
    conn: sqlite3.Connection, records: Iterable[ChessGameRecord], now: str | None = None
) -> int:
    """Registra partidas nuevas. Ignora las ya conocidas (idempotente por
    ``(source, game_id)``): una partida terminada no cambia. No hace commit.
    Devuelve cuántas se han insertado."""
    now = now or utc_now_iso()
    rows = [
        (
            r.source, r.game_id, r.account, r.played_at_utc, r.white, r.black,
            r.my_color, r.result, r.my_result, r.speed, r.time_control,
            None if r.rated is None else int(r.rated), r.variant, r.eco,
            r.opening, r.my_rating, r.opp_rating, r.url, r.pgn,
            json.dumps(r.raw, ensure_ascii=False, sort_keys=True), r.raw_path, now,
        )  # fmt: skip
        for r in records
    ]
    if not rows:
        return 0
    before = conn.total_changes
    # ON CONFLICT y no INSERT OR IGNORE: este también descartaría en silencio
    # las filas que no cumplen un CHECK (un error de conversión se perdería).
    conn.executemany(
        f"INSERT INTO chess_games ({', '.join(_CHESS_COLUMNS)}) "
        f"VALUES ({', '.join('?' * len(_CHESS_COLUMNS))}) "
        "ON CONFLICT (source, game_id) DO NOTHING",
        rows,
    )
    return conn.total_changes - before


def replace_chess_games(
    conn: sqlite3.Connection, records: Sequence[ChessGameRecord], now: str | None = None
) -> int:
    """Sustituye partidas ya guardadas por una versión mejor (p. ej. FICS: la
    de la web, con tiempos, en lugar de la de GameBot; F-032). Borra e inserta
    cada ``(source, game_id)``. No hace commit. Devuelve cuántas."""
    for r in records:
        conn.execute("DELETE FROM chess_games WHERE source = ? AND game_id = ?", (r.source, r.game_id))
    return insert_chess_games(conn, records, now)


def select_by_ids(
    conn: sqlite3.Connection, query: str, source: str, ids: Sequence[str], id_column: str = "game_id"
) -> list[sqlite3.Row]:
    """Filas de ``chess_games`` (o de otra tabla, con su ``id_column``) con esos ids. ``query`` acaba en ``WHERE source = ?``."""
    rows: list[sqlite3.Row] = []
    for i in range(0, len(ids), 500):
        chunk = list(ids[i : i + 500])
        marks = ", ".join("?" * len(chunk))
        rows += conn.execute(f"{query} AND {id_column} IN ({marks})", (source, *chunk)).fetchall()
    return rows


def known_game_ids(conn: sqlite3.Connection, source: str, ids: Sequence[str]) -> set[str]:
    """Subconjunto de ``ids`` que ya está en ``chess_games``."""
    if not ids:
        return set()
    found: set[str] = set()
    for i in range(0, len(ids), 500):
        chunk = list(ids[i : i + 500])
        marks = ", ".join("?" * len(chunk))
        found.update(
            row[0]
            for row in conn.execute(
                f"SELECT game_id FROM chess_games WHERE source = ? AND game_id IN ({marks})",
                (source, *chunk),
            )
        )
    return found


def chess_game_count(
    conn: sqlite3.Connection, source: str, account: str | None = None, *, rated: bool | None = None
) -> int:
    """Partidas de ``source`` (y de ``account``; solo puntuables o amistosas con ``rated``)."""
    sql = "SELECT COUNT(*) FROM chess_games WHERE source = ?"
    params: list[str | int] = [source]
    if account is not None:
        sql += " AND account = ?"
        params.append(account)
    if rated is not None:
        sql += " AND rated = ?"
        params.append(int(rated))
    return int(conn.execute(sql, params).fetchone()[0])


# --------------------------------------------------------------------------- #
# Ejecuciones y estado
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class HealthFile:
    """Fichero con los datos de salud de un día (v4)."""

    source: str
    day: str
    rel_path: str
    size_bytes: int
    sha256: str


def save_health_day(
    conn: sqlite3.Connection,
    source: str,
    day: str,
    record: HealthFile,
    statuses: dict[str, str],
    checked_at: str,
) -> None:
    """Registra el fichero del día y el estado de cada tipo pedido."""
    with conn:
        conn.execute(
            """
            INSERT INTO health_files (source, day, rel_path, size_bytes, sha256, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, day) DO UPDATE SET rel_path = excluded.rel_path,
                size_bytes = excluded.size_bytes, sha256 = excluded.sha256, updated_at = excluded.updated_at
              WHERE excluded.sha256 <> health_files.sha256
            """,
            (source, day, record.rel_path, record.size_bytes, record.sha256, checked_at),
        )
        conn.executemany(
            """
            INSERT INTO health_metrics (source, day, metric, status, checked_at) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (source, day, metric) DO UPDATE SET status = excluded.status, checked_at = excluded.checked_at
            """,
            [(source, day, metric, status, checked_at) for metric, status in sorted(statuses.items())],
        )


def start_run(
    conn: sqlite3.Connection, source: str, mode: str, args: dict[str, Any]
) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO sync_runs (source, started_at, mode, args_json) VALUES (?, ?, ?, ?)",
            (source, utc_now_iso(), mode, json.dumps(args, sort_keys=True, default=str)),
        )
    return int(cur.lastrowid or 0)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    found: int,
    downloaded: int,
    failed: int,
    pending_remaining: int | None,
    stopped_reason: str | None,
    exit_code: int,
) -> None:
    with conn:
        conn.execute(
            """
            UPDATE sync_runs
               SET finished_at = ?, found = ?, downloaded = ?, failed = ?,
                   pending_remaining = ?, stopped_reason = ?, exit_code = ?
             WHERE id = ?
            """,
            (
                utc_now_iso(),
                found,
                downloaded,
                failed,
                pending_remaining,
                stopped_reason,
                exit_code,
                run_id,
            ),
        )


STATE_FAILED_TYPES = "failed_types"  # tipos que fallaron en la última ejecución (garmin-health)


def get_state(conn: sqlite3.Connection, source: str, key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM sync_state WHERE source = ? AND key = ?", (source, key)
    ).fetchone()
    return None if row is None else row[0]


def set_state(conn: sqlite3.Connection, source: str, key: str, value: str | None) -> None:
    """Guarda (o borra, con ``None``) una clave. No hace commit."""
    if value is None:
        conn.execute("DELETE FROM sync_state WHERE source = ? AND key = ?", (source, key))
    else:
        conn.execute(
            """
            INSERT INTO sync_state (source, key, value, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT (source, key) DO UPDATE SET value = excluded.value,
                                                    updated_at = excluded.updated_at
            """,
            (source, key, value, utc_now_iso()),
        )
