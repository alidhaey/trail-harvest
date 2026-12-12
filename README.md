# trail-harvest

Colección de recolectores en Python para traer a local **mis propios datos**
de actividad desde plataformas como Garmin Connect (y, más adelante, Strava).

Los datos se guardan en una carpeta (`--data-dir`) con un índice SQLite. El
formato de esa carpeta y de la BD es **estable y está documentado** más abajo,
porque otra app (en un repo aparte) los lee.

Recolectores disponibles:

| Recolector | Comando |
|---|---|
| Garmin Connect: actividades | `python -m trail_harvest.collectors.garmin` |

---

## Instalación

Requisitos: Python 3.12 o superior, Linux o macOS (el lock usa `fcntl`).

```bash
git clone <repo> trail-harvest && cd trail-harvest
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

> En Debian/Ubuntu sin `python3-venv`, puedes crear el venv sin pip y usar el pip del sistema:
> `python3 -m venv --without-pip .venv && pip --python .venv/bin/python install -e '.[dev]'`

Dependencias: `garminconnect` (serie 0.3.x, ≥ 0.3.22), `curl_cffi` y
`requests` (que ya instala `garminconnect`). Nada más.

Tests (sin red: el cliente de Garmin se sustituye por uno falso):

```bash
.venv/bin/python -m pytest
```

---

## Garmin Connect

### 1. Autenticación

Hay dos formas. Si tienes clave de API, es la recomendada.

#### Opción A: clave de la Garmin Connect Personal API (recomendada)

Garmin permite que cada usuario genere una clave para leer **sus propios
datos** ([documentación](https://developer.garmin.com/gc-developer-program/personal/personal-api/)).

1. Créala en <https://connect.garmin.com/app/settings/personalApiToken>. Elige
   cuándo caduca (30 días, 90, 180 o 1 año). Solo se muestra una vez.
2. Guárdala:

   ```bash
   .venv/bin/python -m trail_harvest.collectors.garmin api-key
   ```

   La pide sin mostrarla, comprueba que Garmin la acepta y la guarda en
   `~/.config/garmin/connect-personal-api-key` con permisos `0600`. Es el mismo
   fichero que usa la CLI oficial de Garmin (`gc-personal`), así que se comparte.
   Sin terminal, la lee de la entrada estándar:
   `pass show garmin-api | ... api-key`.

   También puedes usar la variable `GARMIN_PERSONAL_API_KEY`, que tiene
   prioridad sobre el fichero, u otro fichero con `--api-key-file`. **Nunca**
   se pasa la clave como argumento.

Cómo funciona: la clave se cambia por un token que dura 24 h. Ese token se
guarda en `<tokens-dir>/personal_api_token.json` (`0600`); en la caché
solo se guarda un hash de la clave, nunca la clave. En cada ejecución se
reutiliza el token, y se pide otro cuando le queda menos de 1 h. Si Garmin
rechaza la clave (porque ha caducado o la has borrado), `sync` sale con código 3.

Limitaciones de la Personal API:
- Oficialmente solo documenta la descarga del **fichero original** (zip/FIT),
  el listado y el detalle. `gpx` y `tcx` se intentan por las rutas de
  exportación de Garmin Connect. Si la API las rechaza (403/404), se registran
  como `unavailable` y la actividad no falla.
- Garmin no publica límites de uso: se aplican las mismas pausas y el mismo
  backoff que con el login.

#### Opción B: login con email y contraseña

```bash
.venv/bin/python -m trail_harvest.collectors.garmin login
```

- Pide email, contraseña y, si la cuenta tiene MFA, el código. También lee
  `GARMIN_EMAIL` y `GARMIN_PASSWORD` del entorno si existen. **Nunca** se pasan
  por argumento.
- Los tokens se guardan en `~/.garminconnect/garmin_tokens.json`, con permisos
  `0600` dentro de un directorio `0700`. Se puede cambiar con `--tokens-dir`.
- Es el **único** comando que hace login con credenciales. `sync` solo usa los
  tokens guardados, que se refrescan solos y se vuelven a guardar en disco. Así,
  un cron nunca hace logins repetidos que puedan hacer que Garmin bloquee la cuenta.
- Si ya hay una sesión válida, no hace nada. Para rehacerla: `login --force`.
- Los tokens antiguos de `garth` (`oauth1_token.json`/`oauth2_token.json`) ya
  no sirven con garminconnect ≥ 0.3: hay que hacer login de nuevo.

#### Qué método usa `sync`

`--auth auto` (por defecto) usa la clave de API si encuentra una (en la
variable de entorno o en el fichero) y, si no, los tokens de `login`. Se
puede forzar con `--auth api-key` o `--auth login`. El método usado aparece
en la consola y se guarda en `sync_runs.args_json`.

### 2. Ver qué se sincronizaría (`--dry-run`)

```bash
.venv/bin/python -m trail_harvest.collectors.garmin sync --data-dir ~/datos/trail --dry-run
```

Lista las actividades remotas nuevas (id, fecha, tipo, nombre) y las que
siguen pendientes de ejecuciones anteriores. **No descarga ni escribe nada**:
ni ficheros, ni BD, ni log. Solo hace las llamadas de listado imprescindibles,
más las 2 llamadas de perfil que hace la librería al abrir la sesión.

### 3. Primera carga gradual (backfill)

La forma recomendada de traer todo el histórico sin saturar la API:

```bash
# a) Listar todo el histórico y registrarlo como pendiente, sin descargar
#    (unas pocas peticiones por cada 50 actividades):
.venv/bin/python -m trail_harvest.collectors.garmin sync --data-dir ~/datos/trail --full --limit 0

