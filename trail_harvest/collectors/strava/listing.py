"""Listado de actividades de Strava y detección de duplicados de Garmin.

``GET /athlete/activities`` se recorre con un cursor ``before`` (epoch de
inicio de la actividad más antigua vista + 1 s), no con números de página:
así las actividades nuevas que aparezcan mientras tanto no desplazan nada.
La actividad del borde puede repetirse en la página siguiente; se descarta.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, TypeVar

from ...common import db
from ...common.overlap import OverlapWindow
from .client import StravaSource
from .models import RemoteActivity, garmin_ids_from_external, guess_origin

log = logging.getLogger(__name__)

T = TypeVar("T")
Caller = Callable[[Callable[[], T], str], T]

GARMIN = "garmin"
START_TOLERANCE_S = 60
SAME_START_S = 2
# Si Strava dice que viene de Garmin, se busca más lejos: en natación en
# piscina el inicio puede diferir varios minutos entre las dos plataformas.
GARMIN_ORIGIN_TOLERANCE_S = 900
DURATION_TOLERANCE = 0.05  # 5 %
DURATION_MIN_TOLERANCE_S = 60.0
# Formatos de Garmin que guardan la grabación original (B-009): sin alguno de
# ellos descargado, la actividad de Garmin no sustituye a la de Strava.
GARMIN_ORIGINAL_FORMATS = ("original_zip", "original_fit", "original_gpx", "original_tcx")


@dataclass
class ListingResult:
    new: list[RemoteActivity] = field(default_factory=list)
    known: list[RemoteActivity] = field(default_factory=list)  # las ya guardadas que se han vuelto a ver (F-058)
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

    - Incremental (``full=False``): para al pasar de los
      ``OVERLAP_DAYS`` días anteriores a la primera ya conocida (B-014).
    - ``full``: recorre todo, saltándose las conocidas. ``on_page(nuevas,
      cursor_siguiente)`` permite guardar el progreso página a página.
    - ``since``: para al pasar de esa fecha (el listado va hacia atrás).
    """
    result = ListingResult()
    cursor = before if before is not None else _until_cursor(until)
    seen: set[str] = set()
    window = OverlapWindow()
    while True:
        batch = call(
            partial(source.list_activities, cursor, per_page),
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
            if not full and window.passed(a.start_time_utc, a.activity_id in known):
                stop = True
                break
            if a.activity_id in known:
                result.known.append(a)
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


# Familias de deporte para comparar por hora (B-008, B-018). Palabras clave sobre
# el tipo en minúsculas, en este orden: valen para Strava (``sport_type``,
# CamelCase: ``MountainBikeRide``) y Garmin (``typeKey``: ``indoor_cycling``).
# Cubre todos los tipos de los datos reales (2026-12-23); un tipo sin familia
# no se enlaza por la ventana ampliada (ante la duda, se descarga).
SPORT_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("swim", ("swim",)),
    ("paddle", ("kayak", "canoe", "rafting", "paddl", "rowing")),
    ("ride", ("ride", "cycl", "bik", "velomobile")),
    ("run", ("run",)),
    ("walk", ("walk", "hik")),
    ("strength", ("strength", "weight")),
)


def sport_family(activity_type: str | None) -> str | None:
    """Familia de deporte de un tipo de Strava o de Garmin; ``None`` si no se sabe."""
    text = (activity_type or "").lower()
    for family, keys in SPORT_FAMILIES:
        if any(k in text for k in keys):
            return family
    return None


def _original_available(conn: sqlite3.Connection, garmin_id: str) -> bool:
    return db.has_done_file(conn, GARMIN, garmin_id, GARMIN_ORIGINAL_FORMATS)


def find_garmin_duplicate(conn: sqlite3.Connection, a: RemoteActivity) -> tuple[str, str] | None:
    """``(id de Garmin, método)`` si la actividad de Strava ya está en Garmin.

    1. ``external_id`` = ``garmin_push_<id>[-<id>…]`` y alguno de esos ids
       existe en la BD (en las multideporte, la actividad padre). Ojo:
       ``garmin_ping_<n>`` suele llevar un ``n`` que **no** es el id de la
       actividad, así que este paso no siempre acierta.
    2. Actividades de Garmin que empiezan a ±60 s (±15 min si la de Strava
       viene de Garmin: ``external_id`` ``garmin_*`` o ``device_name``
       Garmin). Se acepta la de inicio más cercano si:
       - empieza en el mismo segundo (±2 s): misma grabación, aunque se haya
         recortado en una de las dos plataformas;
       - o empieza a ±60 s y la duración coincide (±5 %, mínimo ±60 s);
       - o, solo por venir de Garmin (ventana ampliada, B-008): si es del
         mismo deporte (``sport_family``) y es la **única** actividad de
         Garmin en la ventana. Dos actividades seguidas (calentamiento y
         carrera, fuerza y ciclismo) no se distinguen solo por la hora.

       Nunca si se conocen los dos deportes y son de familias distintas,
       aunque empiecen a la vez (B-018): ante la duda, se descarga.

    Solo cuenta una actividad de Garmin **descargada con su original**
    (``done`` y algún ``GARMIN_ORIGINAL_FORMATS`` en ``files``; B-009): si
    no, la de Strava podría ser la única copia y se descarga. Si el
    ``external_id`` señala una actividad de Garmin sin original, no se busca
    otra por hora. ``relink`` la enlaza cuando llegue el original.
    """
    named = [g for g in garmin_ids_from_external(a.external_id) if db.find_by_id(conn, GARMIN, g) is not None]
    for garmin_id in named:
        if _original_available(conn, garmin_id):
            return garmin_id, "external_id"
    if named:
        log.debug("%s: Garmin %s aún sin original descargado; se trata como exclusiva", a.activity_id, named[0])
        return None
    if a.start_time_utc is None:
        return None
    from_garmin = guess_origin(a.raw) == "garmin"
    window = GARMIN_ORIGIN_TOLERANCE_S if from_garmin else START_TOLERANCE_S
    rows = db.find_near_start(conn, GARMIN, _shift(a.start_time_utc, -window), _shift(a.start_time_utc, window))
    target = a.start_epoch or 0
    best: tuple[int, str] | None = None
    family = sport_family(a.activity_type)
    for row in rows:
        start = datetime.strptime(row["start_time_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        gap = abs(int(start.timestamp()) - target)
        garmin_family = sport_family(row["activity_type"])
        if family and garmin_family and family != garmin_family:
            log.debug(
                "%s: Garmin %s a %d s, de otro deporte (%s/%s); no cuenta como duplicado",
                a.activity_id,
                row["activity_id"],
                gap,
                a.activity_type,
                row["activity_type"],
            )
            continue
        strong = gap <= SAME_START_S or (gap <= START_TOLERANCE_S and _durations_match(row["duration_s"], a))
        if not strong:
            if not from_garmin:
                continue
            # Ventana ampliada (B-008): solo la hora y el origen no bastan.
            if family is None or garmin_family is None or len(rows) > 1:
                log.debug(
                    "%s: Garmin %s a %d s, sin evidencia suficiente (deporte %s/%s, %d en la ventana)",
                    a.activity_id,
                    row["activity_id"],
                    gap,
                    a.activity_type,
                    row["activity_type"],
                    len(rows),
                )
                continue
        if not _original_available(conn, row["activity_id"]):
            log.debug(
                "%s: Garmin %s aún sin original descargado; no cuenta como duplicado",
                a.activity_id,
                row["activity_id"],
            )
            continue
        if best is None or gap < best[0]:
            best = (gap, row["activity_id"])
    return (best[1], "start_time") if best else None
