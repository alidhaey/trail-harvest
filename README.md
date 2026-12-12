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

Previstos: partidas de ajedrez de Lichess, Chess.com y FICS, y el histórico
de Strava. Las funcionalidades, ideas y bugs previstos y cerrados se registran
en [TODO.md](TODO.md).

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
- Garmin no publica límites de uso: se aplica el mismo ritmo adaptativo
  que con el login.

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

### 2. Guía de uso por escenarios

En los ejemplos se usan dos variables de shell para acortar los comandos:

```bash
cd ~/repositorios/trail-harvest
TH=".venv/bin/python -m trail_harvest.collectors.garmin"
DATA=~/datos/trail-harvest          # tu --data-dir (se crea si no existe)
```

Todos los escenarios usan el mismo comando, `sync`; solo cambian las
opciones. Da igual el orden en que los ejecutes, porque el estado se guarda en
la BD: nada se descarga dos veces y cualquier ejecución se puede cortar y
relanzar.

#### Escenario 1: primer uso (probar que funciona)

Objetivo: comprobar la autenticación, ver qué hay y descargar un par de
actividades sin lanzar todavía la carga completa.

```bash
# 1. Guardar la clave (solo la primera vez; o `$TH login` si usas email/contraseña)
$TH api-key

# 2. Ver qué haría, sin escribir nada. --since lo acota para que sea rápido
$TH sync --data-dir $DATA --since 2026-12-01 --dry-run

# 3. Descarga real de 2 actividades, pidiendo también GPX, con log detallado
$TH sync --data-dir $DATA --since 2026-12-01 --limit 2 --formats original gpx -v

# 4. Revisar el resultado
ls -R $DATA/garmin/activities | head -30
```

Qué tienes que ver:
- En el paso 2, `Autenticación: clave de la Personal API` y la lista de
  actividades (id, fecha, tipo, nombre). El dry-run **no descarga ni escribe
  nada**: ni ficheros, ni BD, ni log. Solo hace las llamadas de listado.
- En el paso 3, por cada actividad, `✓ original_zip, original_fit, gpx`
  (`summary.json` se escribe siempre y no aparece en la lista).
  Si aparece `no disponible: gpx`, la Personal API no permite GPX: en adelante
  quita `--formats` (por defecto solo se baja el original).
- Código de salida 0 (`echo $?`). Si es 3, revisa la clave. Si es 75, Garmin
  te está limitando: espera un rato.

#### Escenario 2: sincronización completa (traer todo el histórico)

Hay dos maneras. Elige una según si prefieres terminar cuanto antes o que
no se note nada.

**a) Todo de una vez**: una ejecución larga que lista el histórico y lo
descarga entero:

```bash
nohup $TH sync --data-dir $DATA --full > ~/trail-harvest-sync.out 2>&1 &
tail -f $DATA/logs/garmin-$(date +%F).log      # seguir el progreso
```

- Con el ritmo por defecto (2–6 s entre actividades y 1–3 min cada 50)
  salen **unas 350–400 actividades por hora**: 1.000 actividades tardan unas
  3 h. Si Garmin empieza a bloquear, el script frena solo (ver *Ritmo
  adaptativo*) y tardará más. El resumen final da una estimación de lo que queda.
- `nohup` (o lanzarlo dentro de `tmux`/`screen`) evita que se corte al
  cerrar la terminal.
- Ante un bloqueo de Garmin no hace falta hacer nada: hace pausas de
  enfriamiento y continúa más despacio. Solo para (código 75) si el bloqueo
  sigue tras 3 enfriamientos seguidos.
- Si se corta (Ctrl+C, un apagado, `kill`, código 75), **relanza el mismo
  comando**. El listado sigue desde la posición guardada, la descarga
  continúa con lo pendiente y el ritmo arranca donde se quedó.

**b) Gradual**: listar primero y descargar poco a poco, a mano o con cron:

```bash
# Listar todo el histórico y dejarlo en cola, sin descargar (unos minutos)
$TH sync --data-dir $DATA --full --limit 0

# Descargar por tandas; repetir (o dejarlo en el cron del escenario 3)
$TH sync --data-dir $DATA --limit 10
```

En los dos casos, al terminar el listado verás `Histórico listado por completo.`
Desde ese momento ya no hace falta `--full`.

#### Escenario 3: usos siguientes (ver qué queda y bajarlo)

**Ver qué queda pendiente** (no escribe nada):

```bash
$TH sync --data-dir $DATA --dry-run
```

Muestra las actividades nuevas en Garmin desde la última vez y las
pendientes de ejecuciones anteriores (`pending`, o `error` con intentos
restantes, marcadas como `[error xN]`), y cuántas se sincronizarían.

Para el detalle, consulta la BD:

```bash
# Recuento por estado
sqlite3 $DATA/trail-harvest.db "SELECT status, COUNT(*) FROM activities GROUP BY status;"

# Actividades con error y por qué
sqlite3 $DATA/trail-harvest.db "SELECT activity_id, start_time_local, attempts, error_msg
  FROM activities WHERE status = 'error' ORDER BY start_time_utc DESC;"

# Últimas ejecuciones
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, downloaded, failed,
  pending_remaining, stopped_reason FROM sync_runs ORDER BY id DESC LIMIT 5;"
```

**Bajar todo lo pendiente**: `sync` sin `--limit` trae lo nuevo y vacía la
cola entera:

```bash
$TH sync --data-dir $DATA
```

En modo incremental (sin `--full`), el listado se para en la primera actividad
ya conocida, así que es rápido. Si hay un backfill a medias, te avisa para que
lo continúes con `--full`.

