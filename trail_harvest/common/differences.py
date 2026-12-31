"""Partidas y actividades guardadas que ya no coinciden con lo que dice su web (F-058).

Cada fuente se compara **solo consigo misma**: lo guardado de Garmin con Garmin,
y lo de Strava con Strava, estén o no enlazadas. Decidir qué fuente es más
fiable es cosa de la consolidación (F-034). El nombre y el deporte de una
actividad los corrige su dueño en la web: se actualizan sin avisar. En lo demás,
si la web da otra versión, se conserva la guardada y se avisa **una vez por diferencia**: aquí se compara, y
en ``sync_state`` (clave ``differences``) se recuerda lo ya avisado. El
recolector anota y ``sync --all`` avisa al terminar.

No se comparan los nombres de los jugadores (una cuenta que cambia de nombre o
se cierra los cambia en todas sus partidas) ni la apertura (la clasifica cada
web, y la revisa).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from . import db

log = logging.getLogger(__name__)

STATE_KEY = "differences"
MAX_LOGGED = 3

# Columna de chess_games → cómo se nombra en el aviso
FIELDS = {
    "result": "el resultado",
    "played_at_utc": "la fecha",
    "time_control": "el ritmo",
    "rated": "si es puntuable",
    "variant": "la variante",
    "my_rating": "tu puntuación",
    "opp_rating": "la puntuación del rival",
}

# Columna de activities → cómo se nombra en el aviso
ACTIVITY_FIELDS = {
    "start_time_utc": "la fecha",
    "start_time_local": "la hora local",
    "distance_m": "la distancia",
    "duration_s": "la duración",
}
# Lo que se actualiza → cómo se nombra en el log, y sus claves en el resumen de Garmin o de Strava
LABELS = {
    "name": ("nombre", ("activityName", "name")),
    "activity_type": ("deporte", ("activityType", "sport_type", "type")),
}
TOLERANCE = 1.0  # metros o segundos: menos es redondeo

_NOT_MOVES = re.compile(r"^\[.*\]\s*$|\{[^}]*\}|\$\d+|\d+\.+|(?:1-0|0-1|1/2-1/2|\*)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Difference:
    fingerprint: str  # de lo que dice la web: si vuelve a cambiar, se avisa otra vez
    text: str


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def moves(pgn: str | None) -> list[str]:
    """Solo las jugadas: sin cabecera, comentarios, tiempos, números ni resultado."""
    return _NOT_MOVES.sub(" ", pgn or "").split()


def compare_games(conn: sqlite3.Connection, source: str, records: Iterable[db.ChessGameRecord]) -> dict[str, Difference]:
    """``game_id → diferencia`` de las partidas ya guardadas. Un dato que la web deja de dar no cuenta."""
    by_id = {r.game_id: r for r in records}
    found: dict[str, Difference] = {}
    columns = ", ".join(["game_id", "pgn", *FIELDS])
    for row in db.select_by_ids(conn, f"SELECT {columns} FROM chess_games WHERE source = ?", source, list(by_id)):
        new = by_id[row["game_id"]]
        changed = {}
        if new.pgn and moves(new.pgn) != moves(row["pgn"]):
            changed["las jugadas"] = moves(new.pgn)
        for column, label in FIELDS.items():
            value = getattr(new, column)
            if value is not None and value != row[column]:
                changed[label] = value
        if changed:
            found[new.game_id] = Difference(fingerprint(changed), game_text(new.game_id, row["played_at_utc"], list(changed)))
    return found


def check(conn: sqlite3.Connection, source: str, service: str, games: Iterable[Any], account: str) -> dict[str, Difference]:
    """Compara partidas del recolector (con ``to_record``) con las guardadas y lo deja en el log."""
    records = []
    for game in games:
        try:
            records.append(game.to_record(account))
        except Exception as e:  # noqa: BLE001 - una partida rara no para el resto, y ya está guardada
            log.debug("%s: no se puede comparar (%s)", game.game_id, type(e).__name__)
    found = compare_games(conn, source, records)
    log_found(found, service)
    return found


class _Activity(Protocol):
    def to_record(self) -> db.ActivityRecord: ...


def compare_activities(
    conn: sqlite3.Connection, source: str, records: Iterable[db.ActivityRecord]
) -> dict[str, Difference]:
    """``activity_id → diferencia`` de las ya guardadas. Un dato que la web deja de dar no cuenta."""
    by_id = {r.activity_id: r for r in records}
    found: dict[str, Difference] = {}
    columns = ", ".join(["activity_id", *ACTIVITY_FIELDS])
    for row in db.select_by_ids(conn, f"SELECT {columns} FROM activities WHERE source = ?", source, list(by_id), "activity_id"):
        new = by_id[row["activity_id"]]
        changed = {}
        for column, label in ACTIVITY_FIELDS.items():
            value, old = getattr(new, column), row[column]
            if value is None or value == old:
                continue
            if isinstance(value, float) and isinstance(old, int | float) and abs(value - old) <= TOLERANCE:
                continue
            changed[label] = value
        if changed:
            day = (row["start_time_local"] or row["start_time_utc"] or "sin fecha")[:10]
            text = f"actividad {new.activity_id} ({day}) · cambios: {', '.join(changed)}"
            found[new.activity_id] = Difference(fingerprint(changed), text)
    return found


def _changed_labels(
    conn: sqlite3.Connection, source: str, records: Iterable[db.ActivityRecord], *, save: bool
) -> list[db.ActivityRecord]:
    """Las que tienen otro nombre o deporte en la web, con lo guardado en todo lo demás."""
    by_id = {r.activity_id: r for r in records}
    out = []
    query = "SELECT activity_id, name, activity_type, summary_json FROM activities WHERE source = ?"
    for row in db.select_by_ids(conn, query, source, list(by_id), "activity_id"):
        new = by_id[row["activity_id"]]
        changed = {c: getattr(new, c) for c in LABELS if getattr(new, c) and getattr(new, c) != row[c]}
        if not changed:
            continue
        summary = json.loads(row["summary_json"])
        for column, value in changed.items():
            label, keys = LABELS[column]
            summary |= {k: new.summary[k] for k in keys if k in new.summary}
            log.info(
                "  %s: %s %s: «%s» → «%s»", new.activity_id, label, "actualizado" if save else "distinto", row[column], value
            )
        out.append(replace(new, summary=summary, **({"name": row["name"], "activity_type": row["activity_type"]} | changed)))
    return out


def check_activities(
    conn: sqlite3.Connection, source: str, service: str, activities: Sequence[_Activity], *, save: bool = True
) -> None:
    """Compara las que se han vuelto a ver en el listado con las guardadas: pone al día el nombre y el
    deporte, y anota lo demás para el aviso."""
    records = [a.to_record() for a in activities]
    found = compare_activities(conn, source, records)
    log_found(found, service)
    renamed = _changed_labels(conn, source, records, save=save)
    if save:
        with conn:
            for r in renamed:
                db.set_labels(
                    conn, source, r.activity_id, name=r.name, activity_type=r.activity_type, summary=r.summary
                )
            record(conn, source, [r.activity_id for r in records], found)


def game_text(game_id: str, played_at_utc: str | None, labels: Sequence[str]) -> str:
    return f"partida {game_id} ({(played_at_utc or 'sin fecha')[:10]}) · cambios: {', '.join(labels)}"


def log_found(found: dict[str, Difference], service: str) -> None:
    texts = [d.text for d in found.values()]
    for text in texts[:MAX_LOGGED]:
        log.warning("  ≠ %s (según %s); se conserva lo guardado", text, service)
    if len(texts) > MAX_LOGGED:
        log.warning("  ≠ … y %d más distintas de lo guardado", len(texts) - MAX_LOGGED)


def _load(conn: sqlite3.Connection, source: str) -> dict[str, dict[str, Any]]:
    try:
        saved = json.loads(db.get_state(conn, source, STATE_KEY) or "{}")
    except ValueError:
        return {}
    return saved if isinstance(saved, dict) else {}


def _save(conn: sqlite3.Connection, source: str, saved: dict[str, dict[str, Any]]) -> None:
    db.set_state(conn, source, STATE_KEY, json.dumps(saved, ensure_ascii=False, sort_keys=True) if saved else None)


def record(conn: sqlite3.Connection, source: str, checked: Iterable[str], found: dict[str, Difference]) -> None:
    """Anota lo encontrado al revisar ``checked``; lo que vuelve a coincidir se olvida. No hace commit."""
    old = _load(conn, source)
    new = {key: value for key, value in old.items() if key not in set(checked)}
    for key, diff in found.items():
        same = old.get(key, {}).get("fingerprint") == diff.fingerprint
        new[key] = {"fingerprint": diff.fingerprint, "text": diff.text, "notified": same and bool(old[key].get("notified"))}
    if new != old:
        _save(conn, source, new)


def pending(conn: sqlite3.Connection, source: str) -> dict[str, str]:
    """``clave → texto`` de lo que aún no se ha avisado."""
    return {key: value["text"] for key, value in _load(conn, source).items() if not value.get("notified")}


def mark_notified(conn: sqlite3.Connection, source: str, keys: Iterable[str]) -> None:
    """No hace commit."""
    saved = _load(conn, source)
    for key in keys:
        if key in saved:
            saved[key]["notified"] = True
    _save(conn, source, saved)