# b) Ir descargando poco a poco (manualmente o desde cron, ver abajo):
.venv/bin/python -m trail_harvest.collectors.garmin sync --data-dir ~/datos/trail --limit 10
```

Si el listado `--full` se corta (por Ctrl+C, un rate limit…), la siguiente
ejecución con `--full` continúa desde la posición guardada. Antes revisa
la cabecera del listado por si hay actividades nuevas.

### 4. Cron incremental

```cron
# Cada 2 horas: lo nuevo + hasta 10 pendientes del backfill, con pausas humanas
0 */2 * * *  cd /ruta/trail-harvest && .venv/bin/python -m trail_harvest.collectors.garmin sync --data-dir /home/yo/datos/trail --limit 10 >> /dev/null 2>&1
```

En modo incremental (sin `--full`), el listado se para en la primera actividad
ya conocida y después se descarga la cola de pendientes hasta `--limit`. Una
ejecución repetida no duplica nada. Si hay otra ejecución en marcha, la nueva
sale con código 4.

### Opciones de `sync`

| Opción | Por defecto | Descripción |
|---|---|---|
| `--data-dir PATH` | *(obligatoria)* | Carpeta raíz de ficheros, BD y logs. Se crea si no existe. |
| `--dry-run` | | Solo informa (ver arriba). |
| `--limit N` | sin límite | Máximo de actividades a descargar. `0` = solo listar. |
| `--since YYYY-MM-DD` | | Desde esta fecha local, incluida. |
| `--until YYYY-MM-DD` | | Hasta esta fecha local, incluida. |
| `--full` | | Recorre todo el histórico, no solo hasta la última conocida. |
| `--min-delay` / `--max-delay` | 8 / 25 s | Pausa aleatoria entre actividades. |
| `--batch-size N` | 20 | Actividades por lote. |
| `--batch-pause-min` / `--batch-pause-max` | 300 / 900 s | Pausa larga aleatoria tras cada lote. |
| `--formats` | `original` | `original`, `gpx`, `tcx`, `json`. Combinables: `--formats original gpx` o `--formats original,gpx`. |
| `--auth` | `auto` | `auto`, `api-key` o `login` (ver *Autenticación*). |
| `--api-key-file PATH` | `$GARMIN_PERSONAL_API_KEY` o `~/.config/garmin/connect-personal-api-key` | Fichero con la clave de la Personal API. |
| `--tokens-dir PATH` | `~/.garminconnect` | Dónde están los tokens: los de `login` y la caché del token de la Personal API. |
| `-v`, `--verbose` | | Log detallado en consola. |

### Comportamiento con la API

- **Jitter en cada petición**: 2–5 s antes de cada llamada (listado, descarga,
  detalle), además de la pausa entre actividades y la de cada lote.
- **429 (rate limit)**: backoff exponencial con jitter (60 s, 120 s, 240 s…,
  hasta 15 min), como mucho 4 reintentos. Se respeta `Retry-After`. Si
  Garmin pide esperar más de 15 min, se para enseguida.
- **5xx o errores de red**: backoff desde 10 s (hasta 5 min), 4 reintentos.
- Si el error persiste, **se guarda el progreso y se termina limpiamente** con
  código 75. La actividad en curso sigue `pending` y no cuenta como intento.
- Los fallos propios de una actividad (zip corrupto, 4xx…) se registran
  (`status=error`, `error_msg`), **no paran la ejecución** y se reintentan en
  ejecuciones posteriores, como mucho 5 intentos.
- Los formatos que no existen para una actividad (p. ej. FIT o GPX de una
  actividad manual, 404) se registran como `unavailable`, no como error.
- La librería se usa con `retry_attempts=0`: todos los reintentos son nuestros.

### Códigos de salida

| Código | Significado |
|---|---|
| 0 | Terminó sin errores. |
| 1 | Terminó, pero alguna actividad falló (se reintentará) o hubo un error inesperado. |
| 2 | Argumentos no válidos, o la BD es de una versión más nueva del esquema. |
| 3 | No hay sesión válida o Garmin rechazó la clave: ejecuta `api-key` o `login`. |
| 4 | Ya hay otra ejecución en curso sobre ese `--data-dir`. |
| 75 | Rate limit o Garmin no disponible: progreso guardado, reintentar más tarde. |
| 130 | Interrumpido (Ctrl+C o SIGTERM): progreso guardado. |

### Salida

Progreso por actividad en consola y un resumen final: nuevas encontradas,
pendientes, descargadas, fallidas, tiempo total y estimación de lo que queda
(con `--limit`, también cuántas ejecuciones más harían falta). El log
completo, en nivel DEBUG y sin contraseñas ni tokens, se guarda en
`<data-dir>/logs/garmin-YYYY-MM-DD.log`.

---

## Contrato de datos (para la app lectora)

### Layout de ficheros

```
<data-dir>/
├── trail-harvest.db
├── logs/garmin-YYYY-MM-DD.log
└── garmin/activities/YYYY/MM/<activity_id>/
    ├── original.zip     # fichero original tal cual lo entrega Garmin
    ├── original.fit     # FIT extraído (si el zip contiene un único .fit)
    ├── activity.gpx     # si se pidió gpx y existe
    ├── activity.tcx     # si se pidió tcx y existe
    ├── activity.json    # si se pidió json: detalle completo de la actividad
    └── summary.json     # siempre: resumen de la actividad tal cual viene del listado
