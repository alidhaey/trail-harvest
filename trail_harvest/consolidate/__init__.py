"""Consolidación (fase 2, F-036): ficheros derivados de lo ya descargado.

``sync`` descarga y deja los datos tal como llegan de los proveedores. La
consolidación es un proceso aparte que **solo lee** lo descargado (la BD y
los ficheros) y escribe en su propio directorio, por defecto
``<data-dir>/consolidate/``. Nunca modifica lo descargado ni la BD, y
``sync`` nunca lee ni escribe lo consolidado: se puede borrar y regenerar.

Por ahora genera:

- ``chess.pgn`` (F-035): todas las partidas de ajedrez en un único PGN.
"""
