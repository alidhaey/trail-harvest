# Cambios por versión

Lo nuevo de cada versión. El detalle de cada cambio está en [docs/HISTORIAL.md](docs/HISTORIAL.md).
(Versión en inglés: [CHANGELOG-en.md](CHANGELOG-en.md).)

Las versiones son `0.x.y`: sube la `x` con una función nueva o un cambio del
esquema de la BD, y la `y` cuando solo hay arreglos. Cada una tiene su etiqueta
de git (`v0.7.0`).

- **Volver** a una versión con un esquema menor necesita una copia de la BD de
  entonces: el código antiguo no abre una más nueva.
- Las etiquetas `v0.1.0` a `v0.7.0` se pusieron el 2026-12-31 sobre commits
  anteriores, tras pasar las pruebas de cada uno. Su `pyproject.toml` sigue
  diciendo `0.1.0`: lo que vale es la etiqueta.

## 0.8.1 · 2027-01-01

- `backup` y `s3` no copian un fichero de ajedrez dañado sobre el bueno, y avisan (B-024).

## 0.8.0 · 2026-12-31

Esquema de la BD: 4.

- Avisa si falla `consolidate`, si `config.toml` no es válido, si una partida o actividad guardada no coincide con su web, o si alguien cambia un fichero en el bucket.
- El nombre y el deporte de una actividad se actualizan si los cambias en la web.
- `s3 --verify` descarga la copia y comprueba que se puede recuperar.
- Los avisos recuerdan `verify` (30 días) y `s3 --verify` (180 días).
- La carpeta de datos se crea solo para su usuario.
- `constraints.txt` fija las versiones probadas de las dependencias, y
  `scripts/check.sh` comprueba el código.
- Diez arreglos de la auditoría (B-014 a B-023): actividades subidas tarde, copias más robustas, enlaces y ajedrez.

## 0.7.0 · 2026-12-31

Esquema de la BD: 4.

- Avisos al terminar por Telegram y correo (`notify`), con resumen opcional de lo nuevo y los totales.
- Réplica incremental de los datos en un bucket S3 (`s3`), con aviso si falla.
- El error de un tipo de dato de salud no para los demás.

## 0.6.0 · 2026-12-24

Esquema de la BD: 4.

- Datos diarios de salud de Garmin (`garmin-health`).
- El timer de systemd se lanza también cada día a las 13:00.

## 0.5.0 · 2026-12-24

Esquema de la BD: 3.

- Copia de seguridad (`backup`), comprobación de los datos (`verify`) y estado global (`status`).
- Guía de inicio para quien no conoce trail-harvest.
- Enlaces entre Strava y Garmin más estrictos, y `consolidate` no sustituye un PGN por otro con menos partidas.

## 0.4.0 · 2026-12-14

Esquema de la BD: 3.

- Partidas de FICS, con respaldo por GameBot.
- `consolidate`: un único PGN con todas las partidas.
- Licencia GPL-3.0-or-later y documentación en inglés.

## 0.3.0 · 2026-12-13

Esquema de la BD: 3.

- Partidas de Lichess y de Chess.com.
- Fichero de configuración y `sync --all`.
- Garmin: se extrae el original GPX/TCX cuando no hay FIT. Strava: `relink`.

## 0.2.0 · 2026-12-12

Esquema de la BD: 2.

- Actividades de Strava, enlazadas con las de Garmin para no duplicarlas.
- Sincronización automática tras el arranque con systemd.

## 0.1.0 · 2026-12-12

Esquema de la BD: 1.

- Primera versión: actividades de Garmin Connect, con descarga reanudable y ritmo adaptativo.
