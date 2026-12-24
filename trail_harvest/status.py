"""``python -m trail_harvest status`` (F-043): estado global, rápido y en solo lectura.

Resume, sin red y sin escribir nada en la carpeta de datos (ni log, ni lock,
ni ``-wal``): qué hay por fuente, cómo fueron las últimas ejecuciones, si el
``chess.pgn`` está al día, cuándo fue el último backup, cuánto ocupa cada
cosa y qué requiere atención. No calcula sha256 ni revisa la integridad: eso
es ``verify`` (F-040).

Código de salida: 0 siempre que haya podido informar (también si hay cosas
que requieren atención: ``status`` informa, no comprueba), 2 si no hay BD o
las opciones no valen.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

from .common import db
from .common.runner import EXIT_INTERRUPTED, EXIT_OK, EXIT_USAGE
from .verify import ACTIVITY_SOURCES, MAX_ATTEMPTS, SOURCES, held_locks, open_readonly

STATUS_FORMAT = 1
RECENT_RUNS = 10  # ejecuciones por fuente en el JSON y con -v
SYNC_STALE_DAYS = 7  # sin una sync correcta en más días → requiere atención
BACKUP_STALE_DAYS = 30
SPACE_DIRS = ("garmin", "strava", "chess", "logs", "consolidate")

# Mismos textos que el resumen de ``sync --all`` (cli.EXIT_TEXT), sin importar cli.
EXIT_TEXT = {
    0: "ok",
    1: "con fallos (se reintentarán)",
    2: "opciones no válidas",
    3: "falta autenticarse",
    4: "ya había otra ejecución",
    75: "límite o servicio no disponible",
    130: "interrumpido",
}


class StatusError(Exception):
    """No se puede informar (sin BD): código 2."""


@dataclass(frozen=True)
class Context:
    data_dir: Path
    consolidate_dir: Path | None
    backup_dir: Path | None
    now: datetime


# --------------------------------------------------------------------------- #
# Recogida de datos
# --------------------------------------------------------------------------- #


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _run(row: sqlite3.Row, running: bool) -> dict[str, Any]:
    started, finished = _parse_utc(row["started_at"]), _parse_utc(row["finished_at"])
    if row["finished_at"] is None:
        state = "running" if running else "unfinished"
    else:
        state = "ok" if row["exit_code"] == 0 else "failed"
    return {
        "id": row["id"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "duration_s": int((finished - started).total_seconds()) if started and finished else None,
        "state": state,
        "exit_code": row["exit_code"],
        "result": EXIT_TEXT.get(row["exit_code"], "error") if row["exit_code"] is not None else None,
        "stopped_reason": row["stopped_reason"],
        "found": row["found"],
        "downloaded": row["downloaded"],
        "failed": row["failed"],
        "pending_remaining": row["pending_remaining"],
    }


def _runs(conn: sqlite3.Connection, source: str, running: bool) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM sync_runs WHERE source = ? AND mode = 'sync' ORDER BY id DESC LIMIT ?", (source, RECENT_RUNS)
    ).fetchall()
    recent = [_run(r, running and i == 0) for i, r in enumerate(rows)]
    ok = conn.execute(
        "SELECT * FROM sync_runs WHERE source = ? AND mode = 'sync' AND exit_code = 0 ORDER BY id DESC LIMIT 1", (source,)
    ).fetchone()
    total, unfinished = conn.execute(
        "SELECT COUNT(*), SUM(finished_at IS NULL) FROM sync_runs WHERE source = ? AND mode = 'sync'", (source,)
    ).fetchone()
    return {
        "total": total,
        "unfinished": unfinished or 0,
        "last": recent[0] if recent else None,
        "last_ok": _run(ok, False) if ok else None,
        "recent": recent,
    }


def _state(conn: sqlite3.Connection, source: str) -> dict[str, Any]:
    values = dict(conn.execute("SELECT key, value FROM sync_state WHERE source = ?", (source,)).fetchall())
    state: dict[str, Any] = {}
    if "pace_factor" in values:
        try:
            state["pace_factor"] = float(values["pace_factor"])
        except (TypeError, ValueError):
            pass
    if source == "garmin":
        state["backfill_complete"] = values.get("backfill_complete") == "1"
    if source == "fics":
        years = [v for k, v in values.items() if k.startswith("years_done:")]
        state["years_done"] = sum(len([y for y in v.split(",") if y]) for v in years if v)
    return state


def _activities(conn: sqlite3.Connection, source: str, version: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(status = 'done' AND local_path IS NOT NULL) AS downloaded,
               SUM(status = 'done' AND local_path IS NULL) AS without_files,
               SUM(status = 'pending') AS pending,
               SUM(status = 'error') AS error,
               SUM(status = 'error' AND attempts >= ?) AS error_exhausted,
               MAX(start_time_utc) AS newest
          FROM activities WHERE source = ?
        """,
        (MAX_ATTEMPTS, source),
    ).fetchone()
    out = {k: (row[k] or 0) for k in ("total", "downloaded", "without_files", "pending", "error", "error_exhausted")}
    out["newest_start_utc"] = row["newest"]
    if version >= 2:
        if source == "strava":
            out["linked"], out["linked_downloaded"] = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(a.local_path IS NOT NULL), 0) FROM activities a "
                "WHERE a.source = 'strava' AND EXISTS (SELECT 1 FROM activity_links l "
                "WHERE l.source = a.source AND l.activity_id = a.activity_id)"
            ).fetchone()
        elif source == "garmin":
            out["linked_from_strava"] = conn.execute(
                "SELECT COUNT(DISTINCT linked_activity_id) FROM activity_links WHERE linked_source = 'garmin'"
            ).fetchone()[0]
    return out


