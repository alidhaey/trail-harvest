"""Listado de actividades de Strava y detección de duplicados de Garmin.

``GET /athlete/activities`` se recorre con un cursor ``before`` (epoch de
inicio de la actividad más antigua vista + 1 s), no con números de página:
así las actividades nuevas que aparezcan mientras tanto no desplazan nada.
La actividad del borde puede repetirse en la página siguiente; se descarta.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, TypeVar

from ...common import db
from .client import StravaSource
from .models import RemoteActivity, garmin_id_from_external

T = TypeVar("T")
Caller = Callable[[Callable[[], T], str], T]

GARMIN = "garmin"
START_TOLERANCE_S = 60
DURATION_TOLERANCE = 0.05  # 5 %
DURATION_MIN_TOLERANCE_S = 60.0


@dataclass
class ListingResult:
    new: list[RemoteActivity] = field(default_factory=list)
    pages: int = 0
    exhausted: bool = False  # se llegó al final del histórico


def _until_cursor(until: date | None) -> int | None:
    """``--until`` es fecha local: se pide hasta 2 días después y se filtra en local."""
    if until is None:
        return None
    return int(datetime.combine(until + timedelta(days=2), datetime.min.time(), UTC).timestamp())


def list_new_activities(
    source: StravaSource,
    call: Caller[Any],
    *,
    is_known: Callable[[list[str]], set[str]],
    full: bool,
    per_page: int,
    since: date | None = None,
    until: date | None = None,
    before: int | None = None,
    on_page: Callable[[list[RemoteActivity], int], None] | None = None,
) -> ListingResult:
    """Recorre el listado de la más reciente a la más antigua.

    - Incremental (``full=False``): para en la primera actividad ya conocida.
    - ``full``: recorre todo, saltándose las conocidas. ``on_page(nuevas,
      cursor_siguiente)`` permite guardar el progreso página a página.
    - ``since``: para al pasar de esa fecha (el listado va hacia atrás).
    """
    result = ListingResult()
    cursor = before if before is not None else _until_cursor(until)
    seen: set[str] = set()
    while True:
        batch = call(
            lambda c=cursor: source.list_activities(c, per_page),
            f"listado (página {result.pages + 1})",
        )
        result.pages += 1
        activities = [RemoteActivity.from_api(d) for d in batch]
        fresh = [a for a in activities if a.activity_id not in seen]
        seen.update(a.activity_id for a in fresh)
        if not fresh:
            result.exhausted = True
            return result

        known = is_known([a.activity_id for a in fresh])
        page_new: list[RemoteActivity] = []
        stop = False
        for a in fresh:
            if since is not None and a.local_date is not None and a.local_date < since.isoformat():
                stop = True
                break
            if a.activity_id in known:
                if not full:
                    stop = True
                    break
                continue
            if a.in_range(since, until):
                page_new.append(a)

        epochs = [a.start_epoch for a in activities if a.start_epoch is not None]
        next_cursor = min(epochs) + 1 if epochs else None
        result.new.extend(page_new)
        if on_page is not None and next_cursor is not None:
            on_page(page_new, next_cursor)
        if stop:
            return result
        if len(batch) < per_page or next_cursor is None or (cursor is not None and next_cursor >= cursor):
            result.exhausted = True
            return result
        cursor = next_cursor


# --------------------------------------------------------------------------- #
# Duplicados
# --------------------------------------------------------------------------- #


def _shift(iso_utc: str, seconds: int) -> str:
    dt = datetime.strptime(iso_utc, "%Y-%m-%dT%H:%M:%SZ") + timedelta(seconds=seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _durations_match(garmin_s: float | None, strava: RemoteActivity) -> bool:
    candidates = [d for d in (strava.duration_s, strava.moving_s) if d is not None]
    if garmin_s is None or not candidates:
        return True  # sin duraciones, basta con la hora de inicio
    for d in candidates:
        tolerance = max(DURATION_MIN_TOLERANCE_S, DURATION_TOLERANCE * max(garmin_s, d))
        if abs(garmin_s - d) <= tolerance:
            return True
    return False


def find_garmin_duplicate(conn: sqlite3.Connection, a: RemoteActivity) -> tuple[str, str] | None:
    """``(id de Garmin, método)`` si la actividad de Strava ya está en Garmin.

    1. ``external_id`` con el id de Garmin (``garmin_push_<id>``) y esa
       actividad existe en la BD.
    2. Una actividad de Garmin que empieza a ±60 s y dura lo mismo (±5 %, o
       ±60 s en las cortas). Si hay varias, la de inicio más cercano.
    """
    garmin_id = garmin_id_from_external(a.external_id)
    if garmin_id is not None and db.find_by_id(conn, GARMIN, garmin_id) is not None:
        return garmin_id, "external_id"
    if a.start_time_utc is None:
        return None
    rows = db.find_near_start(
        conn,
        GARMIN,
        _shift(a.start_time_utc, -START_TOLERANCE_S),
        _shift(a.start_time_utc, START_TOLERANCE_S),
    )
    target = a.start_epoch or 0
    best: tuple[int, str] | None = None
    for row in rows:
        if not _durations_match(row["duration_s"], a):
            continue
        start = datetime.strptime(row["start_time_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        gap = abs(int(start.timestamp()) - target)
        if best is None or gap < best[0]:
            best = (gap, row["activity_id"])
    return (best[1], "start_time") if best else None
