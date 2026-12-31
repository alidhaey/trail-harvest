"""Resumen de lo nuevo y del total de una fuente, para las notificaciones (F-052).

Antes de cada ``sync`` se anotan los identificadores que ya estaban
(``known_ids``) y, al terminar, ``summarize`` compara. Así «nuevo» es
siempre lo que no había, aunque un ``--full`` vuelva a descargar lo antiguo.
Solo lee la BD.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path

from .common import db

ACTIVITY_SOURCES = ("garmin", "strava")
CHESS_SOURCES = ("lichess", "chesscom", "fics")

# Las enlazadas ya cuentan en la fuente original (hoy, Garmin).
_ACTIVITIES = """
    SELECT activity_id AS id, distance_m, duration_s FROM activities a
    WHERE source = ? AND status = 'done' AND NOT EXISTS (
        SELECT 1 FROM activity_links l WHERE l.source = a.source AND l.activity_id = a.activity_id)
"""
_GAMES = """
    SELECT game_id AS id, account, played_at_utc, my_color, my_result, speed, variant, rated, my_rating, raw_json
    FROM chess_games WHERE source = ? ORDER BY played_at_utc, game_id
"""


def _rows(data_dir: Path, source: str) -> list[sqlite3.Row]:
    path = db.db_path(data_dir)
    if not path.is_file():
        return []
    conn = db.connect(path, readonly=True)
    try:
        return conn.execute(_ACTIVITIES if source in ACTIVITY_SOURCES else _GAMES, (source,)).fetchall()
    finally:
        conn.close()


def known_ids(data_dir: Path, source: str) -> frozenset[str]:
    """Lo que ya está guardado de la fuente. Vacío si no tiene resumen (salud) o aún no hay BD."""
    if source not in ACTIVITY_SOURCES + CHESS_SOURCES:
        return frozenset()
    return frozenset(r["id"] for r in _rows(data_dir, source))


def summarize(data_dir: Path, source: str, before: frozenset[str]) -> tuple[str, ...]:
    """Dos líneas, lo nuevo y el total; ninguna si no hay nada nuevo."""
    if source not in ACTIVITY_SOURCES + CHESS_SOURCES:
        return ()
    rows = _rows(data_dir, source)
    new = [r for r in rows if r["id"] not in before]
    if not new:
        return ()
    if source in ACTIVITY_SOURCES:
        return (f"+{_activities(new)}", f"Total: {_activities(rows, total=True)}")
    return (
        " · ".join([f"+{_plural(len(new), 'partida')}", _results(new), *_ratings(source, rows, before)]),
        f"Total: {_plural(len(rows), 'partida')} · {_results(rows, new)}",
    )


# --------------------------------------------------------------------------- #
# Textos
# --------------------------------------------------------------------------- #


def _number(value: float, decimals: int = 0) -> str:
    return f"{value:,.{decimals}f}".translate(str.maketrans(",.", ".,"))


def _plural(n: int, singular: str) -> str:
    plural = singular + ("es" if singular.endswith("d") else "s")
    return f"{_number(n)} {singular if n == 1 else plural}"


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def _activities(rows: list[sqlite3.Row], total: bool = False) -> str:
    km = sum(r["distance_m"] or 0 for r in rows) / 1000
    seconds = sum(r["duration_s"] or 0 for r in rows)
    parts = [_plural(len(rows), "actividad")]
    if km:
        parts.append(f"{_number(km, 0 if total else 1)} km")
    if seconds:
        parts.append(f"{_number(seconds / 3600)} h" if total and seconds >= 3600 else _duration(seconds))
    return " · ".join(parts)


def _results(rows: list[sqlite3.Row], new: list[sqlite3.Row] | None = None) -> str:
    texts = []
    for result, singular in (("win", "victoria"), ("loss", "derrota"), ("draw", "tablas")):
        n = sum(r["my_result"] == result for r in rows)
        text = f"{_number(n)} tablas" if result == "draw" else _plural(n, singular)
        added = sum(r["my_result"] == result for r in new or ())
        texts.append(text + (f" (+{added})" if added else ""))
    return ", ".join(texts)


# --------------------------------------------------------------------------- #
# Puntuación
# --------------------------------------------------------------------------- #


def _rating_after(source: str, row: sqlite3.Row) -> int | None:
    """Puntuación tras la partida: ``my_rating`` es la de antes en Lichess y FICS, y la de después en Chess.com."""
    rating: int | None = row["my_rating"]
    if source == "chesscom" or rating is None:
        return rating
    if source == "lichess":
        diff = json.loads(row["raw_json"]).get("players", {}).get(row["my_color"], {}).get("ratingDiff")
        return row["my_rating"] + diff if isinstance(diff, int) else None
    return None  # FICS no dice con cuánto se queda


def _ratings(source: str, rows: list[sqlite3.Row], before: frozenset[str]) -> list[str]:
    """Cambio de puntuación por ritmo y variante: ``blitz 1499 → 1491 (−8)``.

    Se omite por correspondencia (las partidas se solapan y el orden de inicio
    no es el de la puntuación) y si llegan partidas anteriores a las guardadas.
    """
    pools: dict[tuple[str, str, str], list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        if r["rated"] and r["speed"] and r["speed"] != "correspondence" and r["played_at_utc"]:
            pools[(r["account"], r["speed"], r["variant"] or "standard")].append(r)
    texts = []
    for (_, speed, variant), games in pools.items():
        flags = [g["id"] not in before for g in games]
        if True not in flags:
            continue
        first = flags.index(True)
        end = _rating_after(source, games[-1])
        if not all(flags[first:]) or end is None:
            continue
        if source == "lichess":
            start = games[first]["my_rating"]
        else:
            start = _rating_after(source, games[first - 1]) if first else None
        name = speed if variant == "standard" else f"{speed} {variant}"
        if start is None:
            texts.append(f"{name} {end}")
        else:
            diff = end - start
            sign = "+" if diff > 0 else "−" if diff < 0 else "±"
            texts.append(f"{name} {start} → {end} ({sign}{abs(diff)})")
    return texts