def _health(conn: sqlite3.Connection) -> dict[str, Any]:
    days, first, last = conn.execute(
        "SELECT COUNT(DISTINCT day), MIN(day), MAX(day) FROM health_metrics WHERE source = 'garmin' AND status = 'data'"
    ).fetchone()
    return {"days_with_data": days, "first_day": first, "last_day": last}


def _games(conn: sqlite3.Connection, source: str) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(json_extract(raw_json, '$.via') = 'gamebot') AS provisional,
               SUM(pgn IS NULL OR TRIM(pgn) = '') AS no_pgn,
               MAX(played_at_utc) AS newest
          FROM chess_games WHERE source = ?
        """,
        (source,),
    ).fetchone()
    return {
        "total": row["total"] or 0,
        "provisional": row["provisional"] or 0,
        "no_pgn": row["no_pgn"] or 0,
        "newest_played_utc": row["newest"],
    }


def _consolidation(conn: sqlite3.Connection, ctx: Context, version: int) -> dict[str, Any]:
    if ctx.consolidate_dir is None or version < 3:
        return {"status": "not_applicable"}
    from .consolidate.chess import PGN_FILENAME, build_chess_pgn, count_games

    path = ctx.consolidate_dir / PGN_FILENAME
    expected = build_chess_pgn(conn)
    out: dict[str, Any] = {"path": str(path), "games_db": expected.games}
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        out["status"] = "missing" if expected.games else "not_applicable"
        return out
    out["games_file"] = count_games(current)
    out["status"] = "up_to_date" if current == expected.data else "stale"
    out["modified_utc"] = datetime.fromtimestamp(path.stat().st_mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return out


def _backup(ctx: Context) -> dict[str, Any]:
    from .backup import MANIFEST_FILENAME, SNAPSHOTS

    if ctx.backup_dir is None:
        return {"status": "not_configured"}
    out: dict[str, Any] = {"dir": str(ctx.backup_dir)}
    snapshots = ctx.backup_dir / SNAPSHOTS
    try:
        names = sorted(p.name for p in snapshots.iterdir() if p.is_dir() and not p.name.startswith("."))
    except FileNotFoundError:
        out["status"] = "unreachable" if not ctx.backup_dir.is_dir() else "none"
        return out
    except OSError as e:
        out["status"], out["error"] = "unreachable", str(e)
        return out
    out["snapshots"] = len(names)
    if not names:
        out["status"] = "none"
        return out
    last = names[-1]
    out["last"] = {"snapshot": last}
    try:
        manifest = json.loads((snapshots / last / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        out["status"], out["error"] = "unreadable", f"{last}/{MANIFEST_FILENAME}: {e}"
        return out
    files = manifest.get("files") or {}
    out["status"] = "ok"
    out["last"].update(
        {
            "created_at": manifest.get("created_at"),
            "schema_version": (manifest.get("database") or {}).get("schema_version"),
            "files_total": files.get("total"),
            "corrupt": len(files.get("corrupt") or []),
            "errors": len(manifest.get("errors") or []),
        }
    )
    return out


def _tree_size(root: Path) -> int:
    total = 0
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def _space(ctx: Context) -> dict[str, int]:
    space = {d: _tree_size(ctx.data_dir / d) for d in SPACE_DIRS if (ctx.data_dir / d).is_dir()}
    db_file = db.db_path(ctx.data_dir)
    space["database"] = sum(
        p.stat().st_size for p in (db_file, Path(f"{db_file}-wal"), Path(f"{db_file}-shm")) if p.is_file()
    )
    baks = [p for p in ctx.data_dir.glob(f"{db.DB_FILENAME}.bak*") if p.is_file()]
    if baks:
        space["database_copies"] = sum(p.stat().st_size for p in baks)
    space["total"] = sum(space.values())
    return space


def _attention(status: dict[str, Any], ctx: Context) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []

    def add(check: str, message: str) -> None:
        items.append({"check": check, "message": message})

    dbinfo = status["database"]
    if dbinfo["schema"] == "newer":
        add("db.schema", f"la BD está en el esquema v{dbinfo['schema_version']}, más nuevo que este código: actualiza trail-harvest")
    limit = ctx.now - timedelta(days=SYNC_STALE_DAYS)
    for source, info in status["sources"].items():
        runs = info.get("runs") or {}
        last = runs.get("last")
        if last and last["state"] == "failed":
            why = f" ({last['stopped_reason']})" if last["stopped_reason"] else ""
            add("sync.failed", f"{source}: la última ejecución terminó {last['result']}{why}")
        elif last and last["state"] == "unfinished":
            add("sync.unfinished", f"{source}: la última ejecución no terminó (¿se cortó?)")
        if runs.get("total"):
            ok = runs.get("last_ok")
            ok_at = _parse_utc(ok["finished_at"]) if ok else None
            if ok_at is None:
                add("sync.never_ok", f"{source}: ninguna ejecución ha terminado bien")
            elif ok_at < limit:
                add("sync.stale", f"{source}: sin una sync correcta desde hace {(ctx.now - ok_at).days} días")
        acts = info.get("activities") or {}
        if acts.get("error_exhausted"):
            add("activities.error_exhausted",
                f"{source}: {acts['error_exhausted']} actividades con {MAX_ATTEMPTS} o más intentos fallidos; sync ya no las reintenta")  # fmt: skip
        games = info.get("games") or {}
        if games.get("no_pgn"):
            add("games.no_pgn", f"{source}: {games['no_pgn']} partidas sin PGN")
    cons = status["consolidation"]
    if cons["status"] == "stale":
        add("consolidate.stale", f"chess.pgn no está al día ({cons.get('games_file')} partidas; la BD da {cons['games_db']}): ejecuta `consolidate`")
    elif cons["status"] == "missing":
        add("consolidate.missing", "no hay chess.pgn: ejecuta `consolidate`")
    bk = status["backup"]
    if bk["status"] == "not_configured":
        add("backup.not_configured", "no hay backup_dir en el fichero de configuración: `backup` no tiene destino por defecto")
    elif bk["status"] == "none":
        add("backup.none", f"no hay ninguna copia en {bk['dir']}")
    elif bk["status"] == "unreadable":
        add("backup.unreadable", f"no se puede leer el manifiesto de la última copia: {bk.get('error')}")
    elif bk["status"] == "ok":
        last = bk["last"]
        when = _parse_utc(last.get("created_at"))
        if when is not None and when < ctx.now - timedelta(days=BACKUP_STALE_DAYS):
            add("backup.stale", f"el último backup es de hace {(ctx.now - when).days} días")
        if last.get("errors") or last.get("corrupt"):
            add("backup.errors", f"el último backup ({last['snapshot']}) terminó con errores: revisa su manifest.json")
    return items


def collect(
    data_dir: Path,
    *,
    sources: Iterable[str] | None = None,
    consolidate_dir: Path | None = None,
    backup_dir: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Todo el estado, como diccionario serializable. No escribe nada. ``StatusError`` si no hay BD."""
    ctx = Context(data_dir, consolidate_dir, backup_dir, now or datetime.now(UTC))
    path = db.db_path(data_dir)
    if not path.is_file():
        raise StatusError(f"no hay BD en {data_dir} ({db.DB_FILENAME})")
    selected = list(sources) if sources else None
    running = held_locks(data_dir)
    conn, immutable = open_readonly(path, writer_active=bool(running))
    try:
        version = db.get_schema_version(conn)
        schema = "current" if version == db.SCHEMA_VERSION else ("older" if version < db.SCHEMA_VERSION else "newer")
        status: dict[str, Any] = {
            "format": STATUS_FORMAT,
            "generated_at": ctx.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data_dir": str(data_dir),
            "database": {
                "schema_version": version,
                "schema": schema,
                "expected_schema_version": db.SCHEMA_VERSION,
                "size_bytes": path.stat().st_size,
                "read_immutable": immutable,
            },
            "running": [p.name for p in running],
            "sources": {},
        }
        if schema != "newer":
            lock_of = {"garmin": ".lock"}
            has_runs = _has_table(conn, "sync_runs")
            has_games = version >= 3
            for source in SOURCES:
                if selected is not None and source not in selected:
                    continue
                info: dict[str, Any] = {"kind": "activities" if source in ACTIVITY_SOURCES else "games"}
                if source in ACTIVITY_SOURCES:
                    info["activities"] = _activities(conn, source, version)
                    present = info["activities"]["total"] > 0
                elif has_games:
                    info["games"] = _games(conn, source)
                    present = info["games"]["total"] > 0
                else:
                    present = False
                is_running = lock_of.get(source, f".lock-{source}") in status["running"]
                if has_runs:
                    info["runs"] = _runs(conn, source, is_running)
                    present = present or info["runs"]["total"] > 0
                info["state"] = _state(conn, source) if has_runs else {}
                if present or selected is not None:
                    status["sources"][source] = info
            if version >= 4 and (selected is None or "garmin" in selected):
                name = "garmin-health"
                health = {
                    "kind": "health",
                    "health": _health(conn),
                    "runs": _runs(conn, name, f".lock-{name}" in status["running"]),
                    "state": _state(conn, name),
                }
                if health["runs"]["total"]:
                    status["sources"][name] = health
            status["consolidation"] = _consolidation(conn, ctx, version)
        else:
            status["consolidation"] = {"status": "not_applicable"}
    finally:
        conn.close()
    status["backup"] = _backup(ctx)
    status["space"] = _space(ctx)
    status["attention"] = _attention(status, ctx)
    return status


