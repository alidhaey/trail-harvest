"""Hasta dónde llega el listado incremental de actividades (B-014).

Una actividad puede subirse tarde (un reloj que sincroniza días después, una
importación) y quedar por detrás de otras ya conocidas. Por eso el listado, que
va de la más reciente a la más antigua, no para en la primera conocida: vuelve
a mirar los ``OVERLAP_DAYS`` días anteriores a ella.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

OVERLAP_DAYS = 30
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class OverlapWindow:
    """Dice cuándo parar. Se usa una por listado, con las actividades en orden."""

    def __init__(self) -> None:
        self._limit: str | None = None  # sin ninguna conocida, no hay límite

    def passed(self, start_time_utc: str | None, known: bool) -> bool:
        """``True`` si esta actividad, conocida o no, ya queda fuera de la ventana."""
        if start_time_utc is None:
            return False
        if self._limit is None:
            if known:
                # Una fecha futura (reloj mal puesto) no debe adelantar la ventana.
                newest = min(datetime.strptime(start_time_utc, _FORMAT).replace(tzinfo=UTC), datetime.now(UTC))
                self._limit = (newest - timedelta(days=OVERLAP_DAYS)).strftime(_FORMAT)
            return False
        return start_time_utc < self._limit