```

- `YYYY/MM` sale de la fecha **local** de la actividad (`startTimeLocal`).
- Si el zip trae varios ficheros, solo se guarda `original.zip`. Si Garmin
  devuelve un FIT suelto, solo `original.fit`.
- Todos los ficheros se escriben de forma atómica (temporal + `rename`). Una
  actividad solo figura como `done` cuando todos sus ficheros están en disco.
- La lista exacta de ficheros de cada actividad está en la tabla `files`: es
  mejor consultarla que suponer qué existe.

### Esquema SQLite

Versionado con `PRAGMA user_version` (versión actual: **1**). La app debe
comprobarlo antes de leer y avisar si es mayor del que conoce. La BD está en
modo WAL, así que se puede leer mientras el recolector escribe.

Convenciones:
- Instantes UTC en ISO 8601 con `Z`: `2026-05-01T07:00:00Z`.
- Hora local de la actividad en ISO 8601 sin zona: `2026-05-01T09:00:00`.
- Rutas relativas a `--data-dir`, con `/`.
- `activity_id` es `TEXT`, para que valga para cualquier plataforma.

#### `activities`: una fila por actividad conocida

| Columna | Tipo | Descripción |
|---|---|---|
| `source` | TEXT | `'garmin'` (más adelante también `'strava'`…). |
| `activity_id` | TEXT | Id en la plataforma. PK: `(source, activity_id)`. |
| `start_time_utc` | TEXT | Inicio en UTC. |
| `start_time_local` | TEXT | Inicio en hora local de la actividad. |
| `activity_type` | TEXT | Tipo (`running`, `cycling`, `trail_running`…). |
| `name` | TEXT | Nombre de la actividad. |
| `distance_m` | REAL | Distancia en metros. |
| `duration_s` | REAL | Duración en segundos. |
| `summary_json` | TEXT | Resumen completo del listado (JSON). |
| `local_path` | TEXT | Carpeta de la actividad (relativa). `NULL` hasta que se descarga. |
| `status` | TEXT | `pending` · `done` · `error`. |
| `error_msg` | TEXT | Último error, si `status='error'`. |
| `attempts` | INTEGER | Intentos de descarga terminados (con éxito o error). |
| `first_seen_at` | TEXT | Cuándo apareció por primera vez en un listado (UTC). |
| `last_attempt_at` | TEXT | Último intento de descarga (UTC). |
| `downloaded_at` | TEXT | Cuándo quedó `done` (UTC). |

#### `files`: ficheros de cada actividad

| Columna | Tipo | Descripción |
|---|---|---|
| `source`, `activity_id` | TEXT | FK a `activities`. |
| `format` | TEXT | `original_zip`, `original_fit`, `gpx`, `tcx`, `json`, `summary`. |
| `rel_path` | TEXT | Ruta relativa del fichero (`NULL` si no está disponible). |
| `size_bytes` | INTEGER | Tamaño. |
| `sha256` | TEXT | Hash del contenido. |
| `status` | TEXT | `done` · `unavailable` (no existe en la plataforma). |
| `created_at` | TEXT | Cuándo se registró (UTC). |

PK: `(source, activity_id, format)`.

#### `sync_runs`: historial de ejecuciones

`id`, `source`, `started_at`, `finished_at`, `mode` (`sync`), `found`
(nuevas descubiertas), `downloaded`, `failed`, `pending_remaining`,
`stopped_reason` (`NULL` si terminó normal; `interrupted`, `rate_limited`,
`server_error`, `auth_required`, `source_error`, `crash: …`), `exit_code`,
`args_json` (opciones usadas).

> `--dry-run` no escribe en la BD, así que no aparece aquí (el valor
> `dry-run` de `mode` queda reservado).

#### `sync_state`: estado interno clave/valor por `source`

Garmin usa `backfill_next_start` (posición por la que va el listado `--full`)
y `backfill_complete` (`'1'` cuando se ha listado todo el histórico). La app no
necesita leerla.

### Consultas de ejemplo

```sql
-- Actividades descargadas con su FIT
SELECT a.start_time_local, a.activity_type, a.name, f.rel_path
FROM activities a
JOIN files f ON f.source = a.source AND f.activity_id = a.activity_id
WHERE a.status = 'done' AND f.format = 'original_fit' AND f.status = 'done'
ORDER BY a.start_time_utc DESC;

