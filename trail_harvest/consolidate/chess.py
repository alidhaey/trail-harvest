"""PGN único con todas las partidas de ajedrez (F-035).

Lee ``chess_games`` (Lichess, Chess.com y FICS) y genera un solo fichero
PGN, ordenado por ``played_at_utc``. Cada partida es el PGN que guardó
``sync``, sin tocar sus etiquetas ni sus jugadas; solo se **añaden** las que
faltan para que el fichero se pueda filtrar y enlazar con la BD:

- ``[Platform "lichess|chesscom|fics"]`` y ``[PlatformGameId "…"]``: la
  partida en ``chess_games`` (``source`` + ``game_id``).
- ``[UTCDate "AAAA.MM.DD"]`` y ``[UTCTime "HH:MM:SS"]``, desde
  ``played_at_utc``, si la partida no las trae (FICS solo da la hora del
  servidor en ``Date``/``Time``).

Una etiqueta que la partida ya trae nunca se sobrescribe. Las partidas de
Chess960 van tal cual llegan: ya traen ``Variant``, ``SetUp`` y ``FEN``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..common.chess import pgn_tags

PGN_FILENAME = "chess.pgn"

PLATFORM_TAG = "Platform"
GAME_ID_TAG = "PlatformGameId"


@dataclass(frozen=True)
class ChessPgn:
    """Resultado de :func:`build_chess_pgn`."""

    data: bytes  # el fichero entero (UTF-8)
    games: int  # partidas incluidas
    by_source: dict[str, int]
    skipped: int  # partidas sin PGN en la BD (no se pueden incluir)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def add_tags(pgn: str, tags: list[tuple[str, str]]) -> str:
    """Añade a la cabecera de ``pgn`` las etiquetas de ``tags`` que no tenga.

    Van al final de la cabecera, en el orden dado. El resto del texto no
    cambia (salvo los finales de línea, que pasan a ``\\n``, y los espacios
    al principio y al final de la partida).
    """
    pgn = pgn.replace("\r\n", "\n").replace("\r", "\n").strip()
    have = pgn_tags(pgn)
    missing = [f'[{name} "{_escape(value)}"]' for name, value in tags if name not in have]
    if not missing:
        return pgn
    lines = pgn.split("\n")
    end = 0  # primera línea después de la cabecera
    while end < len(lines) and lines[end].startswith("["):
        end += 1
    if end == 0:  # sin cabecera: la nueva va separada de las jugadas
        missing.append("")
    return "\n".join([*lines[:end], *missing, *lines[end:]])


def extra_tags(source: str, game_id: str, played_at_utc: str | None) -> list[tuple[str, str]]:
    tags = [(PLATFORM_TAG, source), (GAME_ID_TAG, game_id)]
    if played_at_utc and len(played_at_utc) >= 19:
        tags.append(("UTCDate", played_at_utc[:10].replace("-", ".")))
        tags.append(("UTCTime", played_at_utc[11:19]))
    return tags


def count_games(data: bytes) -> int:
    """Partidas de un ``chess.pgn`` ya escrito (B-010).

    Las que genera ``consolidate`` llevan cada una ``PlatformGameId``; se
    cuenta también ``Event`` (de las siete etiquetas obligatorias del PGN)
    para no infravalorar un fichero ajeno o anterior. Vacío → 0.
    """
    lines = data.splitlines()
    ids = sum(1 for line in lines if line.startswith(f'[{GAME_ID_TAG} "'.encode()))
    events = sum(1 for line in lines if line.startswith(b'[Event "'))
    return max(ids, events)


def has_chess_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chess_games'").fetchone()
    return row is not None


def build_chess_pgn(conn: sqlite3.Connection) -> ChessPgn:
    """Genera el PGN único desde ``chess_games``. No escribe nada."""
    if not has_chess_table(conn):
        return ChessPgn(b"", 0, {}, 0)
    chunks: list[str] = []
    by_source: dict[str, int] = {}
    skipped = 0
    rows = conn.execute(
        "SELECT source, game_id, played_at_utc, pgn FROM chess_games "
        "ORDER BY played_at_utc IS NULL, played_at_utc, source, game_id"
    )
    for source, game_id, played_at_utc, pgn in rows:
        if not pgn or not pgn.strip():
            skipped += 1
            continue
        chunks.append(add_tags(pgn, extra_tags(source, game_id, played_at_utc)))
        by_source[source] = by_source.get(source, 0) + 1
    data = "\n".join(chunk + "\n" for chunk in chunks).encode("utf-8")
    return ChessPgn(data, len(chunks), by_source, skipped)
