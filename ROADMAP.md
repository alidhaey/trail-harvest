# Roadmap

Qué hace trail-harvest y qué hará, de un vistazo. El detalle de cada
entrada está en [TODO.md](TODO.md) (lo pendiente, por orden de prioridad) y
en [docs/HISTORIAL.md](docs/HISTORIAL.md) (lo cerrado, con fecha, rama y
commit). Cómo usar cada comando: [README.md](README.md).

**Objetivo:** conservar en local, y para siempre, una copia de lo que hay en
las fuentes originales (actividades deportivas y partidas de ajedrez), con
una BD SQLite que otra aplicación puede leer, y generar a partir de ella
ficheros consolidados sin tocar nunca lo descargado.

Estados: **hecho** · **pendiente** (con su orden en el TODO) · **descartado**.

## Próximos pasos

Orden de [TODO.md](TODO.md); lo decide el usuario.

Primero, los bugs abiertos, en el orden del TODO: de B-014 a B-023. Después:

1. F-054 · Avisar también de los fallos que hoy pasan en silencio.
2. F-042 · Integración continua (GitHub Actions).
3. F-039 · Evidencias y confianza de los enlaces entre fuentes (requiere
   decidir una migración v4).
4. F-022 · Aprovechar la exportación ZIP de la cuenta de Strava.
5. F-033 · Recorrido de las actividades de Garmin desde el FIT.
6. F-034 · Actividades unificadas (Garmin + Strava).
7. F-044 · Rendimiento de `backup` en destinos lentos.
8. F-047 · Nueva URL base de la API de Strava (en espera: no se puede hacer
   hasta que Strava avise de que está disponible).
9. F-049 · Detalle de salud antiguo desde la exportación de Garmin.
10. F-055 · Carpeta de datos legible solo por su usuario.
11. F-056 · Comprobar el contenido de la réplica en S3.
12. F-057 · Instalación reproducible y versiones publicadas.

## Recolección (fase 1)

| Capacidad | Estado | Entradas |
|---|---|---|
| Garmin Connect: actividades con su original (FIT, o GPX/TCX si se importó así) y resumen | hecho | F-001, F-020 |
| Garmin: autenticación con la clave de la Personal API; comprobación de GPX/TCX | hecho | F-002, F-016 |
| Garmin: datos diarios de salud (pasos, pulsaciones, sueño…) | hecho | F-048, B-011, B-012 |
| Garmin: detalle de salud antiguo desde la exportación de la cuenta | pendiente (9) | F-049 |
| Strava (API v3): solo se descarga lo que no está ya en Garmin | hecho | F-013 |
| Lichess, Chess.com | hecho | F-009, F-010, F-011 |
| FICS: ficsgames.org con tiempos por jugada, y GameBot si la web no responde | hecho | F-031, F-032 |
| Strava: nueva URL base de la API | pendiente (8), en espera del aviso de Strava | F-047 |
| Ritmo adaptativo y respeto de los límites de cada proveedor | hecho | F-004 |
| Exportación ZIP de Strava: originales que la API no da | pendiente (4) | F-022 |
| Polar, Runtastic (adidas Running) | descartado: ya no hay cuenta / servicio cerrado | F-015, F-021 |
| Ajustar el ritmo con datos reales | descartado: no hubo bloqueos | F-017 |
| Varias cuentas por plataforma | descartado: sistema personal (el layout ya lo admitiría) | F-027 |
| El listado incremental no ve actividades antiguas subidas tarde | pendiente (bug) | B-014 |
| Una respuesta mala de Chess.com sustituye el fichero mensual bueno | pendiente (bug) | B-017 |
| Un día de salud antiguo sin respuesta no se vuelve a pedir | pendiente (bug) | B-021 |
| FICS: el fichero y la BD pueden tener jugadas distintas | pendiente (bug) | B-022 |

## Enlaces y duplicados