-- ¿Cuánto falta?
SELECT status, COUNT(*) FROM activities GROUP BY status;
```

---

## Estructura del código

```
trail_harvest/
├── collectors/garmin/
│   ├── cli.py        # argparse: api-key / login / sync
│   ├── personal_api.py # Personal API: clave, caché del token, cliente HTTP
│   ├── auth.py       # login: credenciales, MFA, sesión solo con tokens
│   ├── client.py     # protocolo GarminSource, adaptador garminconnect, errores
│   ├── listing.py    # paginación, parada incremental, filtro de fechas
│   ├── download.py   # descarga de una actividad, layout, escritura atómica
│   ├── sync.py       # orquestación, lotes, Ctrl+C, resumen
│   └── models.py     # dataclasses y enums
└── common/
    ├── db.py         # esquema, migraciones, consultas (genérico por source)
    ├── pacing.py     # pausas con jitter, backoff y reintentos
    ├── fsutil.py     # escritura atómica, lock de ejecución
    └── logging_setup.py
```

Solo `client.py` y `auth.py` importan `garminconnect`. Si la librería cambia
(lo hace a menudo), son los únicos módulos que hay que tocar. La Personal API
va en `personal_api.py` con `requests`. Las dos fuentes cumplen el mismo
protocolo `GarminSource`, así que el listado, la cola, las pausas y el layout
son idénticos.
