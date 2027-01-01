# trail-harvest

Colección de recolectores en Python para traer a local **mis propios datos**
de actividad desde plataformas como Garmin Connect y Strava, y mis partidas
de ajedrez (Lichess, Chess.com y FICS).

Los datos se guardan en una carpeta (`--data-dir`) con un índice SQLite. El
formato de esa carpeta y de la BD es **estable y está documentado** más abajo,
porque otra app (en un repo aparte) los lee.

> **¿Primera vez?** Empieza por la [guía de iniciación](docs/GUIA.md): qué
> hace trail-harvest, cómo se pone en marcha y qué casos cubre, sin entrar en
> todas las opciones.

Recolectores disponibles:

| Recolector | Comando |
|---|---|
| Garmin Connect: actividades | `python -m trail_harvest.collectors.garmin` (y `extract-originals`, [mantenimiento local](#escenario-4-extraer-el-original-de-zips-ya-descargados-extract-originals)) |
| Strava: actividades (API v3) | `python -m trail_harvest.collectors.strava` (y `relink`, [mantenimiento local](#escenario-4-enlazar-exclusivas-ya-descargadas-relink)) |
| Lichess: partidas de ajedrez | `python -m trail_harvest.collectors.lichess` |
| Chess.com: partidas de ajedrez | `python -m trail_harvest.collectors.chesscom` |
| FICS: partidas de ajedrez (ficsgames.org) | `python -m trail_harvest.collectors.fics` |
| Todos seguidos, con un fichero de configuración | `python -m trail_harvest sync --all` ([ver](#todos-a-la-vez-sync---all)) |
| Ficheros consolidados (PGN único de ajedrez), sin tocar lo descargado | `python -m trail_harvest consolidate` ([ver](#consolidación-consolidate)) |
| Copia de seguridad: BD y originales | `python -m trail_harvest backup` ([ver](#copia-de-seguridad-backup)) |
| Réplica de los datos en un bucket S3 | `python -m trail_harvest s3` ([ver](#réplica-en-s3-s3)) |
| Configurar y probar las notificaciones por Telegram o correo | `python -m trail_harvest notify` ([ver](#notificaciones-notify)) |
| Comprobar la integridad de la BD y de lo descargado (solo lee) | `python -m trail_harvest verify` ([ver](#verificación-verify)) |
| Estado global: fuentes, últimas ejecuciones, backup, espacio (solo lee) | `python -m trail_harvest status` ([ver](#estado-status)) |

Qué hace la aplicación y qué hará: [ROADMAP.md](ROADMAP.md). Lo pendiente,
por orden de prioridad: [TODO.md](TODO.md); lo ya cerrado, con fecha, rama
y commit: [docs/HISTORIAL.md](docs/HISTORIAL.md). Lo nuevo de cada versión:
[CHANGELOG.md](CHANGELOG.md).

---

## Instalación

Requisitos: Python 3.12 o superior, Linux o macOS (el lock usa `fcntl`).

```bash
git clone <repo> trail-harvest && cd trail-harvest
python3 -m venv .venv
.venv/bin/pip install -c constraints.txt -e '.[dev]'
```

> En Debian/Ubuntu sin `python3-venv`, puedes crear el venv sin pip y usar el pip del sistema:
> `python3 -m venv --without-pip .venv && pip --python .venv/bin/python install -c constraints.txt -e '.[dev]'`

Dependencias: `garminconnect` (serie 0.3.x, ≥ 0.3.22), `curl_cffi` y
`requests` (que ya instala `garminconnect`). Nada más, salvo `boto3` si usas
la [réplica en S3](#réplica-en-s3-s3) (`pip install -c constraints.txt -e '.[s3]'`).

Tests (sin red: los clientes de Garmin, Strava, Lichess, Chess.com y FICS se sustituyen por unos falsos):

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
- De las actividades solo documenta la descarga del **fichero original**
  (zip/FIT), el listado y el detalle (también da los
  [datos diarios de salud](#datos-diarios-de-salud-garmin_health)). **`gpx` y `tcx` no están disponibles**: las rutas
  de exportación de Garmin Connect responden 404 incluso en actividades con
  GPS (verificado el 2026-12-13, F-016). Si se piden, quedan como
  `unavailable` y la actividad no falla, pero cuesta una petición por
  actividad y formato. El recorrido completo está en el FIT (y en
  `original.gpx` en las actividades importadas). `json` (detalle) sí funciona.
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
  una ejecución automática nunca hace logins repetidos que puedan hacer que Garmin bloquee la cuenta.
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

# 3. Descarga real de 2 actividades, con log detallado
$TH sync --data-dir $DATA --since 2026-12-01 --limit 2 -v

# 4. Revisar el resultado
ls -R $DATA/garmin/activities | head -30
```

Qué tienes que ver:
- En el paso 2, `Autenticación: clave de la Personal API` y la lista de
  actividades (id, fecha, tipo, nombre). El dry-run **no descarga ni escribe
  nada**: ni ficheros, ni BD, ni log. Solo hace las llamadas de listado.
- En el paso 3, por cada actividad, `✓ original_zip, original_fit`
  (`summary.json` se escribe siempre y no aparece en la lista). Con la clave
  de la Personal API no pidas `--formats gpx` ni `tcx`: siempre salen
  `no disponible` (ver *Limitaciones de la Personal API*).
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

**b) Gradual**: listar primero y descargar poco a poco, a mano o con el timer de systemd:

```bash
# Listar todo el histórico y dejarlo en cola, sin descargar (unos minutos)
$TH sync --data-dir $DATA --full --limit 0

# Descargar por tandas; repetir (o dejarlo al timer de systemd)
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
sqlite3 $DATA/trail-harvest.db "SELECT status, COUNT(*) FROM activities WHERE source = 'garmin' GROUP BY status;"

# Actividades con error y por qué
sqlite3 $DATA/trail-harvest.db "SELECT activity_id, start_time_local, attempts, error_msg
  FROM activities WHERE source = 'garmin' AND status = 'error' ORDER BY start_time_utc DESC;"

# Últimas ejecuciones
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, downloaded, failed,
  pending_remaining, stopped_reason FROM sync_runs WHERE source = 'garmin' ORDER BY id DESC LIMIT 5;"
```

**Bajar todo lo pendiente**: `sync` sin `--limit` trae lo nuevo y vacía la
cola entera:

```bash
$TH sync --data-dir $DATA
```

En modo incremental (sin `--full`), el listado llega hasta 30 días antes de la
última actividad conocida, así que es rápido y encuentra también las que se
subieron tarde. Una subida con más retraso, como una importación antigua,
necesita `--full`. Si hay un backfill a medias, te avisa para que lo continúes
con `--full`.

**Dejarlo automático**: lo lanza un timer de systemd 5 minutos después de
encender el PC: primero Garmin, luego Strava y luego Lichess. Ver
[Ejecución automática (systemd)](#ejecución-automática-systemd).

El log de cada día queda en `$DATA/logs/`. Si una ejecución empieza mientras
otra sigue en marcha, sale enseguida con código 4 sin tocar nada.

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

#### Escenario 4: extraer el original de zips ya descargados (`extract-originals`)

El `original.zip` de una actividad importada en Garmin (p. ej. una grabación
de Runtastic) no trae un FIT, sino un único `<id>_ACTIVITY.gpx` (o `.tcx`).
Desde F-020, `sync` lo extrae como `original.gpx` / `original.tcx`, igual que
`original.fit`. Para las actividades descargadas **antes**, que solo tienen el
zip, hay un paso de mantenimiento que trabaja **en local**, sin pedir nada a
Garmin y sin necesitar autenticación:

```bash
# 1. Ver qué haría (no escribe nada: ni ficheros, ni BD, ni log)
$TH extract-originals --data-dir $DATA --dry-run

# 2. Copia de la BD por si acaso, y extracción real
cp $DATA/trail-harvest.db $DATA/trail-harvest.db.bak-$(date +%F)
$TH extract-originals --data-dir $DATA
```

- Recorre las actividades de Garmin `done` que tienen `original.zip` y ningún
  original extraído (`original_fit`, `original_gpx` ni `original_tcx`). Si el
  zip trae un único `.fit`, `.gpx` o `.tcx`, lo guarda junto al zip y lo
  registra en `files`; si trae varios ficheros, lo deja solo como zip.
- Antes de usar cada zip comprueba que su hash coincide con el de `files`. Un
  zip que falta o no coincide cuenta como fallido (código 1) y se sigue con
  las demás.
- **Se puede repetir sin efectos**: la segunda vez no encuentra nada que
  extraer. No cambia el estado, los intentos ni las demás filas de `files`.
- Usa el mismo lock que `sync` de Garmin: si hay un `sync` en marcha, sale
  con código 4. Sin BD en `--data-dir`, código 2.
- El resumen dice cuántos ha extraído, cuántos zips no tienen un único
  original y cuántos han fallido. El log va al de Garmin del día.

### Opciones de `sync`

| Opción | Por defecto | Descripción |
|---|---|---|
| `--data-dir PATH` | *(obligatoria)* | Carpeta raíz de ficheros, BD y logs. Se crea si no existe. |
| `--dry-run` | | Solo informa (ver arriba). |
| `--limit N` | sin límite | Máximo de actividades a descargar. `0` = solo listar. |
| `--since YYYY-MM-DD` | | Desde esta fecha local, incluida. |
| `--until YYYY-MM-DD` | | Hasta esta fecha local, incluida. |
| `--full` | | Recorre todo el histórico, no solo hasta 30 días antes de la última conocida. |
| `--min-delay` / `--max-delay` | 2 / 6 s | Pausa aleatoria entre actividades (ritmo base). |
| `--batch-size N` | 50 | Actividades por lote. |
| `--batch-pause-min` / `--batch-pause-max` | 60 / 180 s | Pausa larga aleatoria tras cada lote (ritmo base). |
| `--max-cooldowns N` | 3 | Si Garmin sigue bloqueando: enfriamientos seguidos (30–60 min) antes de parar con código 75. `0` = parar enseguida (lo que usa el timer de systemd). |
| `--formats` | `original` | `original`, `gpx`, `tcx`, `json`. Combinables: `--formats original json` o `--formats original,json`. Con la Personal API, `gpx` y `tcx` no están disponibles (404). |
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
   cuanto cambia, así que la siguiente ejecución arranca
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

### Datos diarios de salud (`garmin_health`)

Pasos, pulsaciones, sueño, estrés, resumen diario, peso, VO2 máx., edad
física, zonas de pulso, Body Battery, HRV, SpO2, hidratación, comidas…
(F-048). Usa la misma clave de la Personal API:

```bash
.venv/bin/python -m trail_harvest.collectors.garmin_health sync --data-dir ~/datos/trail-harvest --dry-run
.venv/bin/python -m trail_harvest.collectors.garmin_health sync --data-dir ~/datos/trail-harvest --limit 150
```

- **Va de ayer hacia atrás**, hasta el día de tu primera actividad de Garmin
  (o `--since`), con un máximo de `--limit` días por ejecución (30). La
  siguiente sigue donde se quedó. Hoy no se pide: está a medias.
- **No depende del reloj.** Se piden siempre todos los tipos; los que no mide
  quedan como `no_data`. Si un reloj nuevo los mide, aparecen solos.
- **Vacío no es lo mismo que denegado.** Un día antiguo que vino vacío es
  definitivo (p. ej. de antes de tener el reloj) y solo se vuelve a pedir con
  `--recheck`. Si Garmin deniega un tipo (403), queda como `unavailable` y,
  cuando vuelva a dar acceso, sus días antiguos se piden solos.
- **Los últimos días se repiten** hasta que pasan `--refresh-days` (5), por
  si el reloj sincroniza tarde. Una respuesta más pobre nunca sustituye a lo
  guardado.
- **Si un tipo falla, los demás se guardan** (B-011). El que falla queda
  pendiente y se vuelve a pedir en la siguiente ejecución (código 1). El
  resumen de `sync` lo dice: «8 días incompletos (falta: food)». Solo se para (código 75) si Garmin limita las
  peticiones o si caen 3 tipos seguidos.
- **Son datos de salud:** `garmin/health/` se crea con permisos `0700` y sus
  ficheros, `0600`. En la BD solo va el índice, sin valores.

**Pulsaciones antiguas.** Garmin archiva el detalle (una muestra cada 2 min)
a los 5 meses, más o menos; de los días anteriores, la API solo da el
resumen. En la app del móvil, «Recargar gráfico» lo recupera durante 7 días,
con un límite diario, y entonces también llega por la API (comprobado el
2026-12-24). Para traer un día recargado:

```bash
.venv/bin/python -m trail_harvest.collectors.garmin_health sync --data-dir ~/datos/trail-harvest \
  --since 2026-07-27 --until 2026-07-27 --recheck
```

Con la sesión de `login` en vez de la clave no se ha probado.

---

## Strava

Recoge el histórico de Strava **por su API v3**. El interés está en lo que
**no** está en Garmin: actividades de Polar que llegaron a Strava con una
app de terceros y las grabadas directamente con la app de Strava. Las que
vienen de Garmin se detectan y **solo se enlazan** (tabla `activity_links`),
sin volver a descargarlas.

Limitaciones de la API (con suscripción o sin ella):
- **No da el fichero original** (FIT/GPX/TCX tal como se subió). Da el
  detalle, los *streams* (series por punto: GPS, altitud, pulso, cadencia…) y
  las vueltas. A partir de los streams se genera un `activity.gpx`.
- **Presupuesto de peticiones**: 100 lecturas cada 15 min y 1.000 al día.
  Cada actividad exclusiva cuesta 3 lecturas, así que caben **unas 30 cada
  15 min y unas 330 al día**. El listado cuesta poco: 200 actividades por
  petición.

### 1. Autorización (una sola vez)

1. Crea tu app en **https://www.strava.com/settings/api**:
   - *Authorization Callback Domain*: **`localhost`**.
   - Icono: [assets/icon.png](assets/icon.png).
   - Anota el **Client ID** (no es secreto) y ten a mano el **Client Secret**.
   - El *access token* y el *refresh token* que muestra esa página **no
     sirven**: solo tienen permiso `read` y no dan acceso a las actividades.
2. Ejecuta `auth`:

   ```bash
   .venv/bin/python -m trail_harvest.collectors.strava auth --client-id 106604
   ```

   - Pide el **Client Secret** sin mostrarlo (o lo lee de
     `STRAVA_CLIENT_SECRET`). Nunca se acepta por argumento.
   - Abre el navegador en la página de autorización de Strava. Acepta y
     **marca «Ver datos sobre tus actividades privadas»** (permiso
     `activity:read_all`; sin él solo se recogen las públicas).
   - Strava redirige a `http://localhost:<puerto>/callback`, donde `auth`
     escucha durante 5 min, y guarda los tokens.
   - En una máquina sin navegador: `auth --manual` muestra la URL; ábrela en
     otro equipo y pega la URL de la barra de direcciones (dará error de
     conexión, es normal).

Todo queda en **`~/.config/strava/trail-harvest.json`** (permisos 600,
directorio 700): Client ID, Client Secret, refresh token, access token y su
caducidad, permisos concedidos e id de atleta. `--tokens-dir` cambia el
directorio.

**Renovación.** El access token dura 6 h. En cada `sync`, si le quedan menos
de 1 h, se pide otro con el refresh token. Strava puede devolver un refresh
token nuevo; se guarda en el acto porque el anterior deja de valer. Solo hay
que repetir `auth` si revocas el acceso (strava.com/settings/apps), cambias el
Client Secret o se pierde el fichero. En esos casos `sync` sale con código 3.

### 2. Guía de uso por escenarios

```bash
cd ~/repositorios/trail-harvest
TS=".venv/bin/python -m trail_harvest.collectors.strava"
DATA=~/datos/trail-harvest          # el MISMO --data-dir que Garmin
```

> **Usa el mismo `--data-dir` que Garmin y sincroniza Garmin antes.** Los
> duplicados se detectan contra las actividades de Garmin que ya hay en la BD:
> si Garmin no está, todo parecerá exclusivo y se descargará.

Como con Garmin, todo es `sync` con distintas opciones, el estado vive en la
BD y cualquier ejecución se puede cortar y relanzar.

#### Escenario 1: primer uso (probar que funciona)

```bash
# 1. Autorizar (solo la primera vez)
$TS auth --client-id 106604

# 2. Ver qué hay, sin escribir nada: lista TODO el histórico de Strava
#    (pocas peticiones: 200 actividades cada una) y lo compara con Garmin
$TS sync --data-dir $DATA --dry-run

# 3. Descarga real de 2 actividades exclusivas, con log detallado
$TS sync --data-dir $DATA --limit 2 -v

# 4. Revisar el resultado
ls -R $DATA/strava/activities | head -30
```

Qué tienes que ver:
- En el paso 2, `Autenticación: Strava OAuth2 (atleta …)` y `Actividades
  nuevas en Strava: N (exclusivas: X, ya en Garmin: Y)`, con la lista de las
  exclusivas. Con `-v` también se listan los duplicados y con qué actividad de
  Garmin se emparejan.
- En el paso 3, por cada actividad, `✓ detail, streams, laps, gpx · origen:
  polar` (o `strava`, `garmin`…). En una actividad manual verás `no
  disponible: streams, gpx`.
- En el paso 3 también se registran en la BD **todas** las actividades
  listadas: las exclusivas quedan en cola (`pending`) y los duplicados quedan
  `done` y enlazados.

#### Escenario 2: sincronización completa (traer todo el histórico)

El primer `sync` ya lista todo el histórico, porque no conoce ninguna
actividad. Lo que limita es la descarga de las exclusivas: unas 330 al día.

```bash
nohup $TS sync --data-dir $DATA > ~/trail-harvest-strava.out 2>&1 &
tail -f $DATA/logs/strava-$(date +%F).log      # seguir el progreso
```

- Cuando se agotan las 100 lecturas de la ventana de 15 min, espera solo al
  siguiente cuarto de hora (`Presupuesto de 15 min de Strava agotado…`).
- Cuando se agota el presupuesto **diario**, para con código 75
  (`stopped_reason = daily_limit`) y el progreso guardado. Relanza el mismo
  comando al día siguiente, a partir de la 01:00 en hora peninsular (el
  contador se reinicia a medianoche UTC), o deja que lo haga el
  [timer de systemd](#ejecución-automática-systemd) en el siguiente arranque.
- `--full` hace falta si el listado inicial se cortó a medias: retoma desde
  el cursor guardado (`Continuando el histórico desde antes de …`). También
  para encontrar actividades subidas con más de 30 días de retraso.

#### Escenario 3: usos siguientes (ver qué queda y bajarlo)

**Ver qué queda** (no escribe nada):

```bash
$TS sync --data-dir $DATA --dry-run
```

**Consultas útiles:**

```bash
# Actividades de Strava por estado y origen
sqlite3 $DATA/trail-harvest.db "SELECT status, origin, COUNT(*) FROM activities
  WHERE source = 'strava' GROUP BY status, origin;"

# Duplicados enlazados con Garmin, por método
sqlite3 $DATA/trail-harvest.db "SELECT method, COUNT(*) FROM activity_links
  WHERE source = 'strava' GROUP BY method;"

# Exclusivas descargadas (lo que no estaba en Garmin)
sqlite3 $DATA/trail-harvest.db "SELECT start_time_local, activity_type, origin, name
  FROM activities a WHERE source = 'strava' AND local_path IS NOT NULL
  ORDER BY start_time_utc;"

# Últimas ejecuciones
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, downloaded, failed,
  pending_remaining, stopped_reason FROM sync_runs WHERE source = 'strava'
  ORDER BY id DESC LIMIT 5;"
```

**Bajar lo pendiente:** `$TS sync --data-dir $DATA`. Trae lo nuevo (mira
hasta 30 días antes de la última conocida) y descarga las exclusivas hasta agotar la
cola o el presupuesto diario.

**Automático**: el mismo [timer de systemd](#ejecución-automática-systemd)
que Garmin lo lanza justo después de Garmin, para que encuentre en la BD lo
que Garmin acaba de traer y lo enlace en vez de descargarlo. Si el presupuesto
diario está agotado, para con código 75 y sigue en el siguiente arranque.

Garmin y Strava usan locks distintos (`.lock` y `.lock-strava`), así que
pueden coincidir sin problema. Antes de descargar una actividad de la cola,
Strava vuelve a buscarla en Garmin: si Garmin la trajo
mientras tanto, se enlaza en vez de descargarse.

**Errores que ya no se reintentan** (5 intentos):

```bash
sqlite3 $DATA/trail-harvest.db "UPDATE activities SET status = 'pending', attempts = 0
  WHERE source = 'strava' AND status = 'error';"
```

#### Escenario 4: enlazar exclusivas ya descargadas (`relink`)

Los duplicados de Garmin se buscan al listar y justo antes de descargar. Si
una actividad se descargó como exclusiva y **después** Garmin trae la misma
o su original (o mejoran las reglas de duplicado), se queda sin enlazar. `relink` las
repasa **en local**, sin pedir nada a Strava ni necesitar autorización:

```bash
# 1. Ver qué enlazaría (no escribe nada: ni BD, ni log)
$TS relink --data-dir $DATA --dry-run

# 2. Copia de la BD por si acaso, y enlace real
cp $DATA/trail-harvest.db $DATA/trail-harvest.db.bak-$(date +%F)
$TS relink --data-dir $DATA
```

- Revisa las actividades de Strava descargadas (con carpeta) y sin enlazar,
  con **las mismas reglas que `sync`** (ver *Comportamiento con la API*)
  contra las actividades de Garmin de la BD. Usa también el detalle
  guardado (`activity.json`), que dice con qué dispositivo se grabó.
- Al enlazar solo añade la fila de `activity_links`: **conserva** los
  ficheros, la carpeta (`local_path`) y el estado.
- **Se puede repetir sin efectos**: lo ya enlazado no se vuelve a mirar.
- Usa el lock de Strava: si hay un `sync` de Strava en marcha, sale con
  código 4 (uno de Garmin no molesta). Sin BD en `--data-dir`, código 2.
- Conviene lanzarlo después de un `sync` de Garmin que haya traído
  actividades antiguas. El log va al de Strava del día.

### Opciones de `sync` (Strava)

| Opción | Por defecto | Descripción |
|---|---|---|
| `--data-dir PATH` | *(obligatoria)* | Carpeta raíz. La misma que Garmin. |
| `--dry-run` | | Solo informa: no descarga ni escribe nada. |
| `--limit N` | sin límite | Máximo de actividades exclusivas a descargar. `0` = solo listar. |
| `--since` / `--until YYYY-MM-DD` | | Rango de fechas locales, incluidas. |
| `--full` | | Recorre todo el histórico (para retomar un listado cortado o encontrar subidas con más de 30 días de retraso). |
| `--min-delay` / `--max-delay` | 1 / 3 s | Pausa aleatoria entre actividades. |
| `--batch-size N` | 50 | Actividades por lote. |
| `--batch-pause-min` / `--batch-pause-max` | 30 / 90 s | Pausa tras cada lote. |
| `--max-cooldowns N` | 1 | Si Strava devuelve 429 tras los reintentos: enfriamientos (15–30 min) antes de parar. `0` = parar enseguida (lo que usa el timer de systemd). |
| `--formats` | todos | `detail`, `streams`, `laps`, `gpx` (combinables). `gpx` necesita los streams, aunque no se guarden. |
| `--tokens-dir PATH` | `~/.config/strava` | Dónde está `trail-harvest.json`. |
| `-v`, `--verbose` | | Log detallado en consola. |

`auth` admite `--client-id`, `--manual`, `--no-browser` y `--port`; `relink`, `--data-dir`, `--dry-run` y `-v`.

### Comportamiento con la API (Strava)

- **Presupuesto**: cada respuesta trae `X-ReadRateLimit-Limit` y
  `X-ReadRateLimit-Usage` (15 min y día). Antes de cada petición se
  comprueba. Si a la ventana de 15 min le quedan 3 lecturas o menos, se espera
  al siguiente cuarto de hora. Si al día le quedan 3 o menos, se para con
  código 75 (`daily_limit`). Ese margen deja sitio a la web o la app de Strava.
- **429**: se reintenta al empezar la siguiente ventana. Frena el ritmo como
  en Garmin (ritmo adaptativo, guardado en `sync_state` con `source='strava'`).
  El límite diario **no** frena el ritmo, porque no es un bloqueo.
- **401**: se renueva el token una vez y se repite la petición.
  **403**: falta el permiso `activity:read_all`; repite `auth`.
- **404 en streams o vueltas** (actividades manuales): se registran como
  `unavailable`, no como error.
- **Duplicados de Garmin** (contra las actividades de Garmin de la BD):
  1. por `external_id` (`garmin_push_<id>`, lo que pone Garmin al subir a
     Strava; en las multideporte lleva varios ids y vale cualquiera, p. ej. la
     actividad padre);
  2. si no, por hora de inicio: **mismo segundo** (±2 s), aunque la duración
     no coincida (actividades recortadas en una de las dos plataformas); o
     **±15 min** si Strava dice que viene de Garmin (`external_id garmin_*` o
     dispositivo Garmin), porque en natación en piscina el inicio difiere unos
     minutos, pero solo si es del mismo deporte y la única actividad de
     Garmin en esa ventana (B-008: una sesión de fuerza no se toma por el
     ciclismo que vino después); o ±60 s con la misma duración (±5 %, o
     ±60 s en las cortas). Por hora **nunca se enlazan dos deportes
     distintos**, aunque empiecen a la vez (B-018): si cambiaste el deporte en
     una sola de las dos webs, la de Strava se descarga también.

  Solo cuenta como duplicado una actividad de Garmin **ya descargada con su
  original** (`original.zip`, `.fit`, `.gpx` o `.tcx`). Si la de Garmin está
  pendiente, falló o se descargó sin original, la de Strava se descarga
  igualmente: puede ser la única copia, y es preferible un duplicado
  temporal a perder datos (B-009). Cuando llegue el original de Garmin,
  `relink` la enlaza conservando sus ficheros.

  En tus datos (2026-12-12): 1200 actividades, 864 enlazadas (544 por
  `external_id`, 320 por hora) y 336 exclusivas, todas de 2017–2019 (Polar).
- **Origen** (`activities.origin`): `garmin`, `polar`, `runtastic`, `strava`
  (app de Strava) o `manual`, según `external_id` y `device_name`. `NULL` si
  no se puede saber. Se recalcula con el detalle al descargar.

Los códigos de salida son los de Garmin (ver arriba). El 3 significa
«ejecuta `auth`» y el 75 incluye el presupuesto diario agotado. El log va a
`<data-dir>/logs/strava-YYYY-MM-DD.log`.

---

## Lichess

Recoge **todas tus partidas de ajedrez de Lichess** por su API: una fila por
partida en `chess_games` y el NDJSON original, un fichero por mes, en
`chess/lichess/<cuenta>/`. No hay cola de descarga: la exportación ya trae
la partida entera (jugadores, resultado, apertura, PGN, relojes).

- **Token opcional.** Sin token funciona igual, pero más despacio: unas 25
  partidas/s frente a 60/s con token descargando las propias.
- **Partidas en curso** (también las de correspondencia): no se guardan
  hasta que terminan, pero no se pierden. El cursor no avanza más allá de
  la más antigua que siga abierta.
- **Sin análisis ni precisión**: no se piden (decisión de F-009/F-010).

### 1. Token (opcional, una vez)

1. Créalo en <https://lichess.org/account/oauth/token> **sin marcar ningún
   permiso** (*scope*). Para exportar tus partidas no hace falta ninguno, y
   un token sin permisos no sirve para nada más si se filtrara.
2. Guárdalo:

   ```bash
   .venv/bin/python -m trail_harvest.collectors.lichess token
   ```

   Lo pide sin mostrarlo, comprueba con Lichess que es válido (y de qué
   cuenta es) y lo guarda en `~/.config/trail-harvest/lichess-token` con
   permisos `0600`. También vale la variable `LICHESS_API_TOKEN`, que tiene
   prioridad sobre el fichero, u otro fichero con `--token-file`. **Nunca**
   se pasa como argumento. En el log aparece como `lip_[REDACTED]`.

Con token, `sync` sabe tu usuario sin que se lo digas. Sin token, hay que
indicarlo con `--user`.

### 2. Guía de uso por escenarios

```bash
cd ~/repositorios/trail-harvest
TL=".venv/bin/python -m trail_harvest.collectors.lichess"
DATA=~/datos/trail-harvest          # el MISMO --data-dir que Garmin y Strava
```

#### Escenario 1: primer uso (probar que funciona)

```bash
# 1. Guardar el token (opcional; sin él, añade --user TU_USUARIO a cada sync)
$TL token

# 2. Ver qué hay, sin escribir nada: lista TODO tu histórico de Lichess
$TL sync --data-dir $DATA --dry-run

# 3. Guardar solo 5 partidas, con log detallado
$TL sync --data-dir $DATA --limit 5 -v

# 4. Revisar el resultado
ls -R $DATA/chess/lichess | head
sqlite3 $DATA/trail-harvest.db "SELECT played_at_utc, speed, white, black, result, my_result
  FROM chess_games WHERE source = 'lichess' ORDER BY played_at_utc;"
```

Qué tienes que ver:
- En el paso 2, `Autenticación: token personal` (o `anónima`), `Exportando
  partidas de <cuenta>…`, una línea por tanda (`hasta AAAA-MM-DD: N
  recibidas, +N nuevas`) y `Partidas nuevas de <cuenta> en Lichess: N` con
  las 20 más recientes. Al final, el **recuento**: lo que dice Lichess
  frente a lo que habría en la BD.
- En el paso 3, `--limit 5 alcanzado.` y 5 filas en `chess_games`.

#### Escenario 2: traer todo el histórico

```bash
$TL sync --data-dir $DATA
```

Pide las partidas de 300 en 300 (`--batch-size`), de la más antigua a la
más reciente, y guarda cada tanda (ficheros y BD) antes de pedir la
siguiente. Si se corta (Ctrl+C, sin red, 429), **relanza el mismo comando**:
sigue desde la última tanda guardada. Con miles de partidas tarda unos
minutos.

#### Escenario 3: usos siguientes

**Bajar lo nuevo:** el mismo `$TL sync --data-dir $DATA`. Solo pide lo
posterior a la última vez. Si no hay nada nuevo, no escribe nada.

**Consultas útiles:**

```bash
# Partidas por ritmo y resultado
sqlite3 $DATA/trail-harvest.db "SELECT speed, my_result, COUNT(*) FROM chess_games
  WHERE source = 'lichess' GROUP BY speed, my_result;"

# Últimas ejecuciones
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, failed, stopped_reason, exit_code
  FROM sync_runs WHERE source = 'lichess' ORDER BY id DESC LIMIT 5;"
```

**Si el recuento no cuadra** (`Lichess cuenta N partidas …; en la BD hay
M`): repasa todo el histórico con `--full`. No duplica nada: solo añade lo
que falte. Lichess no documenta qué incluye exactamente su número (por
ejemplo, partidas importadas), así que una diferencia pequeña y estable
puede ser normal.

**Automático**: el [timer de systemd](#ejecución-automática-systemd) lo
lanza en cada arranque, después de Garmin y Strava. Sin partidas nuevas
tarda ~1 s.

**Token caducado o revocado:** `sync` sale con código 3. Crea otro y repite
`$TL token`.

### Opciones de `sync` (Lichess)

| Opción | Por defecto | Descripción |
|---|---|---|
| `--data-dir PATH` | *(obligatoria)* | Carpeta raíz. La misma que Garmin y Strava. |
| `--user NOMBRE` | el dueño del token | Cuenta de Lichess. Obligatoria sin token. |
| `--dry-run` | | Solo informa: no escribe ficheros, BD ni log. |
| `--limit N` | sin límite | Máximo de partidas nuevas a guardar. La siguiente ejecución sigue donde se quedó. |
| `--full` | | Ignora el cursor y repasa todo el histórico (sin duplicar). |
| `--batch-size N` | 300 | Partidas por petición (1–1000). |
| `--max-cooldowns N` | 1 | Si Lichess sigue limitando (429): enfriamientos (10–20 min) antes de parar con código 75. |
| `--token-file PATH` | `$LICHESS_API_TOKEN` o `~/.config/trail-harvest/lichess-token` | Fichero del token. |
| `-v`, `--verbose` | | Log detallado en consola. |

### Comportamiento con la API (Lichess)

- **Una petición a la vez**, con 1–3 s de pausa entre tandas.
- **429**: espera 1 minuto (lo que pide Lichess) y reintenta, con el mismo
  ritmo adaptativo que Garmin y Strava (`sync_state` con `source='lichess'`).
- **5xx o red**: reintentos con backoff; si persiste, código 75 con lo ya
  guardado intacto.
- **401/403** (token rechazado): código 3. **404**: el usuario no existe.
- **Partida ilegible** en la exportación: se cuenta como fallida (código 1)
  y se sigue con el resto.
- **Cursor** (`sync_state`, clave `cursor_ms:<cuenta>`): instante de inicio
  desde el que pedir la próxima vez. Si hay partidas en curso, se queda en
  la más antigua de ellas: mientras dure una partida por correspondencia,
  cada sync vuelve a pedir desde su inicio (lo ya guardado se ignora).

Los códigos de salida son los de Garmin (ver arriba). El 3 significa «crea
otro token y ejecuta `token`». El log va a `<data-dir>/logs/lichess-YYYY-MM-DD.log`.

---

## Chess.com

Recoge **todas tus partidas de ajedrez de Chess.com** por su API pública
(*Published-Data*): una fila por partida en `chess_games` y la respuesta
original de cada mes en `chess/chesscom/<cuenta>/`. Como en Lichess, no hay
cola de descarga: el archivo mensual ya trae la partida entera.

- **Sin token ni contraseña.** La API es pública; solo hace falta tu nombre
  de usuario, que se guarda una vez con `user` (no es un secreto, pero
  tampoco va en el repo).
- **Por meses.** Chess.com publica cada partida en el archivo del mes en que
  **terminó** (UTC). Los meses cerrados no se vuelven a pedir; el mes en
  curso, sí, en cada sync.
- **Correspondencia (*daily*)**: el archivo solo trae partidas terminadas,
  así que una partida larga aparece sola en el mes en que acaba, sin nada que
  vigilar.
- **Sin análisis ni precisión**: no se piden (decisión de F-009).

### 1. Usuario (una vez)

```bash
.venv/bin/python -m trail_harvest.collectors.chesscom user TU_USUARIO
```

Comprueba con Chess.com que el usuario existe y lo guarda (en minúsculas) en
`~/.config/trail-harvest/chesscom-user` con permisos `0600`. También vale la
variable `CHESSCOM_USERNAME`, que tiene prioridad sobre el fichero, otro
fichero con `--user-file`, o `--user` en cada `sync`, que manda sobre todo.
El servicio de systemd usa el guardado.

### 2. Guía de uso por escenarios

```bash
cd ~/repositorios/trail-harvest
TC=".venv/bin/python -m trail_harvest.collectors.chesscom"
DATA=~/datos/trail-harvest          # el MISMO --data-dir que Garmin y Strava
```

#### Escenario 1: primer uso (probar que funciona)

```bash
# 1. Guardar el usuario (solo la primera vez)
$TC user TU_USUARIO

# 2. Ver qué hay, sin escribir nada: pide TODOS los meses con partidas
$TC sync --data-dir $DATA --dry-run

# 3. Traerlo todo, con log detallado
$TC sync --data-dir $DATA -v

# 4. Revisar el resultado
ls -R $DATA/chess/chesscom | head
sqlite3 $DATA/trail-harvest.db "SELECT played_at_utc, speed, white, black, result, my_result
  FROM chess_games WHERE source = 'chesscom' ORDER BY played_at_utc;"
```

Qué tienes que ver:
- En el paso 2, `Chess.com: N meses con partidas de <cuenta>; se piden N`,
  una línea por mes (`AAAA/MM: N partidas, +N nuevas`, con `· mes abierto`
  en el actual) y `Partidas nuevas de <cuenta> en Chess.com: N` con las 20
  más recientes. Al final, el **recuento**: las partidas puntuables según
  las estadísticas de Chess.com frente a las de la BD.
- En el paso 3, lo mismo con `· fichero actualizado` en cada mes, y las filas
  en `chess_games`.

No hay `--limit`: cada petición es un mes entero y se guarda antes de pedir
el siguiente. Con unos años de partidas son unas decenas de peticiones. Si
se corta (Ctrl+C, sin red, 429), **relanza el mismo comando**: sigue por el
primer mes que no se guardó.

#### Escenario 2: usos siguientes

**Bajar lo nuevo:** el mismo `$TC sync --data-dir $DATA`. Pide solo el mes
en curso (y el anterior, los dos primeros días del mes; ver *Comportamiento*).
El fichero del mes solo se reescribe si la respuesta ha cambiado.

**Consultas útiles:**

```bash
# Partidas por ritmo y resultado
sqlite3 $DATA/trail-harvest.db "SELECT speed, my_result, COUNT(*) FROM chess_games
  WHERE source = 'chesscom' GROUP BY speed, my_result;"

# Últimas ejecuciones
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, failed, stopped_reason, exit_code
  FROM sync_runs WHERE source = 'chesscom' ORDER BY id DESC LIMIT 5;"
```

**Si el recuento no cuadra** (`Chess.com cuenta N partidas en sus
estadísticas; en la BD hay M puntuables`): vuelve a pedir todos los meses
con `--full`. No duplica nada. Las estadísticas se actualizan con retraso
(12–24 h), así que justo después de jugar es normal que no cuadre.

**Automático**: el [timer de systemd](#ejecución-automática-systemd) lo
lanza en cada arranque, el último. Sin partidas nuevas tarda ~3 s (pide
solo el mes en curso).

**Cambiar de cuenta:** `$TC user OTRO_USUARIO`. Cada cuenta tiene su
carpeta y su cursor.

### Opciones de `sync` (Chess.com)

| Opción | Por defecto | Descripción |
|---|---|---|
| `--data-dir PATH` | *(obligatoria)* | Carpeta raíz. La misma que Garmin y Strava. |
| `--user NOMBRE` | el guardado con `user` | Cuenta de Chess.com. |
| `--dry-run` | | Solo informa: no escribe ficheros, BD ni log. |
| `--full` | | Ignora el cursor y vuelve a pedir todos los meses (sin duplicar). |
| `--max-cooldowns N` | 1 | Si Chess.com sigue limitando (429): enfriamientos (10–20 min) antes de parar con código 75. |
| `--user-file PATH` | `$CHESSCOM_USERNAME` o `~/.config/trail-harvest/chesscom-user` | Fichero del usuario (también en `user`). |
| `-v`, `--verbose` | | Log detallado en consola. |

### Comportamiento con la API (Chess.com)

- **Una petición a la vez**, con 1–3 s de pausa entre meses: Chess.com no
  limita las peticiones en serie, pero responde 429 a las paralelas.
- **429**: espera 1 minuto y reintenta, con el ritmo adaptativo común
  (`sync_state` con `source='chesscom'`). **5xx o red**: reintentos con
  backoff; si persiste, código 75 con lo ya guardado intacto.
- **404/410** (el usuario no existe o está cerrado): código 3, «guarda el
  correcto con `user`».
- **Cursor** (`sync_state`, clave `month_cursor:<cuenta>`): primer mes que
  aún puede cambiar. Chess.com refresca sus datos cada 12–24 h, así que un
  mes se da por **cerrado 2 días después de terminar**: hasta entonces se
  sigue pidiendo, y así entran las partidas de las últimas horas del mes.
- **Mes ilegible** (JSON roto): se cuenta como fallo (código 1), no se
  guarda y el cursor se queda en ese mes para reintentarlo la próxima vez.
  Una **partida** ilegible también cuenta como fallo, pero queda en el
  fichero en bruto.
- **Mes incompleto**: si a la respuesta le falta alguna partida que el fichero
  del mes ya tenía, se conserva el fichero, se cuenta como fallo y se
  reintenta igual. Las partidas nuevas que traiga sí entran en la BD. Si
  Chess.com ha retirado de verdad una partida, mueve el fichero a otra carpeta
  y la siguiente sync guardará la respuesta nueva.
- **Recuento**: suma victorias, derrotas y tablas de cada ritmo en
  `/stats` y lo compara con las partidas puntuables de la BD (`/stats` no
  cuenta las amistosas; comprobado con datos reales, 2026-12-13). Solo
  avisa; si `/stats` falla, se omite.

Los códigos de salida son los de Garmin (ver arriba). El log va a
`<data-dir>/logs/chesscom-YYYY-MM-DD.log`.

---

## FICS

Recoge **todas tus partidas de ajedrez de FICS** (Free Internet Chess
Server) desde la [FICS Games Database](https://www.ficsgames.org), con el
**tiempo empleado en cada jugada**: una fila por partida en `chess_games` y
las partidas en PGN, por mes, en `chess/fics/<cuenta>/`. Como en Lichess y
Chess.com, no hay cola de descarga.

- **Sin token ni contraseña.** La web es pública; solo hace falta tu nombre
  de usuario, que se guarda una vez con `user` (se comprueba con `finger`
  en el servidor de juego, por telnet y como invitado).
- **Por años.** La web da las partidas de un jugador por año completo, en un
  zip con un PGN. Los años cerrados no se vuelven a pedir; el año en curso,
  como mucho cada 12 h.
- **Una web de voluntarios** (la mantienen seberg y Ludens) que ya sufre
  crawlers: el recolector va despacio (45–90 s entre años), con su propio
  User-Agent y solo pide tu cuenta. Su uso se consultó con Ludens (F-030).
- **Tiempos por jugada**: el PGN trae `{[%emt H:MM:SS]}` tras cada jugada
  (tiempo empleado, no reloj restante); también van en `raw_json`.

### 1. Usuario (una vez)

```bash
.venv/bin/python -m trail_harvest.collectors.fics user TU_USUARIO
```

Comprueba con `finger` que el usuario existe en FICS (con el nombre
completo: FICS completa prefijos, y eso no vale) y lo guarda, tal como lo
escribe FICS, en `~/.config/trail-harvest/fics-user` con permisos `0600`.
También vale la variable `FICS_USERNAME`, que tiene prioridad sobre el
fichero, otro fichero con `--user-file`, o `--user` en cada `sync`, que manda
sobre todo. El servicio de systemd usa el guardado.

### 2. Guía de uso por escenarios

```bash
cd ~/repositorios/trail-harvest
TF=".venv/bin/python -m trail_harvest.collectors.fics"
DATA=~/datos/trail-harvest          # el MISMO --data-dir que los demás
```

#### Escenario 1: primer uso (traer todo el histórico)

```bash
# 1. Guardar el usuario (solo la primera vez)
$TF user TU_USUARIO

# 2. Traerlo todo, con log detallado (unos 15 minutos: pausas largas)
$TF sync --data-dir $DATA -v

# 3. Revisar el resultado
ls -R $DATA/chess/fics | head
sqlite3 $DATA/trail-harvest.db "SELECT played_at_utc, speed, white, black, result, my_result
  FROM chess_games WHERE source = 'fics' ORDER BY played_at_utc;"
```

Aquí no conviene empezar con `--dry-run`: haría las mismas descargas que la
sincronización real, y la web limita (429).

Qué tienes que ver: una línea por año, del actual hacia atrás
(`AAAA: N partidas, +N nuevas · M ficheros de mes actualizados`, con
`· año abierto` en el actual), y al final el **recuento**: las puntuables
según `finger` frente a las de la BD. La vuelta atrás para sola cuando la BD
ya tiene todas las puntuables de `finger` (sin bughouse, que la web no
guarda), así que no se piden los años anteriores a tu cuenta.

Si se corta (Ctrl+C, sin red, 429), **relanza el mismo comando**: cada año
se guarda al recibirlo y la siguiente ejecución sigue por el primero que
falta. En la prueba real (2026-12-14) la web respondió 429 tras 11 años
pedidos en 5 minutos con pausas más cortas; el recolector espera 5 minutos
(o lo que diga `Retry-After`), frena y reintenta.

#### Escenario 2: usos siguientes

**Bajar lo nuevo:** el mismo `$TF sync --data-dir $DATA`. Pide solo el año
en curso, y no más de una vez cada 12 h: si acabas de sincronizar, no pide
nada. En los dos primeros días de enero pide también el año anterior.

**Consultas útiles:**

```bash
# Partidas por ritmo y resultado
sqlite3 $DATA/trail-harvest.db "SELECT speed, my_result, COUNT(*) FROM chess_games
  WHERE source = 'fics' GROUP BY speed, my_result;"

# Segundos empleados en cada jugada de la última partida
sqlite3 $DATA/trail-harvest.db "SELECT json_extract(raw_json, '$.move_times_s')
  FROM chess_games WHERE source = 'fics' ORDER BY played_at_utc DESC LIMIT 1;"

# Últimas ejecuciones
sqlite3 $DATA/trail-harvest.db "SELECT started_at, found, failed, stopped_reason, exit_code
  FROM sync_runs WHERE source = 'fics' ORDER BY id DESC LIMIT 5;"
```

**Si el recuento no cuadra** (`finger cuenta N puntuables (…); en la BD hay
M`): vuelve a pedir todos los años con `--full` (unos 28 años desde 1999,
con pausas: media hora larga). No duplica nada.

**Automático**: el [timer de systemd](#ejecución-automática-systemd) lo
lanza en cada arranque, el último. Normalmente no pide nada (12 h) o pide
un año (2 peticiones a la web y un `finger`).

**Si la web no responde** (5xx o sin red tras los reintentos): se traen las
partidas **nuevas** por **GameBot**, en el servidor de juego (telnet, como
invitado), una a una y sin tiempos por jugada. El sync termina igualmente
con código 75 y la próxima ejecución vuelve a probar la web: cuando da esas
partidas, **sustituyen** a las de GameBot (en la BD y en el fichero), ya con
tiempos. Si la caída dura, avisa a Ludens (<fics.ludens@gmail.com>): lo
pidió él.

```bash
# Partidas que siguen sin tiempos (traídas por GameBot)
sqlite3 $DATA/trail-harvest.db "SELECT game_id, played_at_utc, white, black FROM chess_games
  WHERE source = 'fics' AND json_extract(raw_json, '$.via') = 'gamebot';"
```

### Opciones de `sync` (FICS)

| Opción | Por defecto | Descripción |
|---|---|---|
| `--data-dir PATH` | *(obligatoria)* | Carpeta raíz. La misma que los demás. |
| `--user NOMBRE` | el guardado con `user` | Cuenta de FICS. |
| `--dry-run` | | Solo informa: no escribe ficheros, BD ni log. Hace las mismas descargas. |
| `--full` | | Pide todos los años desde 1999, aunque ya estén (sin duplicar). |
| `--max-cooldowns N` | 1 | Si la web sigue limitando (429): enfriamientos (20–40 min) antes de parar con código 75. |
| `--user-file PATH` | `$FICS_USERNAME` o `~/.config/trail-harvest/fics-user` | Fichero del usuario (también en `user`). |
| `-v`, `--verbose` | | Log detallado en consola. |

### Comportamiento con la web (FICS)

- **Una petición a la vez**, con 45–90 s entre años (× el factor de ritmo
  adaptativo, en `sync_state` con `source='fics'`).
- **Cookie de visitante**: la web solo da la descarga con la cookie `fv`,
  que pone su portada. Se pide la portada una vez por ejecución (y otra si
  la cookie caduca a mitad).
- **429**: espera `Retry-After` o 5 minutos y reintenta. **5xx o red**:
  reintentos con backoff; si persiste, código 75 con lo ya guardado intacto.
- **Usuario que no existe** (en `finger` o en la web): código 3.
- **Años** (`sync_state`): `years_done:<cuenta>`, años cerrados ya pedidos
  (un año se cierra 2 días después de terminar, en UTC);
  `year_fetched_at:<cuenta>:<año>`, última petición del año abierto;
  `oldest:<cuenta>`, el año más antiguo que cuenta, fijado al terminar la
  primera vuelta atrás (las siguientes no bajan de él ni consultan `finger`
  para eso).
- **Fecha**: `Date`/`Time` del PGN es el inicio en **hora del servidor**:
  del Este desde el 2014-12-05 y del Pacífico antes (página *About* de la
  web; comprobado con `history` del servidor). Se guarda en UTC.
- **Partidas aplazadas**: la web las archiva por el año en que terminan,
  pero conservan la fecha de inicio. Van al fichero del mes de su inicio.
- **Partida ilegible** (sin `FICSGamesDBGameNo`): fallo (código 1); el año
  no se da por hecho y se vuelve a pedir la próxima vez.
- **Respaldo por GameBot** (solo si la web no responde, no ante un 429, ni
  en `--dry-run`, ni si aún no hay partidas tuyas en la BD): `history -bot`
  y `next -bot` de la más reciente hacia atrás hasta la primera ya guardada;
  por cada una, `examine`, `forward 999` y `moves`, con 3–8 s entre
  partidas y como mucho 100 por ejecución. Se comprueba que los jugadores y
  el número de jugadas coinciden con el listado. El inicio sale del mensaje
  de GameBot, que lleva la zona horaria (el epoch de su listado va
  desplazado y no se usa). Si GameBot avisa o falla, el respaldo se corta y
  lo traído queda guardado.

Los códigos de salida son los de Garmin (ver arriba). El log va a
`<data-dir>/logs/fics-YYYY-MM-DD.log`.

---

## Todos a la vez (`sync --all`)

```bash
.venv/bin/python -m trail_harvest sync --all --data-dir ~/datos/trail-harvest
```

Lanza el `sync` de cada recolector, uno detrás de otro: Garmin,
los datos de salud de Garmin (`garmin-health`), Strava,
Lichess, Chess.com y FICS. Es lo que ejecuta el [servicio de systemd](#ejecución-automática-systemd).
Cada uno funciona exactamente igual que por separado: su ritmo, su lock, su
log y su resumen. Antes hay que haber hecho la autenticación de cada uno
(`api-key`, `auth`, `token`, `user`).

- **El fallo de uno no impide los demás.** Al final, un resumen con el
  código de salida de cada fuente y sus novedades, leídas de la fila que
  cada recolector deja en `sync_runs`:

  ```text
  garmin   :   0  ok · 2 nuevas, 2 descargadas
  strava   :   0  ok · 2 nuevas, 0 descargadas
  ```

  El número es el **código de salida** (0 = ok), no las novedades. En
  Strava, las nuevas que ya están en Garmin se enlazan y no se descargan
  (de ahí «0 descargadas»). Si un recolector para antes de registrar su
  ejecución (lock, autenticación), solo sale el código. `sync --all` sale con 0 si todas fueron
  bien y, si no, con el primer código distinto de 0 (mismos códigos que los
  recolectores). Ctrl+C para la fuente en curso y no lanza las siguientes
  (código 130).
- **Antes de lanzar nada**, comprueba que las opciones de todas las fuentes
  son válidas: un error en el fichero sale con código 2 sin tocar nada.
- **Solo algunas:** `sync lichess chesscom --data-dir …`, en el orden dado.
- `--dry-run`, `-v` y `--max-cooldowns N` se pasan a todas las fuentes
  (`--max-cooldowns` manda sobre el fichero).
- Su propio log (cabeceras y resumen) va a `<data-dir>/logs/all-YYYY-MM-DD.log`;
  el de cada fuente, al suyo de siempre.

### Fichero de configuración (opcional)

Sin fichero, `sync --all` lanza todas las fuentes con sus valores por
defecto y hace falta `--data-dir`. Para cambiar eso, crea
`~/.config/trail-harvest/config.toml` (u otro, con `--config`):

```toml
# Carpeta de datos (--data-dir manda sobre ella)
data_dir = "~/datos/trail-harvest"

# Qué fuentes lanza --all y en qué orden (Garmin antes que Strava)
sources = ["garmin", "garmin-health", "strava", "lichess", "chesscom", "fics"]

# Directorio de consolidate (por defecto «consolidate»; relativo a data_dir)
consolidate_dir = "consolidate"

# Destino de backup (ruta absoluta; mejor en otro disco). --output manda
backup_dir = "/media/usb/trail-harvest-backup"

# Una sección opcional por fuente, con opciones de su `sync`:
# el nombre de la opción con «_» en vez de «-»
[garmin]
formats = ["original", "json"]  # --formats original json
max_delay = 8                   # --max-delay 8

[lichess]
batch_size = 500                # --batch-size 500

# Notificaciones al terminar (ver «Notificaciones»)
[notify]
when = "changes"                # changes | always | failures
summary = true                  # lo nuevo y los totales de cada fuente

# Réplica en un bucket (ver «Réplica en S3»)
[s3]
bucket = "mi-bucket"
prefix = "trail-harvest"
profile = "default"
```

- `true` equivale a poner la opción (`full = true` → `--full`); `false`, a
  no ponerla. Una lista da varios valores.
- **Sin cuentas ni secretos.** Cada recolector usa la cuenta de su token o
  usuario guardado, y los secretos siguen en sus ficheros `0600`. `user`,
  `data_dir`, `consolidate_dir`, `dry_run` y `verbose` no se admiten dentro
  de una sección.
- Una clave desconocida, una fuente que no existe o una opción que el
  recolector no acepta dan código 2 con un mensaje que dice dónde está el
  error.

---

## Notificaciones (`notify`)

Al terminar, `sync` puede enviar un resumen por **Telegram**, por **correo** o
por los dos. Se configura una vez, en una terminal:

```bash
.venv/bin/python -m trail_harvest notify telegram   # token del bot (de @BotFather) y chat
.venv/bin/python -m trail_harvest notify email      # servidor SMTP, usuario y contraseña
.venv/bin/python -m trail_harvest notify test       # prueba por los canales configurados
```

- Cada uno **envía una prueba y solo guarda los datos si llega**, en
  `~/.config/trail-harvest/telegram.json` y `email.json` (`0600`). Para dejar
  de usar un canal, borra su fichero o quítalo de `channels`.
- **Telegram:** crea el bot con @BotFather (`/newbot`) y escríbele un mensaje
  cuando se te pida; así se encuentra el chat (o indícalo con `--chat-id`).
- **Correo:** siempre cifrado (puerto 465 SSL, los demás STARTTLS). Con Gmail
  hace falta una [contraseña de aplicación](https://support.google.com/accounts/answer/185833),
  no la de la cuenta.
- Un fallo al notificar se anota en el log y no cambia el código de `sync`.
  Con `--dry-run` o Ctrl+C no se notifica.
- La [réplica en S3](#réplica-en-s3-s3) avisa por los mismos canales, solo si falla.
- **Datos que no coinciden con lo guardado.** Si Chess.com, Lichess o FICS dan
  otra versión de una partida que ya tienes (jugadas, resultado, fecha, ritmo,
  si es puntuable, variante o puntuaciones), se conserva la tuya y el aviso lo
  dice, sea cual sea `when` y sin contarlo como fallo:

  ```
  ⚠ No coincide con lo guardado (se conserva lo tuyo):
    partida live/123 (2026-12-20) · cambios: el resultado
  ```

  Con la fecha, la distancia y la duración de las actividades de Garmin y Strava,
  igual. El **nombre y el deporte** los corriges tú en la web: se actualizan en la
  BD sin avisar (queda en el log), y los ficheros descargados no se tocan. **Cada fuente se compara solo consigo misma**: que la copia
  de Strava no sea igual que la original de Garmin es normal y no se avisa, y
  enlazarlas no cambia ninguna de las dos. Se comparan las de los últimos 30
  días; con `--full`, todas.

  Se avisa una vez por diferencia, y otra si la web la vuelve a cambiar. Solo
  se comparan las partidas que se vuelven a pedir: en Chess.com, el mes
  abierto; en FICS, el año abierto; en Lichess, casi ninguna. Para repasarlas
  todas, `sync --full` del recolector; el aviso sale en el siguiente `sync` de
  esa fuente con `python -m trail_harvest`. No se comparan los nombres (cambian
  si alguien renombra o cierra su cuenta) ni la apertura.

La sección `[notify]` del [fichero de configuración](#fichero-de-configuración-opcional)
es opcional:

| Clave | Valores |
|---|---|
| `when` | `changes` (por defecto): si se descargó algo o falló alguna fuente. `always`: siempre. `failures`: solo fallos. |
| `channels` | `["telegram", "email"]`; por defecto, los que estén configurados. |
| `ignore_new` | Fuentes cuyas novedades no bastan para avisar (sus fallos sí). `garmin-health` trae datos nuevos casi a diario: con `["garmin-health"]` solo avisan las actividades y partidas. |
| `summary` | `true`: añade a cada fuente con novedades lo nuevo y sus totales. Por defecto, `false`. |
| `verify_days` | `30` por defecto: si hace más días que no se pasa un `verify` completo, el aviso lo recuerda. Solo se añade a un aviso que ya se iba a enviar. `0`: nunca. |
| `s3_verify_days` | `180` por defecto: lo mismo con `s3 --verify`, si hay sección `[s3]`. `0`: nunca. |

**Otros fallos que avisan**, con cualquier valor de `when`: la réplica en S3,
`consolidate` (se niega o falla) y, en `sync --all`, un `config.toml` con
errores. En este último caso no se puede leer `[notify]`, así que se usan todos
los canales con credenciales. Que trail-harvest se ejecute, y que el propio
aviso funcione, le toca vigilarlo a quien administra el equipo.

**Resumen (`summary = true`):**

```
✓ garmin: ok
   +2 actividades · 31,3 km · 1 h 40 min
   Total: 870 actividades · 13.333 km · 898 h
✓ chesscom: ok
   +3 partidas · 1 victoria, 2 derrotas, 0 tablas · blitz 1499 → 1491 (−8)
   Total: 776 partidas · 430 victorias (+1), 321 derrotas (+2), 25 tablas
✓ fics: ok · 0 nuevas, 0 descargadas
```

- **Solo actividades y partidas.** De la salud no se envía ningún dato: sigue
  con su línea de siempre.
- **Strava** cuenta las actividades que no están ya en Garmin.
- **Puntuación**, por ritmo y variante: de la que tenías antes de las partidas
  nuevas a la de después. No aparece en FICS (no dice con cuánto te quedas), en
  las partidas por correspondencia ni en las que no puntúan.
- Si algo falló o quedó sin descargar, se mantiene también el recuento
  («2 nuevas, 1 descargadas, 1 fallidas»).

---

## Consolidación (`consolidate`)

```bash
.venv/bin/python -m trail_harvest consolidate --data-dir ~/datos/trail-harvest
```

`sync` descarga los datos y los deja **tal como los dan los proveedores**.
`consolidate` es un paso aparte que **solo lee** lo descargado (la BD, en
modo solo lectura) y genera ficheros derivados en su propio directorio,
`<data-dir>/consolidate/`. Nunca modifica lo descargado ni la BD, y `sync`
nunca lee ni escribe lo consolidado: se puede borrar entero y regenerarlo
sin pedir nada a los proveedores (F-036).

Por ahora genera:

| Fichero | Contenido |
|---|---|
| `chess.pgn` | Todas las partidas de ajedrez (Lichess, Chess.com y FICS) en un único PGN, ordenadas por hora de inicio UTC (F-035). |

**`chess.pgn`.** Cada partida es el PGN que guardó `sync`, con sus
etiquetas y jugadas intactas (relojes `[%clk]` de Lichess y Chess.com,
tiempos `[%emt]` de FICS). Solo se **añaden** las etiquetas que falten,
nunca se sobrescribe una que ya trae:

- `[Platform "lichess|chesscom|fics"]` y `[PlatformGameId "…"]`: la partida
  en `chess_games` (`source`, `game_id`). Sirven para filtrar por plataforma
  en el programa de ajedrez y para enlazar con la BD.
- `[UTCDate]` y `[UTCTime]`, desde `played_at_utc`, si no las trae: en FICS,
  `Date`/`Time` son la hora del servidor (se quedan como están).

Las partidas de Chess960 (Chess.com) van tal cual llegan, con `Variant`,
`SetUp` y `FEN` (enroque estilo Shredder-FEN, `GAga`). python-chess y
Lichess las leen bien; algún programa antiguo o un visor sencillo de PGN
podría no entenderlas. Las partidas sin PGN en la BD no se incluyen (el
resumen las cuenta).

- **Por defecto, solo reescribe lo que cambia:** genera el contenido y lo
  compara con el fichero; si es igual, no lo toca. Con `--full` reescribe
  todo igualmente.
- **Nunca sustituye un fichero por otro con menos partidas** (ni por uno
  vacío) sin pedirlo (B-010). `sync` no borra partidas, así que si la BD da
  menos de las que ya tiene `chess.pgn` es una anomalía: BD vacía,
  restaurada de una copia antigua, de un esquema anterior o equivocada. Deja
  el fichero como estaba, explica el motivo (`3 → 2`) y sale con código 1,
  también con `--full` y en `--dry-run`. Si la reducción es legítima (p. ej.
  se borraron partidas a mano), `--allow-shrink` la permite.
- `--dry-run`: dice qué escribiría, sin escribir nada (ni log).
- El directorio se cambia con `consolidate_dir` en el
  [fichero de configuración](#fichero-de-configuración-opcional) (relativo
  a `data_dir` si no es absoluto). No puede ser la carpeta de datos ni estar
  en `garmin/`, `strava/`, `chess/` o `logs/`: ahí escribe `sync` (código 2).
- Sin BD (no se ha hecho ningún `sync`), código 2. Si no puede escribir,
  si la BD no se puede leer (corrupta, o no es SQLite) o si se niega a
  sustituir un fichero, código 1 sin tocar nada de lo consolidado.
- Su log va a `<data-dir>/logs/consolidate-YYYY-MM-DD.log`.
- El [servicio de systemd](#ejecución-automática-systemd) lo lanza después
  de `sync --all`.

---

## Copia de seguridad (`backup`)

```bash
.venv/bin/python -m trail_harvest backup --data-dir ~/datos/trail-harvest --output /media/usb/trail-harvest-backup
```

trail-harvest existe para conservar una copia de lo que hay en las fuentes
originales; `backup` protege esa copia. Hace siempre las dos cosas (F-041):

- una **instantánea de la BD** con la Backup API de SQLite, coherente aunque
  haya una sync en marcha, y **validada** (`integrity_check`,
  `foreign_key_check`, versión del esquema y recuentos) antes de darla por
  buena;
- un **espejo de los originales** (`garmin/`, `strava/`, `chess/` y `logs/`),
  incremental: solo copia lo nuevo o lo que ha cambiado (con tus datos, la
  primera vez unos 350 MB; después, segundos).

```
<destino>/
├── snapshots/AAAA-MM-DDTHHMMSSZ/   # una por ejecución
│   ├── trail-harvest.db            # la BD, autónoma (sin -wal)
│   ├── manifest.json               # versiones, recuentos, qué se copió y qué no
│   └── SHA256SUMS
├── files/                          # espejo de los originales, con su SHA256SUMS
└── versions/AAAA-MM-DDTHHMMSSZ/    # lo que el espejo tenía antes de sustituirlo
```

- **El destino es obligatorio:** `--output` o `backup_dir` (ruta absoluta)
  en el [fichero de configuración](#fichero-de-configuración-opcional). Sin
  destino, o si está dentro de la carpeta de datos, código 2.
- **Avisa si el destino está en el mismo disco físico** que los datos
  (atraviesa LVM y cifrado): protege de borrados y corrupción, pero no de un
  fallo del disco. Para eso, otro dispositivo (USB, NAS, otro equipo). Si no
  se puede saber (p. ej. una unidad de red), también lo dice.
- **Nunca borra nada del destino.** Un fichero que desaparece de los datos se
  conserva en el espejo; uno que cambia (p. ej. el mes en curso de ajedrez)
  se guarda antes en `versions/` (los logs, que solo crecen, se sustituyen).
- **No copia un original dañado sobre la copia buena:** si el sha256 de un
  fichero ya no coincide con el registrado en la BD, lo deja como estaba en
  el espejo, lo anota en el manifiesto y sale con código 1. Lo mismo con un
  fichero de ajedrez al que le faltan partidas que están en la BD.
- **Avisa si falta un fichero** que la BD da por guardado, **o si no se puede
  leer** (p. ej. un sector dañado): lo nombra, dice si
  la copia lo tiene (para recuperarlo de `files/`) y sale con código 1. Lo
  demás se copia igual.
- **Se puede lanzar durante una sync:** la BD se copia antes de mirar los
  ficheros, así que no cita nada que no esté en la copia.
- **Nunca escribe en la carpeta de datos** (salvo su log,
  `logs/backup-YYYY-MM-DD.log`) ni en la BD, y no toca `~/.config` (los
  tokens y claves no se respaldan: se vuelven a crear con los subcomandos de
  cada fuente). Tampoco `consolidate/` (se regenera), los `.bak` ni los
  locks.
- **Sin instantáneas a medias:** se escribe en un temporal y se renombra al
  final; un Ctrl+C (código 130), un disco lleno o un fallo de validación
  (código 1) no dejan ninguna a medias, ni quitan ficheros del espejo. Tras un
  corte, el `SHA256SUMS` de `files/` puede no coincidir con lo ya sustituido
  hasta la siguiente copia. Antes de empezar comprueba el espacio.
- Ficheros y carpetas que crea, con permisos `0600`/`0700`.
- `--dry-run`: dice qué copiaría, cuánto espacio hace falta y si algún
  original está dañado o falta, sin escribir nada (ni log, ni el destino).
- Otro backup al mismo destino a la vez: código 4.
- Comprobar una copia sin trail-harvest: `sha256sum -c SHA256SUMS` dentro de
  la instantánea y dentro de `files/`.

**Restaurar** (siempre primero en una carpeta nueva, nunca encima de los datos):

```bash
R=~/datos/trail-harvest-restaurado
B=/media/usb/trail-harvest-backup
cp -a "$B/files/." "$R/" && rm "$R/SHA256SUMS"
cp "$B/snapshots/<la más reciente>/trail-harvest.db" "$R/"
.venv/bin/python -m trail_harvest consolidate --data-dir "$R"   # regenera lo derivado
.venv/bin/python -m trail_harvest verify --data-dir "$R"        # comprueba lo restaurado
```

**Qué se puede recuperar sin backup**, si se pierde la BD pero no los ficheros:

| Dato | Sin la BD |
|---|---|
| Partidas de ajedrez | Se pueden reconstruir desde los ficheros mensuales en bruto. |
| Actividades de Garmin y exclusivas de Strava | Desde `summary.json`, `activity.json` y sus ficheros. |
| Duplicados de Strava enlazados con Garmin (no tienen ficheros) | Hay que volver a listar Strava y recalcular los enlaces (pueden salir distintos). |
| Historial de ejecuciones, primera vez vista, intentos y errores, cursores | Se pierden. |

---

## Réplica en S3 (`s3`)

```bash
.venv/bin/pip install -c constraints.txt -e '.[s3]'   # boto3, solo la primera vez
.venv/bin/python -m trail_harvest s3 --dry-run        # qué subiría
.venv/bin/python -m trail_harvest s3
.venv/bin/python -m trail_harvest s3 --verify         # comprueba la copia (la descarga entera)
```

> Si el venv no tiene pip: `pip --python .venv/bin/python install -c constraints.txt -e '.[s3]'`

Sube a un bucket los originales, los logs, lo consolidado y una instantánea
validada de la BD (F-051). Es incremental: solo sube lo nuevo o cambiado.

```
s3://<bucket>/<prefix>/
├── files/              # garmin/, strava/, chess/, logs/ y consolidate/
├── trail-harvest.db
└── index.json          # tamaño, sha256 y ETag de lo subido, y recuentos de la BD
```

Sección `[s3]` del [fichero de configuración](#fichero-de-configuración-opcional):

| Clave | Qué es |
|---|---|
| `bucket` | Obligatoria. Solo el nombre; el bucket ya tiene que existir. |
| `prefix` | Carpeta dentro del bucket (por defecto, la raíz). |
| `profile` | Perfil de `~/.aws`. Sin él, la cadena normal de AWS (entorno, `default`…). |
| `region` | Solo si el perfil no la tiene. |

**Credenciales:** son las de AWS; trail-harvest no guarda ninguna. Con *access
key*, `aws configure --profile trail-harvest`. Con un *role*, un perfil en
`~/.aws/config` (las credenciales temporales se renuevan solas):

```ini
[profile trail-harvest]
role_arn = arn:aws:iam::123456789012:role/trail-harvest
source_profile = default
region = eu-west-1
```

Permisos necesarios: `s3:ListBucket` sobre el bucket, y `s3:GetObject` y
`s3:PutObject` sobre `<prefix>/*`. `s3:GetBucketVersioning`, sobre el bucket,
es opcional: solo sirve para avisar si falta el versionado.

- **Nunca borra nada del bucket**, y no sube un original dañado (sha256
  distinto del registrado, o un fichero de ajedrez al que le faltan partidas
  que están en la BD) sobre la copia buena: avisa y sale con código 1.
- **Avisa si falta en tu equipo un fichero** que la BD da por guardado, **o si
  no se puede leer**, y dice
  si el bucket lo tiene: sale con código 1 en cada ejecución hasta que lo
  recuperes. Lo demás se sube igual.
- **No sustituye la BD por una con menos datos** (vacía, equivocada o de una
  copia antigua). Si alguna fuente tiene menos actividades, enlaces, partidas o
  datos de salud que en el bucket, solo sube los ficheros nuevos, sin sustituir
  ninguno, dice qué falta y sale con código 1. Si la reducción es legítima,
  `--allow-shrink` la permite.
- **Avisa si alguien cambia un fichero en el bucket** (F-056): en cada ejecución
  compara el tamaño y el ETag del listado, sin peticiones de más, con lo que
  anotó al subirlo. Lo dice **una vez por cambio**, con código 1, y vuelve a
  subir el bueno; con versionado, el cambiado se conserva. Lo que cambia en tu
  equipo se sube sin avisar, y los logs no avisan nunca.
- **Activa el versionado del bucket**: lo que cambia (la BD, el mes en curso de
  ajedrez) se sustituye. Sin versionado, avisa en cada ejecución
  (si tiene permiso para saberlo).
- Que el bucket sea **privado**: incluye tus recorridos y datos de salud.
- Si se corta, la siguiente vez sigue con lo que falte.
- **Automática:** `trail-harvest.service` la lanza al terminar; ver
  [systemd](#ejecución-automática-systemd). Su log: `<data-dir>/logs/s3-YYYY-MM-DD.log`.
- Al fallar, **avisa por los canales de `[notify]`** con el motivo (F-053), sea cual
  sea `when`; si va bien, no envía nada. Con `--dry-run` o Ctrl+C, tampoco.

**Comprobar la copia (`s3 --verify`):** la descarga entera (a memoria, no se
guarda) y comprueba que no falta nada, que cada sha256 es el de lo que se subió,
y que la BD es válida y tiene todo lo que cita. No sube nada, no envía avisos y
no necesita la carpeta de datos. Código 0 si todo está bien. AWS cobra las
peticiones y, pasados los 100 GB gratuitos al mes, la descarga: con ~8.500
ficheros y ~420 MB, unos 0,04 $ como mucho. trail-harvest no lo lanza solo: el
aviso de `sync` lo recuerda si hace más de `s3_verify_days` (180) que no se pasa.

**Restaurar**, en una carpeta nueva:

```bash
R=~/restaurado
umask 077      # S3 no guarda los permisos: así solo los lees tú
aws s3 cp --recursive s3://mi-bucket/trail-harvest/files/ "$R/"
aws s3 cp s3://mi-bucket/trail-harvest/trail-harvest.db "$R/"
.venv/bin/python -m trail_harvest verify --data-dir "$R"
```

Si tus credenciales están en un perfil, añade `--profile <perfil>` a los dos `aws`.

---

## Verificación (`verify`)

```bash
.venv/bin/python -m trail_harvest verify --data-dir ~/datos/trail-harvest
```

Comprueba que la BD y lo descargado están completos y coinciden (F-040).
**Solo lee:** no escribe nada en la carpeta de datos (ni log, ni lock, ni
`-wal`/`-shm`), no repara nada, no usa la red y no toca `~/.config`. Una
comprobación de todo (sin `--quick` ni `--source`) anota su fecha en
`~/.local/state/trail-harvest/verify.json`, para el recordatorio de los avisos
(`verify_days`). Con tus
datos tarda unos segundos (hay que leer ~330 MB para el sha256).

| Qué | Comprobación |
|---|---|
| BD | Versión del esquema, `quick_check` (`integrity_check` con `--full`) y `foreign_key_check`. |
| Permisos | Que solo tu usuario puede entrar en la carpeta de datos. |
| Ficheros (`files`) | Que existen y que coinciden el tamaño y el sha256 registrados (sin sha256 con `--quick`). |
| Actividades | Carpeta de las descargadas; original de Garmin; detalle (`activity.json`) de las exclusivas de Strava; errores que `sync` ya no reintenta (5 intentos); pendientes. |
| Enlaces Strava → Garmin | Que la de Garmin tiene el original, que cada actividad de Strava tiene un solo enlace y que las reglas actuales lo seguirían creando (los `manual` no se recalculan). |
| Huérfanos | Ficheros de `garmin/` y `strava/` que no están en la BD, temporales de un corte, carpetas vacías. |
| Ajedrez | Que cada partida está en su fichero mensual en bruto, y cada partida de esos ficheros, en la BD; partidas sin PGN. |
| Consolidación | Que `chess.pgn` corresponde a la BD (si no, ejecuta `consolidate`). |

Cada hallazgo tiene un nivel:

- **error**: falta algo o no coincide (un fichero dañado o borrado, una
  partida que no está en su fichero, la BD dañada…). Código 1.
- **aviso** (`warning`): algo que conviene revisar (un fichero que no figura
  en la BD, un enlace que hoy no se crearía, una sync en curso…). Código 0,
  o 1 con `--strict`.
- **información** y **esperado**: situaciones normales que se cuentan, como
  un formato que el proveedor no ofrece o una actividad de Strava que no se
  descarga porque es la misma que una de Garmin.

Sin errores ni avisos, termina con `Todo correcto.` y código 0. Sin BD (o
con opciones no válidas), código 2.

| Opción | Efecto |
|---|---|
| `--source FUENTE…` | Solo esas fuentes (`garmin`, `strava`, `lichess`, `chesscom`, `fics`). |
| `--quick` | No calcula el sha256 (solo existencia y tamaño): para comprobar rápido. |
| `--full` | `integrity_check` completo de la BD en vez de `quick_check`. |
| `--strict` | Código 1 también si hay avisos. |
| `--json` | El informe completo en JSON por la salida estándar. |
| `--report FICHERO` | Guarda además el informe JSON en `FICHERO` (no puede estar en la carpeta de datos). |
| `-v` | Muestra todos los hallazgos, no solo tres ejemplos de cada tipo. |

El JSON lleva `format` (1), `checked_at`, `data_dir`, `options`, `checked`
(cuánto se ha revisado), `totals` (por nivel) y `findings`, cada uno con
`level`, `check` (p. ej. `file.sha256`), `source`, `id`, `path` y `message`.

- **Si hay una sync en marcha** lo avisa (lo que esté escribiendo puede salir
  como fallo): mejor repetirlo cuando termine. Los locks se detectan sin
  tocarlos (`/proc/locks`).
- **No repara:** dice qué hay. Un original dañado se recupera del
  [backup](#copia-de-seguridad-backup); un fichero que falta, a menudo, con
  otra sync (o `extract-originals` / `relink`).

---

## Estado (`status`)

```bash
.venv/bin/python -m trail_harvest status --data-dir ~/datos/trail-harvest
```

Un resumen rápido de cómo está todo (F-043), en menos de un segundo. **Solo
lee**, como `verify`: no escribe nada en la carpeta de datos, no usa la red y
no calcula sha256 (la integridad es cosa de `verify`).

- **BD:** versión del esquema (al día, se migrará o más nueva) y tamaño; si
  hay una sync en marcha.
- **Por fuente:** actividades (total, descargadas, enlazadas a Garmin,
  pendientes, con error) o partidas (total, provisionales de GameBot, sin
  PGN, la más reciente).
- **Últimas ejecuciones** (de `sync_runs`): fecha, duración, resultado y
  novedades; la última correcta si no es la misma; las que quedaron sin
  terminar. Si el ritmo no está en ×1 o el histórico de Garmin está
  completo, también lo dice. Con `-v`, las 10 últimas.
- **Consolidación:** si `chess.pgn` está al día.
- **Backup:** fecha, ficheros y errores de la última instantánea de
  `backup_dir` (leída de su `manifest.json`); «destino no accesible» si el
  disco no está montado, «sin configurar» si no hay `backup_dir`.
- **Espacio** de cada carpeta, de la BD y de las copias `.bak`.
- **Requiere atención:** última ejecución fallida o sin terminar, ninguna
  sync correcta en más de 7 días, errores que ya no se reintentan, partidas
  sin PGN, `chess.pgn` desactualizado, backup sin configurar, de hace más de
  30 días o con errores.

`--json` da lo mismo en JSON (`format` 1, claves estables) para scripts o la
app lectora; `--source FUENTE…` limita las fuentes. **El código de salida es
0 siempre que pueda informar**, aunque haya cosas que requieran atención
(`status` informa; para comprobar, `verify --strict`); 2 si no hay BD.

---

## Ejecución automática (systemd)

El PC no está encendido a horas fijas, así que en vez de cron se usa un
**timer de systemd de usuario**: una sincronización 5 minutos después de
arrancar y otra cada día a las 13:00, por si se queda encendido. En
[deploy/systemd/](deploy/systemd/) hay unidades **de ejemplo**, para copiarlas y
adaptarlas a tu equipo:

| Unidad | Qué hace |
|---|---|
| `trail-harvest.timer` | `OnStartupSec=5min` y `OnCalendar=*-*-* 13:00`: lanza el servicio tras cada arranque y cada día a las 13:00. Si a esa hora está suspendido, al despertar; si está apagado, tras el siguiente arranque. |
| `trail-harvest.service` | `oneshot`: un único [`sync --all`](#todos-a-la-vez-sync---all) (Garmin, Strava, Lichess, Chess.com y FICS) con `--max-cooldowns 0` y, después, [`consolidate`](#consolidación-consolidate). |
| `trail-harvest-s3.service` | `oneshot`: la [réplica en S3](#réplica-en-s3-s3). La lanza la anterior al terminar, bien o mal. Sin sección `[s3]` no hace nada. |

- **Garmin va primero** para que Strava encuentre en la BD lo que acaba de
  bajar y lo enlace en vez de descargarlo. Lichess, Chess.com y FICS no
  dependen de ninguno y van al final. FICS, el último: si su web limita
  (429), espera hasta 4 × 5 minutos antes de rendirse.
- Si una fuente falla (sin red, bloqueo, sesión caducada), las siguientes
  se ejecutan igual, pero **el servicio queda `failed`** con el código de la
  primera que falló: se ve en `systemctl --user --failed` y en el `status`
  sin mirar el journal. El resumen del journal dice qué fuente y por qué.
  Un corte de red puntual también lo deja `failed` hasta la siguiente
  ejecución.
- Sin terminal (`StandardInput=null`): si falta la sesión de Garmin, la
  autorización de Strava o el token de Lichess, sale con código 3 en vez de
  quedarse esperando. Se arregla a mano con `$TH api-key` / `$TS auth` /
  `$TL token`. Lichess usa el token guardado para saber la cuenta; sin
  token, su paso termina con código 2 (falta `--user`) y los demás siguen.
  Chess.com y FICS usan el usuario guardado con `$TC user` / `$TF user`;
  sin él, igual: código 2.
- **`consolidate` va después** (`ExecStopPost`), y se ejecuta también si
  `sync --all` ha fallado: lo que ya está en la BD sigue valiendo. Sin
  cambios no reescribe nada.
- Corre con `Nice=10` e E/S en clase `idle` para que no se note.
- Las rutas usan `%h` (tu `$HOME`): repositorio en
  `~/repositorios/trail-harvest` y datos en `~/datos/trail-harvest`. Si los
  tienes en otro sitio, edita `WorkingDirectory`, `DATA_DIR`, el
  `ExecStart` y el `ExecStopPost` en tu copia de los `.service`.
- Las fuentes, su orden y sus opciones salen del
  [fichero de configuración](#fichero-de-configuración-opcional). El
  `--data-dir` del servicio manda sobre su `data_dir`; si lo has definido
  allí, puedes quitar de tu copia `DATA_DIR` y `--data-dir`, y la carpeta
  queda en un solo sitio. Desde entonces, sin ese fichero el servicio falla.

> **`--user` no es un usuario de la sincronización.** Significa «las unidades
> de mi usuario» (quien ejecuta el comando): la sincronización corre con tu
> propio usuario y usa tus tokens y tu carpeta de datos. systemd tiene dos
> ámbitos: el del sistema (`/etc/systemd/system/`, sin `--user`) y el de cada
> usuario (`~/.config/systemd/user/`, con `--user`). Sin `--user`,
> `systemctl` y `journalctl` buscan en el del sistema y no encuentran nada.

**Instalación** (una vez). Copia los ejemplos, adapta las copias si hace
falta y activa el timer:

```bash
cd ~/repositorios/trail-harvest
mkdir -p ~/.config/systemd/user
cp -i deploy/systemd/trail-harvest* ~/.config/systemd/user/
# Edita ahora las copias si tus rutas o tu horario son otros
systemctl --user daemon-reload
systemctl --user enable trail-harvest.timer
# Que el gestor de usuario arranque con el PC (sin esto, los 5 minutos
# cuentan desde que inicias sesión, no desde el encendido)
loginctl enable-linger "$USER"
```

El timer empieza a contar en el siguiente arranque. Para activarlo ya, añade
`--now` a `enable`: si han pasado más de 5 minutos desde el arranque, lanza una
sincronización al momento.

Lo que se ejecuta son **tus copias**: ni un `git pull` ni un cambio de rama
las modifican. Tras editarlas, `systemctl --user daemon-reload`. Para ver si
los ejemplos han cambiado desde que los copiaste:

```bash
diff deploy/systemd/trail-harvest.service ~/.config/systemd/user/trail-harvest.service
```

**Si lo instalaste con enlaces al repositorio** (como se indicaba hasta
diciembre de 2026), quítalos primero y sigue los pasos de arriba:

```bash
systemctl --user disable trail-harvest.timer trail-harvest.service trail-harvest-s3.service
```

**Comprobar que está instalado:**

```bash
systemctl --user list-unit-files 'trail-harvest*'  # timer «enabled», servicios «static»
systemctl --user list-timers --all                 # todos tus timers: próxima y última ejecución
systemctl --user status trail-harvest.service      # última ejecución y su código
ls -l ~/.config/systemd/user/                      # tus copias
loginctl show-user "$USER" -p Linger               # Linger=yes
```

El servicio es `oneshot`: solo aparece `active` mientras sincroniza; el resto
del tiempo está `inactive (dead)`, y es normal. Lo que lo mantiene programado
es el timer. Tras ejecutarse, `list-timers` muestra en `NEXT` la siguiente de
las 13:00.

**Ver todos los servicios de tu usuario** (los de trail-harvest y los que
arranca el escritorio):

```bash
systemctl --user list-units --type=service   # cargados (activos, fallidos…)
systemctl --user list-unit-files             # instalados y si están habilitados
systemctl --user --failed                    # solo los que han fallado
```

**Uso:**

```bash
systemctl --user start trail-harvest.service  # ejecutar ahora (espera a que acabe)
journalctl --user -u trail-harvest -b         # salida de este arranque
journalctl --user -u trail-harvest -b -1      # la del arranque anterior
journalctl --user -u trail-harvest -f         # seguirla en directo
```

Si alguna fuente falla, `systemctl --user start` termina con «Job for
trail-harvest.service failed»: el detalle está en el resumen del journal.

En `journalctl`, `-u` filtra por unidad y `-b` por arranque (sin `-b`, todos).
Desde otro usuario o como root, el equivalente es
`sudo journalctl _SYSTEMD_USER_UNIT=trail-harvest.service -b`.

**Desinstalar:**

```bash
systemctl --user disable --now trail-harvest.timer  # lo para y lo desactiva
rm ~/.config/systemd/user/trail-harvest{.timer,.service,-s3.service}  # borra tus copias
systemctl --user daemon-reload
loginctl disable-linger "$USER"   # solo si nada más lo necesita
```

Los ejemplos de `deploy/systemd/` y los datos no se tocan.

---

## Contrato de datos (para la app lectora)

- **Permisos:** la carpeta de datos se crea con `0700`, así que solo la puede
  leer tu usuario. Si ya existía no se cambia: `verify` avisa si otros pueden
  entrar, y se cierra con `chmod 700 <carpeta>`. Si la app lectora se ejecuta
  con otro usuario, dale acceso tú (por ejemplo, con un grupo y `0750`);
  `verify` seguirá avisando, sin que cuente como error.

### Layout de ficheros

```
<data-dir>/
├── trail-harvest.db
├── logs/garmin-YYYY-MM-DD.log
├── logs/strava-YYYY-MM-DD.log
├── logs/lichess-YYYY-MM-DD.log
├── logs/chesscom-YYYY-MM-DD.log
├── logs/fics-YYYY-MM-DD.log
├── logs/all-YYYY-MM-DD.log         # sync --all: cabeceras y resumen
├── logs/consolidate-YYYY-MM-DD.log # consolidate
├── garmin/activities/YYYY/MM/<activity_id>/
│   ├── original.zip     # fichero original tal cual lo entrega Garmin
│   ├── original.fit     # FIT extraído (si el zip contiene un único .fit)
│   ├── original.gpx     # GPX extraído (si el zip contiene un único .gpx: actividades importadas)
│   ├── original.tcx     # TCX extraído (si el zip contiene un único .tcx: actividades importadas)
│   ├── activity.gpx     # si se pidió gpx y existe
│   ├── activity.tcx     # si se pidió tcx y existe
│   ├── activity.json    # si se pidió json: detalle completo de la actividad
│   └── summary.json     # siempre: resumen de la actividad tal cual viene del listado
├── garmin/health/YYYY/MM/YYYY-MM-DD.json        # (v4) datos de salud del día: {"metrics": {"sleep": {"fetched_at", "response"}, …}}
├── strava/activities/YYYY/MM/<activity_id>/     # solo las exclusivas de Strava
│   ├── activity.json    # detail: detalle completo (GET /activities/{id})
│   ├── streams.json     # streams: series por punto, indexadas por tipo
│   ├── laps.json        # laps: vueltas
│   ├── activity.gpx     # gpx: generado desde los streams (si hay GPS)
│   └── summary.json     # siempre: resumen del listado
├── chess/<plataforma>/<cuenta>/YYYY/MM.<ext>    # (v3) partidas en bruto, un fichero por mes
└── consolidate/                                 # lo genera consolidate, no sync (F-036)
    └── chess.pgn        # todas las partidas en un único PGN (F-035)
```

- `YYYY/MM` sale de la fecha **local** de la actividad (`startTimeLocal` en
  Garmin, `start_date_local` en Strava).
- Las actividades de Strava que son duplicados de Garmin no tienen carpeta:
  están en `activities` con `status='done'`, `local_path` `NULL` y una fila
  en `activity_links`. Excepción: las que se descargaron como exclusivas y
  se enlazaron después (`relink`, F-025) **conservan** su carpeta y sus
  ficheros. Para saber si una actividad es un duplicado, mira
  `activity_links`, no `local_path`.
- `streams.json` es lo que devuelve Strava con `key_by_type=true`: un objeto
  `{"time": {"data": [...]}, "latlng": {"data": [[lat, lon], ...]}, ...}`.
  `activity.gpx` lo genera trail-harvest (`creator="trail-harvest …"`).
- Si el zip trae un único `.fit`, `.gpx` o `.tcx`, se guarda además
  extraído (`original.fit`, `original.gpx` u `original.tcx`); como mucho
  hay uno de los tres. Si trae varios ficheros, solo se guarda
  `original.zip`. Si Garmin devuelve el original sin comprimir (un FIT, GPX
  o TCX suelto), solo `original.fit`, `original.gpx` u `original.tcx`, sin zip.
- `original.gpx` (el fichero que se subió a Garmin, p. ej. desde Runtastic,
  con su `creator` original) **no** es lo mismo que `activity.gpx` (una
  exportación que genera Garmin si se pide `--formats gpx`). Pueden existir
  los dos.
- Todos los ficheros se escriben de forma atómica (temporal + `rename`). Una
  actividad solo figura como `done` cuando todos sus ficheros están en disco.
- La lista exacta de ficheros de cada actividad está en la tabla `files`: es
  mejor consultarla que suponer qué existe.
- **Ajedrez** *(v3)*: `<plataforma>` es `lichess`,
  `chesscom` o `fics`; `<cuenta>`, el usuario propio en minúsculas; `YYYY/MM`,
  un mes **UTC**: el del **inicio** de la partida en Lichess y FICS, y el de su
  **fin** en Chess.com (el del archivo en que la publica; una partida por
  correspondencia puede haber empezado meses antes). Para la fecha de la
  partida, usa `chess_games.played_at_utc`, no la ruta. El contenido es el que da la plataforma, sin
  tocar: `ndjson` (Lichess, una partida por línea), `json` (Chess.com, el
  archivo del mes) o `pgn` (FICS: las partidas del mes tal como las da
  ficsgames.org, con `{[%emt …]}`, ordenadas por inicio, una línea en blanco
  entre partidas y fin de línea `\n`). En `ndjson` las partidas nuevas se
  añaden al final y las existentes no cambian; un `json` de Chess.com se
  sustituye entero por la respuesta más reciente del mes (que incluye las
  anteriores); en `pgn`, una partida ya guardada no cambia (si la web da
  otra versión, se avisa y se conserva la guardada, igual que en la BD), salvo
  que viniera de GameBot: entonces la sustituye la de la web.
  Cada partida indica su fichero en `chess_games.raw_path`.
- `consolidate/` es **derivado**: lo genera `consolidate` a partir de la BD
  y de lo descargado, y se puede borrar y regenerar. Su contenido se
  describe en [Consolidación](#consolidación-consolidate). Ruta configurable
  con `consolidate_dir`. Las partidas de `chess.pgn` se enlazan con la BD
  por `Platform` + `PlatformGameId` (= `chess_games.source` + `game_id`).

### Esquema SQLite

Versionado con `PRAGMA user_version` (versión actual: **4**). La app debe
comprobarlo antes de leer y avisar si es mayor del que conoce. La BD está en
modo WAL, así que se puede leer mientras el recolector escribe.

Versiones (cada una solo **añade**; lo anterior no cambia):

| Versión | Cambios |
|---|---|
| 1 | `activities`, `files`, `sync_runs`, `sync_state`. |
| 2 | `activities.origin` y `activity_links` (Strava). |
| 3 | `chess_games` (ajedrez). Una app que entiende la v2 puede leer las actividades de una BD v3 sin cambios. |
| 4 | `health_files` y `health_metrics` (datos diarios de salud). |

La BD se migra sola la primera vez que se ejecuta un `sync` (de cualquier
recolector) con el código nuevo.

Convenciones:
- Instantes UTC en ISO 8601 con `Z`: `2026-05-01T07:00:00Z`.
- Hora local de la actividad en ISO 8601 sin zona: `2026-05-01T09:00:00`.
- Rutas relativas a `--data-dir`, con `/`.
- `activity_id` es `TEXT`, para que valga para cualquier plataforma.

#### `activities`: una fila por actividad conocida

| Columna | Tipo | Descripción |
|---|---|---|
| `source` | TEXT | `'garmin'` o `'strava'`. |
| `activity_id` | TEXT | Id en la plataforma. PK: `(source, activity_id)`. |
| `start_time_utc` | TEXT | Inicio en UTC. |
| `start_time_local` | TEXT | Inicio en hora local de la actividad. |
| `activity_type` | TEXT | Tipo tal cual lo da la plataforma: Garmin `running`, `trail_running`…; Strava `Run`, `TrailRun`, `Ride`… |
| `name` | TEXT | Nombre de la actividad. |
| `distance_m` | REAL | Distancia en metros. |
| `duration_s` | REAL | Duración en segundos (Strava: `elapsed_time`). |
| `summary_json` | TEXT | Resumen completo del listado (JSON). |
| `local_path` | TEXT | Carpeta de la actividad (relativa). `NULL` hasta que se descarga, y en los duplicados enlazados al listar o antes de descargar. Un duplicado enlazado después de descargarse (`relink`) conserva la suya. |
| `status` | TEXT | `pending` · `done` · `error`. |
| `error_msg` | TEXT | Último error, si `status='error'`. |
| `attempts` | INTEGER | Intentos de descarga terminados (con éxito o error). |
| `first_seen_at` | TEXT | Cuándo apareció por primera vez en un listado (UTC). |
| `last_attempt_at` | TEXT | Último intento de descarga (UTC). |
| `downloaded_at` | TEXT | Cuándo quedó `done` (UTC). |
| `origin` | TEXT | *(v2)* Quién grabó la actividad, si se sabe: `garmin`, `polar`, `runtastic`, `strava`, `manual`. Hoy solo lo rellena Strava; `NULL` si no se sabe. |

#### `files`: ficheros de cada actividad

| Columna | Tipo | Descripción |
|---|---|---|
| `source`, `activity_id` | TEXT | FK a `activities`. |
| `format` | TEXT | Garmin: `original_zip`, `original_fit`, `original_gpx`, `original_tcx`, `gpx`, `tcx`, `json`, `summary`. Strava: `detail`, `streams`, `laps`, `gpx`, `summary`. `original_gpx`/`original_tcx` (F-020) son el original extraído del zip; `gpx`/`tcx`, las exportaciones de Garmin. Una app que no los conozca puede ignorarlos: los demás formatos no cambian. |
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
`daily_limit` (Strava), `server_error`, `auth_required`, `source_error`,
`crash: …`), `exit_code`,
`args_json` (opciones usadas).

> `--dry-run` no escribe en la BD, así que no aparece aquí (el valor
> `dry-run` de `mode` queda reservado).

#### `sync_state`: estado interno clave/valor por `source`

Garmin usa `backfill_next_start` (posición por la que va el listado `--full`);
Strava, `backfill_before` (cursor: epoch de inicio). Las dos usan
`backfill_complete` (`'1'` cuando se ha listado todo el histórico) y
`pace_factor`/`pace_success_streak` (ritmo adaptativo). La app no necesita
leerla.

#### `activity_links`: la misma actividad en dos fuentes *(v2)*

| Columna | Tipo | Descripción |
|---|---|---|
| `source`, `activity_id` | TEXT | La actividad duplicada (hoy: `strava`). FK a `activities`. |
| `linked_source`, `linked_activity_id` | TEXT | La que se considera original (hoy: `garmin`). FK a `activities`. |
| `method` | TEXT | `external_id` (Strava guarda el id de Garmin), `start_time` (hora ±60 s y duración ±5 %) o `manual` (reservado). |
| `created_at` | TEXT | Cuándo se enlazó (UTC). |

PK: `(source, activity_id, linked_source, linked_activity_id)`. Para una
"línea de vida" sin duplicados, basta con quitar las actividades que
aparecen como `(source, activity_id)` en esta tabla. Los enlaces se crean al
listar, antes de descargar o con `relink` (F-025), siempre con los mismos
métodos; un duplicado puede tener ficheros propios si se descargó antes de
enlazarse.

#### `chess_games`: una fila por partida de ajedrez *(v3)*

La tabla existe desde la v3. La rellenan Lichess, Chess.com y FICS. Las partidas no pasan por `activities` ni
`files`: el listado ya trae la partida entera, así que no hay cola de descarga.

| Columna | Tipo | Descripción |
|---|---|---|
| `source` | TEXT | `'lichess'`, `'chesscom'` o `'fics'`. |
| `game_id` | TEXT | Id en la plataforma. PK: `(source, game_id)`. En FICS, `FICSGamesDBGameNo` (el mismo que usa GameBot). |
| `account` | TEXT | Cuenta propia con la que se descargó (como la escribe la plataforma). |
| `played_at_utc` | TEXT | Inicio de la partida en UTC. En Chess.com, de `start_time` o del PGN; si no está, el fin. En FICS, de `Date`/`Time` del PGN (hora del servidor). |
| `white`, `black` | TEXT | Usuarios con blancas y negras. |
| `my_color` | TEXT | `white` · `black` (`NULL` si no se sabe). |
| `result` | TEXT | En notación PGN: `1-0`, `0-1`, `1/2-1/2` o `*` (sin terminar). |
| `my_result` | TEXT | `win` · `draw` · `loss` desde el punto de vista de `account`; `NULL` si no terminó. |
| `speed` | TEXT | Ritmo según la plataforma: `bullet`, `blitz`, `rapid`, `classical`, `correspondence`… (FICS: `lightning`, `blitz`, `standard`, `untimed`). |
| `time_control` | TEXT | Control de tiempo tal cual: `300+3` (s + incremento), `1/86400` (por jugada)… |
| `rated` | INTEGER | `1` puntuable, `0` amistosa, `NULL` si no se sabe. |
| `variant` | TEXT | `standard`, `chess960`… |
| `eco`, `opening` | TEXT | Código ECO y nombre de la apertura, si la plataforma los da. |
| `my_rating`, `opp_rating` | INTEGER | Puntuación propia y del rival al empezar. |
| `url` | TEXT | Enlace a la partida (`NULL` en FICS). |
| `pgn` | TEXT | PGN completo, si la plataforma lo da. |
| `raw_json` | TEXT | La partida tal cual llegó (JSON). En FICS, `{"tags": {…cabecera del PGN…}, "move_times_s": [segundos de cada media jugada], "via": "web"}`; con `"via": "gamebot"` y `"move_times_s": null` si se trajo por GameBot mientras la web no respondía (se sustituye cuando la web la da). |
| `raw_path` | TEXT | Fichero en bruto que la contiene (relativo, ver *Layout*). |
| `fetched_at` | TEXT | Cuándo se registró (UTC). |

Una partida terminada no cambia: si vuelve a llegar, se ignora. Excepción:
en FICS, una partida traída por GameBot (`raw_json.via = 'gamebot'`, sin
tiempos) se sustituye por la de la web en cuanto esta la da.

#### `health_files` y `health_metrics`: datos diarios de salud *(v4)*

Solo el índice: los valores están en los ficheros.

| Tabla | Columnas |
|---|---|
| `health_files` | `source` (`garmin`), `day` (`YYYY-MM-DD`, local), `rel_path`, `size_bytes`, `sha256`, `updated_at`. PK: `(source, day)`. |
| `health_metrics` | `source`, `day`, `metric` (`steps`, `sleep`, `heart_rate`…), `status` (`data` · `no_data` · `unavailable`: la clave no da acceso), `checked_at` (última vez que se pidió, UTC). PK: `(source, day, metric)`. |

### Consultas de ejemplo

```sql
-- Actividades descargadas con su FIT
SELECT a.start_time_local, a.activity_type, a.name, f.rel_path
FROM activities a
JOIN files f ON f.source = a.source AND f.activity_id = a.activity_id
WHERE a.status = 'done' AND f.format = 'original_fit' AND f.status = 'done'
ORDER BY a.start_time_utc DESC;

-- Original de cada actividad de Garmin: el FIT o, si no hay, el GPX/TCX importado
SELECT a.start_time_local, a.name, f.format, f.rel_path
FROM activities a
JOIN files f ON f.source = a.source AND f.activity_id = a.activity_id
WHERE a.source = 'garmin' AND f.status = 'done'
  AND f.format IN ('original_fit', 'original_gpx', 'original_tcx')
ORDER BY a.start_time_utc;

-- ¿Cuánto falta, por fuente?
SELECT source, status, COUNT(*) FROM activities GROUP BY source, status;

-- Ajedrez (v3): balance por plataforma y ritmo
SELECT source, speed, my_result, COUNT(*) FROM chess_games
WHERE rated = 1 GROUP BY source, speed, my_result;

-- Línea de vida: todas las actividades, sin los duplicados enlazados
SELECT a.source, a.start_time_local, a.activity_type, a.name, a.origin
FROM activities a
WHERE NOT EXISTS (SELECT 1 FROM activity_links l
                  WHERE l.source = a.source AND l.activity_id = a.activity_id)
ORDER BY a.start_time_utc;
```

---

## Estructura del código

> El diseño, las decisiones tomadas, los tests y cómo añadir un recolector
> nuevo (p. ej. Strava) están en [docs/DESARROLLO.md](docs/DESARROLLO.md).

```
trail_harvest/
├── cli.py            # sync --all / sync FUENTE…: lanza los recolectores seguidos; consolidate
├── config.py         # config.toml: data_dir, sources, consolidate_dir, backup_dir, notify, s3 y opciones por fuente
├── notify.py         # notify: Telegram y correo, credenciales (0600), cuándo avisar tras sync
├── summary.py        # lo nuevo y los totales de cada fuente, para las notificaciones
├── s3.py             # s3: réplica incremental en un bucket (boto3 opcional)
├── backup.py         # backup: instantánea de la BD validada y espejo incremental de los originales
├── verify.py         # verify: integridad de la BD, ficheros, enlaces, huérfanos y ajedrez (solo lee)
├── status.py         # status: estado global por fuente, ejecuciones, consolidación, backup y espacio (solo lee)
├── consolidate/
│   ├── run.py        # consolidate: directorio, BD en solo lectura, escribir solo si cambia
│   └── chess.py      # chess.pgn: todas las partidas en un único PGN, etiquetas añadidas
├── collectors/garmin/
│   ├── cli.py        # argparse: api-key / login / sync / extract-originals
│   ├── personal_api.py # Personal API: clave, caché del token, cliente HTTP
│   ├── auth.py       # login: credenciales, MFA, sesión solo con tokens
│   ├── client.py     # protocolo GarminSource, adaptador garminconnect, errores
│   ├── listing.py    # paginación, parada incremental, filtro de fechas
│   ├── download.py   # descarga de una actividad, layout, escritura atómica
│   ├── extract.py    # extract-originals: extraer en local el original de zips ya descargados
│   ├── sync.py       # GarminCollector: listado y descarga (sobre common/runner.py)
│   └── models.py     # dataclasses y enums
├── collectors/garmin_health/
│   ├── cli.py        # argparse: sync
│   ├── metrics.py    # qué se pide, si trae datos y reparto por días
│   ├── store.py      # fichero de cada día (0600) y lectura del índice
│   └── sync.py       # HealthCollector: días pendientes, rangos, repetición de los recientes
├── collectors/lichess/
│   ├── cli.py        # argparse: token / sync
│   ├── client.py     # token (0600), cliente HTTP, exportación NDJSON, errores
│   ├── models.py     # opciones, resultado, partida de Lichess → chess_games
│   └── sync.py       # LichessCollector: tandas, cursor con partidas en curso, recuento
├── collectors/chesscom/
│   ├── cli.py        # argparse: user / sync
│   ├── client.py     # usuario (0600), cliente HTTP de la API pública, errores
│   ├── models.py     # opciones, resultado, partida de Chess.com → chess_games
│   └── sync.py       # ChesscomCollector: meses, cursor con margen, recuento
├── collectors/fics/
│   ├── cli.py        # argparse: user / sync
│   ├── client.py     # usuario (0600), web ficsgames.org (cookie, zip), telnet: finger y GameBot
│   ├── models.py     # opciones, resultado, partida PGN → chess_games (hora del servidor, %emt)
│   └── sync.py       # FicsCollector: años hacia atrás, parada por finger, recuento
├── collectors/strava/
│   ├── cli.py        # argparse: auth / sync / relink
│   ├── auth.py       # OAuth2: servidor local de callback, tokens, renovación
│   ├── client.py     # protocolo StravaSource, cliente HTTP, presupuesto, errores
│   ├── listing.py    # listado con cursor `before`, detección de duplicados
│   ├── download.py   # descarga, layout, GPX desde streams
│   ├── sync.py       # StravaCollector: duplicados, recomprobación, presupuesto
│   ├── relink.py     # relink: enlazar con Garmin exclusivas ya descargadas
│   └── models.py     # dataclasses, enums, origen probable
└── common/
    ├── runner.py     # base común de un sync: lock, sync_runs, ritmo, parada, resumen
    ├── chess.py      # ajedrez: color y resultado propios, layout en bruto, NDJSON, PGN
    ├── db.py         # esquema, migraciones, consultas (genérico por source)
    ├── pacing.py     # pausas con jitter, backoff y reintentos
    ├── fsutil.py     # escritura atómica, lock de ejecución
    └── logging_setup.py
deploy/systemd/       # timer + servicios: sincronización tras el arranque, consolidate y réplica en S3
```

Solo `client.py` y `auth.py` importan `garminconnect`. Si la librería cambia
(lo hace a menudo), son los únicos módulos que hay que tocar. La Personal API
va en `personal_api.py` con `requests`. Las dos fuentes cumplen el mismo
protocolo `GarminSource`, así que el listado, la cola, las pausas y el layout
son idénticos.

Strava solo usa `requests`. Comparte con Garmin `common/` (orquestación, BD, pausas y
reintentos, escritura atómica, logging) y la misma BD.

---

## Licencia

Copyright (C) 2026 alidhaey

Este programa es software libre: puedes redistribuirlo y/o modificarlo bajo
los términos de la **GNU General Public License** publicada por la Free
Software Foundation, ya sea la versión 3 de la licencia o (a tu elección)
cualquier versión posterior (`GPL-3.0-or-later`).

Se distribuye con la esperanza de que sea útil, pero **sin ninguna
garantía**; ni siquiera la garantía implícita de comerciabilidad o de
idoneidad para un fin determinado. El texto completo está en
[LICENSE](LICENSE).
