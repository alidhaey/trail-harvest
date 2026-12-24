"""Qué se pide a Garmin y cómo se interpreta, sin depender del reloj.

El catálogo es fijo: se piden siempre todos los tipos. Lo que un reloj no
mide llega vacío y se registra como ``no_data``. Aquí no se interpreta el
contenido (se guarda tal cual); solo se mira si trae algo y si una respuesta
nueva perdería datos respecto a la guardada.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

# Garmin rechaza rangos largos (un año da 400; 28 días funcionan).
RANGE_DAYS = 28

DAILY, RANGE, SNAPSHOT = "daily", "range", "snapshot"


@dataclass(frozen=True)
class Metric:
    """``path`` y ``params`` admiten ``{start}`` y ``{end}`` (iguales si se pide un día).

    ``kind``: ``range`` (varios días por petición), ``daily`` (uno por petición)
    o ``snapshot`` (valor actual, sin histórico: solo se pide para ayer).
    ``gate``: tipo por rango que dice si ese día hay algo; si no lo hay, en los
    días antiguos se ahorra la petición.
    """

    name: str
    kind: str
    path: str
    params: tuple[tuple[str, str], ...] = ()
    gate: str | None = None

    def request(self, start: date, end: date) -> tuple[str, dict[str, str]]:
        values = {"start": start.isoformat(), "end": end.isoformat()}
        return self.path.format(**values), {k: v.format(**values) for k, v in self.params}


_START_END = (("startDate", "{start}"), ("endDate", "{end}"))
_DATE = (("date", "{start}"),)

METRICS: tuple[Metric, ...] = (
    Metric("steps", RANGE, "/usersummary-service/stats/steps/daily/{start}/{end}"),
    Metric("stress", RANGE, "/usersummary-service/stats/stress/daily/{start}/{end}"),
    Metric("hydration", RANGE, "/usersummary-service/stats/hydration/daily/{start}/{end}"),
    Metric("daily_summary", RANGE, "/usersummary-service/v2/dailysummaries", _START_END),
    Metric("sleep_summary", RANGE, "/sleep-service/sleep/dailySleepSummariesByDate", _START_END),
    Metric("body_battery", RANGE, "/wellness-service/wellness/bodyBattery/reports/daily", _START_END),
    Metric("hrv_summary", RANGE, "/hrv-service/hrv/daily/{start}/{end}"),
    Metric("vo2_max", RANGE, "/metrics-service/metrics/maxmet/daily/{start}/{end}"),
    Metric("weight", RANGE, "/weight-service/weight/range/{start}/{end}", (("includeAll", "true"),)),
    Metric("wellness_activity", RANGE, "/wellnessactivity-service/activity/summary/range/{start}/{end}"),
    Metric("heart_rate", DAILY, "/wellness-service/wellness/dailyHeartRate", _DATE, gate="daily_summary"),
    Metric("sleep", DAILY, "/sleep-service/sleep/dailySleep", _DATE, gate="sleep_summary"),
    Metric("hrv", DAILY, "/hrv-service/hrv/{start}", gate="hrv_summary"),
    Metric("spo2", DAILY, "/wellness-service/wellness/daily/spo2acclimation/{start}", gate="daily_summary"),
    Metric("fitness_age", DAILY, "/fitnessage-service/fitnessage/v2/{start}", gate="daily_summary"),
    Metric("food", DAILY, "/nutrition-service/food/logs/{start}"),
    Metric("heart_rate_zones", SNAPSHOT, "/biometric-service/heartRateZones/v2"),
)


# --------------------------------------------------------------------------- #
# ¿Trae datos?
# --------------------------------------------------------------------------- #

# Campos que Garmin rellena aunque ese día no haya ninguna medida.
_META = re.compile(
    r"timestamp|date|pk$|^id$|uuid|goal|descriptor|profile|chronological|^from$|^until$|^numof|inmillis|lastsevendays",
    re.IGNORECASE,
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def has_data(value: Any) -> bool:
    """``True`` si hay alguna medida: un número positivo que no sea un metadato.

    Garmin marca la ausencia con 204, listas vacías, ``null``, ceros o números
    negativos, según el tipo.
    """
    if isinstance(value, dict):
        return any(has_data(v) for k, v in value.items() if not _META.search(k))
    if isinstance(value, list):
        # Las series son pares [instante, valor, …]: el instante no es un dato.
        return any(has_data(v[1:]) if isinstance(v, list) else has_data(v) for v in value)
    return _is_number(value) and value > 0


def _filled(values: list[Any]) -> int:
    return sum(any(x is not None for x in v[1:]) if isinstance(v, list) else v is not None for v in values)


def loses_data(old: Any, new: Any) -> bool:
    """``True`` si cambiar ``old`` por ``new`` perdería datos.

    Garmin borra con el tiempo el detalle (p. ej. las muestras de pulso) y deja
    el resumen: la respuesta nueva no está vacía, pero es más pobre.
    """
    if old is None or old == [] or old == {}:
        return False
    if isinstance(old, dict):
        if not isinstance(new, dict):
            return True
        return any(loses_data(v, new.get(k)) for k, v in old.items() if not _META.search(k))
    if isinstance(old, list):
        if not isinstance(new, list) or _filled(new) < _filled(old):
            return True
        return any(loses_data(a, b) for a, b in zip(old, new, strict=False) if isinstance(a, dict))
    return new is None


# --------------------------------------------------------------------------- #
# Reparto por días de una respuesta por rango
# --------------------------------------------------------------------------- #


class UnsplittableError(Exception):
    """No se sabe a qué día corresponde cada fila: hay que pedir día a día."""


def _iso_day(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return None


def _row_day(row: Any) -> str:
    if isinstance(row, dict):
        for candidate in (row, *(v for v in row.values() if isinstance(v, dict))):
            for key in ("calendarDate", "summaryDate", "date"):
                day = _iso_day(candidate.get(key))
                if day is not None:
                    return day
    raise UnsplittableError("fila sin fecha")


def split_by_day(payload: Any) -> dict[str, Any]:
    """``{día: respuesta}``, cada una con la forma que tendría pidiendo solo ese día.

    De un objeto se conserva la lista de filas; los totales del rango (p. ej.
    la media de peso de los 28 días) no son de ningún día y se descartan.
    """
    if payload is None or payload == [] or payload == {}:
        return {}
    key: str | None = None
    rows = payload
    if isinstance(payload, dict):
        lists = [k for k, v in payload.items() if isinstance(v, list)]
        if len(lists) != 1:
            raise UnsplittableError(f"{len(lists)} listas en la respuesta")
        key = lists[0]
        rows = payload[key]
    if not isinstance(rows, list):
        raise UnsplittableError(type(payload).__name__)
    days: dict[str, list[Any]] = {}
    for row in rows:
        days.setdefault(_row_day(row), []).append(row)
    return {day: (r if key is None else {key: r}) for day, r in days.items()}
