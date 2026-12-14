"""Utilidades comunes de los recolectores de ajedrez (F-009).

Lichess, Chess.com y FICS dan las partidas en formatos distintos, pero
todas acaban en la tabla ``chess_games`` (``db.ChessGameRecord``) y en
ficheros en bruto con el mismo layout:

    <data-dir>/chess/<plataforma>/<cuenta>/YYYY/MM.<ext>

- ``YYYY/MM`` es un mes **UTC**: en Lichess, el del inicio de la partida;
  en Chess.com, el de su **fin**, que es el mes del archivo en que la
  publica (una partida por correspondencia puede empezar meses antes).
- ``<cuenta>`` va en minúsculas: en las tres plataformas el nombre de
  usuario no distingue mayúsculas.
- ``<ext>``: ``ndjson`` (Lichess: una partida por línea, tal cual llega del
  *stream*), ``json`` (Chess.com: la respuesta del archivo mensual) o ``pgn``
  (FICS: las partidas del mes en PGN, ordenadas por inicio; ``merge_pgn``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from .fsutil import atomic_write_bytes

CHESS_DIR = "chess"

WHITE, BLACK = "white", "black"
WIN, DRAW, LOSS = "win", "draw", "loss"

# Resultado en notación PGN → ganador (None = tablas)
_PGN_WINNER = {"1-0": WHITE, "0-1": BLACK, "1/2-1/2": None}


def my_color(account: str, white: str | None, black: str | None) -> str | None:
    """Color con el que jugó ``account`` (sin distinguir mayúsculas), o ``None``."""
    me = account.casefold()
    if white is not None and white.casefold() == me:
        return WHITE
    if black is not None and black.casefold() == me:
        return BLACK
    return None


def my_result(result: str | None, color: str | None) -> str | None:
    """``'1-0'`` + ``'white'`` → ``'win'``. ``None`` si la partida no terminó
    (``'*'``) o no se sabe el color."""
    if color not in (WHITE, BLACK) or result not in _PGN_WINNER:
        return None
    winner = _PGN_WINNER[result]
    if winner is None:
        return DRAW
    return WIN if winner == color else LOSS


def pgn_result(winner: str | None, finished: bool = True) -> str:
    """Ganador (``'white'``/``'black'``/``None`` = tablas) → resultado PGN."""
    if not finished:
        return "*"
    return {WHITE: "1-0", BLACK: "0-1", None: "1/2-1/2"}[winner]


def epoch_to_iso(seconds: float | None) -> str | None:
    """Epoch (s) → ISO 8601 UTC con ``Z``. Lichess da ms: divide entre 1000."""
    if seconds is None:
        return None
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def raw_rel_path(source: str, account: str, played_at_utc: str | None, ext: str) -> str:
    """Ruta relativa del fichero en bruto del mes de ``played_at_utc``.

    Quien llama decide qué instante marca el mes: Lichess pasa el inicio y
    Chess.com el primer día del mes de su archivo.

    Sin fecha, ``unknown`` (no debería pasar: las plataformas la dan siempre).
    """
    month = f"{played_at_utc[:4]}/{played_at_utc[5:7]}" if played_at_utc else "unknown"
    return f"{CHESS_DIR}/{source}/{account.casefold()}/{month}.{ext}"


def merge_ndjson(path: Path, lines: list[bytes], id_key: str = "id") -> int:
    """Añade al fichero NDJSON ``path`` las líneas cuyo ``id_key`` aún no está.

    Mantiene las existentes tal cual y en su orden. La escritura es atómica:
    si se corta, queda el fichero anterior entero. Devuelve cuántas se añadieron.
    """
    existing = path.read_bytes().splitlines() if path.exists() else []
    seen = {_line_id(line, id_key) for line in existing}
    added: list[bytes] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        key = _line_id(line, id_key)
        if key is None or key in seen:
            continue
        seen.add(key)
        added.append(line)
    if added:
        atomic_write_bytes(path, b"".join(x + b"\n" for x in [*existing, *added]))
    return len(added)


def _line_id(line: bytes, id_key: str) -> str | None:
    try:
        value = json.loads(line).get(id_key)
    except (ValueError, AttributeError):
        return None
    return None if value is None else str(value)


# --------------------------------------------------------------------------- #
# PGN
# --------------------------------------------------------------------------- #

_PGN_TAG = re.compile(r'^\[(\w+) "((?:[^"\\]|\\.)*)"\]', re.MULTILINE)
_GAME_START = re.compile(r"^(?=\[Event )", re.MULTILINE)


def pgn_tags(pgn: str | None) -> dict[str, str]:
    """Etiquetas de la cabecera de **una** partida PGN."""
    return dict(_PGN_TAG.findall(pgn)) if isinstance(pgn, str) else {}


def split_pgn(text: str) -> list[str]:
    """Texto PGN con varias partidas → una cadena por partida.

    Normaliza los finales de línea a ``\\n`` (FICS los manda como CRLF). Cada
    partida empieza con ``[Event ``; termina sin líneas en blanco al final.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [chunk.strip() for chunk in _GAME_START.split(text) if chunk.strip()]


def _pgn_order(chunk: str) -> tuple[str, str]:
    tags = pgn_tags(chunk)
    return (tags.get("Date", ""), tags.get("Time", ""))


def merge_pgn(path: Path, games: Mapping[str, str], id_tag: str) -> bool:
    """Funde ``games`` (id → PGN de una partida) en el fichero PGN ``path``.

    Las partidas se identifican por la etiqueta ``id_tag``. Una que ya estaba
    se **sustituye** por la nueva (la fuente manda); las demás se conservan.
    El fichero queda ordenado por ``Date``/``Time`` y con una línea en blanco
    entre partidas. Solo se reescribe (de forma atómica) si cambia. Devuelve
    si se ha escrito.
    """
    old = path.read_bytes() if path.exists() else None
    by_id: dict[str, str] = {}
    for i, chunk in enumerate(split_pgn(old.decode("utf-8")) if old else []):
        by_id[pgn_tags(chunk).get(id_tag) or f"?{i}"] = chunk
    by_id.update({key: value.strip() for key, value in games.items()})
    chunks = sorted(by_id.values(), key=_pgn_order)
    new = "\n".join(chunk + "\n" for chunk in chunks).encode("utf-8")
    if new == old:
        return False
    atomic_write_bytes(path, new)
    return True