**Dejarlo automático con cron** (`crontab -e`). Cada 2 horas: lo nuevo y
hasta 10 pendientes. En cron conviene `--max-cooldowns 0`: ante un bloqueo
para enseguida en vez de esperar media hora, y la siguiente ejecución
arranca ya más despacio.

```cron
0 */2 * * * cd /home/alidhaey/repositorios/trail-harvest && .venv/bin/python -m trail_harvest.collectors.garmin sync --data-dir /home/alidhaey/datos/trail-harvest --limit 10 --max-cooldowns 0 >/dev/null 2>&1
```

El log de cada día queda en `$DATA/logs/`. Si un cron empieza mientras el
anterior sigue en marcha, sale enseguida con código 4 sin tocar nada.

**Errores que ya no se reintentan.** Una actividad que falla 5 veces deja de
reintentarse. Cuando hayas corregido la causa, puedes devolverla a la cola
(sin ningún `sync` en marcha):

```bash
sqlite3 $DATA/trail-harvest.db "UPDATE activities SET status = 'pending', attempts = 0
  WHERE source = 'garmin' AND status = 'error';"
```

**Clave caducada.** La clave de la Personal API dura como mucho un año, y
Garmin avisa por email una semana antes. Cuando caduque, `sync` sale con
código 3: crea otra clave y vuelve a ejecutar `$TH api-key`.

### Opciones de `sync`

| Opción | Por defecto | Descripción |
|---|---|---|
| `--data-dir PATH` | *(obligatoria)* | Carpeta raíz de ficheros, BD y logs. Se crea si no existe. |
| `--dry-run` | | Solo informa (ver arriba). |
| `--limit N` | sin límite | Máximo de actividades a descargar. `0` = solo listar. |
| `--since YYYY-MM-DD` | | Desde esta fecha local, incluida. |
| `--until YYYY-MM-DD` | | Hasta esta fecha local, incluida. |
| `--full` | | Recorre todo el histórico, no solo hasta la última conocida. |
| `--min-delay` / `--max-delay` | 2 / 6 s | Pausa aleatoria entre actividades (ritmo base). |
| `--batch-size N` | 50 | Actividades por lote. |
| `--batch-pause-min` / `--batch-pause-max` | 60 / 180 s | Pausa larga aleatoria tras cada lote (ritmo base). |
| `--max-cooldowns N` | 3 | Si Garmin sigue bloqueando: enfriamientos seguidos (30–60 min) antes de parar con código 75. `0` = parar enseguida (recomendado en cron). |
| `--formats` | `original` | `original`, `gpx`, `tcx`, `json`. Combinables: `--formats original gpx` o `--formats original,gpx`. |
| `--auth` | `auto` | `auto`, `api-key` o `login` (ver *Autenticación*). |
| `--api-key-file PATH` | `$GARMIN_PERSONAL_API_KEY` o `~/.config/garmin/connect-personal-api-key` | Fichero con la clave de la Personal API. |
| `--tokens-dir PATH` | `~/.garminconnect` | Dónde están los tokens: los de `login` y la caché del token de la Personal API. |
| `-v`, `--verbose` | | Log detallado en consola. |

### Comportamiento con la API

- **Jitter en cada petición**: 1–3 s antes de cada llamada (listado, descarga,
  detalle), además de la pausa entre actividades y la de cada lote.
- **429 (rate limit)**: backoff exponencial con jitter (60 s, 120 s, 240 s…,
  hasta 15 min), como mucho 4 reintentos. Se respeta `Retry-After`.
- **5xx o errores de red**: backoff desde 10 s (hasta 5 min), 4 reintentos.
- Si el error persiste, **se guarda el progreso y se termina limpiamente** con
  código 75 (en el caso del 429, después de los enfriamientos). La actividad
  en curso sigue `pending` y no cuenta como intento.

#### Ritmo adaptativo

El script arranca rápido y solo frena si Garmin bloquea:

1. **Al primer 429** dobla todas las pausas (entre peticiones, entre
   actividades y entre lotes) para el resto de la ejecución, hasta ×16.
2. **Si el bloqueo sigue** tras los 4 reintentos, hace un **enfriamiento**:
   una pausa de 30–60 min (o lo que pida `Retry-After`, si es menos de 1 h).
   Después vuelve a doblar las pausas y continúa. Tras `--max-cooldowns`
   enfriamientos seguidos sin conseguir ninguna respuesta buena, para con
   código 75.
3. **Recuerda el ritmo.** El factor se guarda en la BD (`sync_state`) en
   cuanto cambia, así que la siguiente ejecución o el siguiente cron arranca
   ya despacio.
4. **Recupera velocidad.** Cada 50 descargas seguidas sin bloqueos, aunque
   estén repartidas en varias ejecuciones, el factor se reduce a la mitad,
   hasta volver a ×1.

El factor aparece en el log y en el resumen final (`Bloqueos de Garmin: …
ritmo actual: pausas ×N`). `--min-delay`, `--batch-size`, etc. son el ritmo
base sobre el que se aplica el factor. Para volver al ritmo base a mano (sin
ningún `sync` en marcha):

```bash
sqlite3 $DATA/trail-harvest.db "DELETE FROM sync_state WHERE source = 'garmin' AND key LIKE 'pace_%';"
```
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

> El diseño, las decisiones tomadas, los tests y cómo añadir un recolector
> nuevo (p. ej. Strava) están en [docs/DESARROLLO.md](docs/DESARROLLO.md).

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
