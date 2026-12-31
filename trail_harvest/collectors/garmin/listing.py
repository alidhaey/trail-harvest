"""Paginación del listado de actividades remotas."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from functools import partial
from typing import Any, TypeVar

from ...common.overlap import OverlapWindow
from .client import GarminSource
from .models import RemoteActivity

log = logging.getLogger(__name__)

T = TypeVar("T")
Caller = Callable[[Callable[[], T], str], T]

# Tope de seguridad: 2000 páginas x 50 = 100.000 actividades.
MAX_PAGES = 2000


@dataclass
class ListingResult:
    new: list[RemoteActivity] = field(default_factory=list)
    known: list[RemoteActivity] = field(default_factory=list)  # las ya guardadas que se han vuelto a ver (F-058)
    pages: int = 0
    next_start: int = 0
    reached_known: bool = False  # parada incremental
    exhausted: bool = False  # se llegó al final del histórico


def list_new_activities(
    source: GarminSource,
    call: Caller[Any],
    *,
    is_known: Callable[[list[str]], set[str]],
    full: bool,
    page_size: int,
    since: date | None = None,
    until: date | None = None,
    start: int = 0,
    stop_at_known: bool | None = None,
    on_page: Callable[[list[RemoteActivity], int], None] | None = None,
) -> ListingResult:
    """Recorre el listado desde ``start`` (0 = la más reciente).

    - Incremental (``full=False``): para al pasar de los
      ``OVERLAP_DAYS`` días anteriores a la primera conocida (B-014).
    - ``full``: recorre hasta el final, saltando las conocidas.

    ``on_page(nuevas_de_la_pagina, siguiente_offset)`` se llama tras cada
    página; permite hacer commit por página en el modo ``full``.
    """
    if stop_at_known is None:
        stop_at_known = not full
    result = ListingResult(next_start=start)
    window = OverlapWindow()
    offset = start
    for _ in range(MAX_PAGES):
        page = call(
            partial(source.list_activities, offset, page_size, since, until),
            f"listado (desde {offset})",
        )
        result.pages += 1
        if not page:
            result.exhausted = True
            break

        parsed: list[RemoteActivity] = []
        for item in page:
            try:
                parsed.append(RemoteActivity.from_api(item))
            except ValueError as e:
                log.warning("Entrada del listado ignorada: %s", e)
        known = is_known([a.activity_id for a in parsed])

        page_new: list[RemoteActivity] = []
        for activity in parsed:
            is_old = activity.activity_id in known
            if stop_at_known and window.passed(activity.start_time_utc, is_old):
                result.reached_known = True
                break
            if is_old:
                result.known.append(activity)
                continue
            if activity.in_range(since, until):
                page_new.append(activity)

        offset += len(page)
        result.next_start = offset
        result.new.extend(page_new)
        log.debug(
            "Página %d: %d actividades, %d nuevas", result.pages, len(page), len(page_new)
        )
        if on_page is not None:
            on_page(page_new, offset)
        if result.reached_known:
            break
        if len(page) < page_size:
            result.exhausted = True
            break
    else:
        log.warning("Alcanzado el máximo de %d páginas; se continuará en otra ejecución", MAX_PAGES)

    return result