| Capacidad | Estado | Entradas |
|---|---|---|
| Enlaces Strava → Garmin (`activity_links`): una actividad no se descarga dos veces | hecho | F-014, F-024, B-008, B-009 |
| `relink`: enlazar exclusivas ya descargadas cuando llega su original de Garmin | hecho | F-025 |
| Evidencias y confianza de cada enlace, para auditarlos y reevaluarlos | pendiente (3) | F-039 |
| Duplicados dentro de una misma fuente | descartado: no hay ninguno en los datos reales | F-028 |
| Strava se da por duplicada de Garmin sin comparar el deporte | pendiente (bug) | B-018 |

## Consolidación (fase 2: ficheros derivados, sin tocar lo descargado)

| Capacidad | Estado | Entradas |
|---|---|---|
| Base común: proceso aparte que solo lee la BD y lo descargado | hecho | F-036 |
| `chess.pgn`: todas las partidas en un único PGN, protegido ante una BD vacía | hecho | F-035, B-010 |
| Recorrido GPX/GeoJSON de las actividades de Garmin desde el FIT | pendiente (5) | F-033 |
| Actividades unificadas (Garmin + Strava): un fichero por actividad real | pendiente (6) | F-034 |

## Protección de los datos

| Capacidad | Estado | Entradas |
|---|---|---|
| `backup`: instantánea validada de la BD y espejo incremental de los originales | hecho | F-041 |
| `verify`: integridad de la BD, ficheros, enlaces, huérfanos y ajedrez (solo lee) | hecho | F-040 |
| `s3`: réplica incremental en un bucket S3 | hecho | F-051 |
| `s3` no sustituye la BD de la réplica por una con menos datos | hecho | B-013 |
| `backup` más rápido en destinos lentos (USB, red) | pendiente (7) | F-044 |
| La BD copiada puede citar ficheros que no están en la copia | pendiente (bug) | B-015 |
| `backup` y `s3` no avisan si falta un original registrado | pendiente (bug) | B-016 |
| `s3` sube la BD aunque un fichero local no se haya podido leer | pendiente (bug) | B-019 |
| Un disco lleno puede dejar el espejo de `backup` sin un fichero | pendiente (bug) | B-020 |
| Carpeta de datos legible solo por su usuario | pendiente (10) | F-055 |
| Comprobar el contenido de la réplica en S3 | pendiente (11) | F-056 |

## Operación

| Capacidad | Estado | Entradas |
|---|---|---|
| Base común de los recolectores (lock, `sync_runs`, dry-run, códigos de salida) | hecho | F-006 |
| Fichero de configuración y `sync --all`, con las novedades por fuente | hecho | F-007, F-026, F-038 |
| Ejecución automática al arrancar (timer de systemd de usuario) | hecho | F-023 |
| `status`: estado global, rápido y en solo lectura | hecho | F-043 |
| Notificaciones de `sync` por Telegram y correo | en curso | F-050 |
| Resumen de lo nuevo y de los totales en las notificaciones | hecho | F-052 |
| Aviso si falla la réplica en S3 | hecho | F-053 |
| Integración continua (tests y lint en cada push) | pendiente (2) | F-042 |
| Lock portable (Windows) | descartado: Linux (y macOS) es el objetivo | F-019 |
| Avisar también de los fallos que hoy pasan en silencio | pendiente (1) | F-054 |
| Dos recolectores a la vez no pueden crear o migrar la BD | pendiente (bug) | B-023 |

## Proyecto

| Capacidad | Estado | Entradas |
|---|---|---|
| Documentación por escenarios (README) y de desarrollo (DESARROLLO) | hecho | F-003 |
| Licencia GPLv3 | hecho | F-037 |
| Roadmap, TODO e historial por separado | hecho | F-045 |
| Guía de iniciación para quien no conoce la aplicación | hecho | F-046 |
| Renombrar el proyecto | descartado: el nombre forma parte del contrato de datos | F-008 |
| Instalación reproducible y versiones publicadas | pendiente (12) | F-057 |

Las entradas `dividida` (F-005, F-007, F-012, F-014, F-018, F-024, F-029,
F-030) se refinaron en otras: sus herederas aparecen arriba y el reparto
está en el historial.