# --------------------------------------------------------------------------- #
# Presentación
# --------------------------------------------------------------------------- #


def _human_bytes(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GiB"  # pragma: no cover


def _ago(when: datetime, now: datetime) -> str:
    seconds = max(0, int((now - when).total_seconds()))
    if seconds < 3600:
        return f"hace {seconds // 60} min"
    if seconds < 2 * 86400:
        return f"hace {seconds // 3600} h"
    return f"hace {seconds // 86400} días"


def _when(value: str | None, now: datetime) -> str:
    dt = _parse_utc(value)
    if dt is None:
        return "—"
    return f"{dt.astimezone().strftime('%Y-%m-%d %H:%M')} ({_ago(dt, now)})"


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


STATE_TEXT = {"ok": "ok", "failed": "falló", "unfinished": "sin terminar", "running": "en curso"}


def _run_line(run: dict[str, Any], now: datetime) -> str:
    text = f"{_when(run['started_at'], now)} · {_duration(run['duration_s'])} · {STATE_TEXT[run['state']]}"
    if run["state"] == "failed":
        text += f" ({run['result']}{', ' + run['stopped_reason'] if run['stopped_reason'] else ''})"
    text += f" · {run['found']} nuevas, {run['downloaded']} descargadas"
    if run["failed"]:
        text += f", {run['failed']} fallidas"
    return text


def print_status(status: dict[str, Any], out: TextIO, *, verbose: bool) -> None:
    now = _parse_utc(status["generated_at"]) or datetime.now(UTC)
    w = out.write
    w(f"Estado de {status['data_dir']}\n")
    dbinfo = status["database"]
    schema_text = {"current": "al día", "older": "se migrará en la próxima sync", "newer": "más nuevo que este código"}
    w(f"BD: esquema v{dbinfo['schema_version']} ({schema_text[dbinfo['schema']]}), {_human_bytes(dbinfo['size_bytes'])}\n")
    w(f"Sync en curso: {', '.join(status['running']) if status['running'] else 'no'}\n")

    sources = status["sources"]
    acts = [(s, i["activities"]) for s, i in sources.items() if "activities" in i]
    games = [(s, i["games"]) for s, i in sources.items() if "games" in i]
    if acts:
        w(f"\n{'Actividades':<12}{'total':>7}{'descargadas':>13}{'enlazadas':>11}{'pendientes':>12}{'con error':>11}\n")
        for source, a in acts:
            linked = a.get("linked")
            w(f"  {source:<10}{a['total']:>7}{a['downloaded']:>13}{'—' if linked is None else linked:>11}"
              f"{a['pending']:>12}{a['error']:>11}\n")  # fmt: skip
        for source, a in acts:
            if a.get("linked_downloaded"):
                w(f"  ({source}: {a['linked_downloaded']} enlazadas también tienen sus ficheros: se descargaron "
                  "antes de enlazarse, p. ej. las de una multideporte)\n")  # fmt: skip
    if games:
        w(f"\n{'Partidas':<12}{'total':>7}{'GameBot':>9}{'sin PGN':>9}   última\n")
        for source, g in games:
            last = (g["newest_played_utc"] or "—")[:10]
            w(f"  {source:<10}{g['total']:>7}{g['provisional']:>9}{g['no_pgn']:>9}   {last}\n")

    health = (sources.get("garmin-health") or {}).get("health")
    if health:
        w(f"\nSalud (Garmin): {health['days_with_data']} días con datos")
        w(f", del {health['first_day']} al {health['last_day']}\n" if health["days_with_data"] else "\n")

    with_runs = [(s, i) for s, i in sources.items() if (i.get("runs") or {}).get("total")]
    if with_runs:
        w("\nÚltimas ejecuciones\n")
        for source, info in with_runs:
            runs, state = info["runs"], info["state"]
            notes = []
            if state.get("pace_factor") not in (None, 1.0):
                notes.append(f"ritmo ×{state['pace_factor']:g}")
            if source == "garmin" and state.get("backfill_complete"):
                notes.append("histórico completo")
            if runs["unfinished"]:
                notes.append(f"{runs['unfinished']} sin terminar en total")
            extra = f"  [{'; '.join(notes)}]" if notes else ""
            w(f"  {source:<10}{_run_line(runs['last'], now)}{extra}\n")
            ok = runs["last_ok"]
            if ok and ok["id"] != runs["last"]["id"]:
                w(f"  {'':<10}última correcta: {_when(ok['finished_at'], now)}\n")
            elif not ok:
                w(f"  {'':<10}ninguna correcta\n")
            if verbose:
                for run in runs["recent"][1:]:
                    w(f"  {'':<10}{_run_line(run, now)}\n")

    cons = status["consolidation"]
    cons_text = {
        "up_to_date": f"chess.pgn al día ({cons.get('games_file')} partidas)",
        "stale": f"chess.pgn desactualizado ({cons.get('games_file')} partidas; la BD da {cons.get('games_db')})",
        "missing": "no hay chess.pgn",
        "not_applicable": "nada que consolidar",
    }[cons["status"]]
    w(f"\nConsolidación: {cons_text}\n")

    bk = status["backup"]
    if bk["status"] == "ok":
        last = bk["last"]
        problems = "sin errores" if not (last["errors"] or last["corrupt"]) else f"{last['errors']} errores"
        w(f"Backup: {_when(last['created_at'], now)} · {last['files_total']} ficheros · {problems} · "
          f"{bk['snapshots']} instantáneas en {bk['dir']}\n")  # fmt: skip
    else:
        bk_text = {
            "not_configured": "sin configurar (backup_dir)",
            "unreachable": f"destino no accesible ({bk.get('dir')}: ¿disco sin montar?)",
            "none": f"ninguna copia en {bk.get('dir')}",
            "unreadable": f"no se puede leer el manifiesto ({bk.get('error')})",
        }[bk["status"]]
        w(f"Backup: {bk_text}\n")

    space = status["space"]
    names = {"database": "BD", "database_copies": "copias .bak"}
    parts = [f"{names.get(k, k)} {_human_bytes(v)}" for k, v in space.items() if k != "total"]
    w(f"Espacio: {' · '.join(parts)} · total {_human_bytes(space['total'])}\n")

    attention = status["attention"]
    if attention:
        w("\nRequiere atención:\n")
        for item in attention:
            w(f"  · {item['message']}\n")
    else:
        w("\nRequiere atención: nada.\n")
    w("(La integridad —sha256, huérfanos, enlaces— la comprueba `verify`.)\n")


def run_status(
    data_dir: Path,
    *,
    sources: list[str] | None = None,
    as_json: bool = False,
    verbose: bool = False,
    consolidate_dir: Path | None = None,
    backup_dir: Path | None = None,
    now: datetime | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        status = collect(data_dir, sources=sources, consolidate_dir=consolidate_dir, backup_dir=backup_dir, now=now)
    except StatusError as e:
        err.write(f"status: {e}\n")
        return EXIT_USAGE
    except sqlite3.DatabaseError as e:
        err.write(f"status: no se puede leer la BD: {e} (prueba `verify`)\n")
        return EXIT_USAGE
    except KeyboardInterrupt:
        err.write("status: interrumpido\n")
        return EXIT_INTERRUPTED
    if as_json:
        out.write(json.dumps(status, ensure_ascii=False, indent=2) + "\n")
    else:
        print_status(status, out, verbose=verbose)
    return EXIT_OK
