# Desarrollo de trail-harvest

Documento para quien vaya a mantener o ampliar el código: cómo está montado,
por qué se tomaron las decisiones y cómo hacer los cambios habituales.
El uso diario está en el [README](../README.md).

## 1. Objetivos y principios

- **Mis propios datos, sin saturar la API.** El recolector se comporta como
  una persona: pausas aleatorias antes de cada petición, lotes con pausas
  largas y backoff ante errores. Está pensado para ejecutarse muchas veces
  (cron) hasta completar el histórico.
- **Idempotente y reanudable.** Se puede cortar en cualquier momento (Ctrl+C,
  SIGTERM, apagado, rate limit) y la siguiente ejecución sigue sin duplicar nada.
- **Formato de salida estable.** Otra app lee la carpeta de datos y la BD. El
  esquema está versionado y documentado en el README (*Contrato de datos*).
- **Sin dependencias innecesarias.** Biblioteca estándar más `garminconnect`,
  `curl_cffi` y `requests`.

## 2. Arquitectura

```
                    cli.py  (argparse: api-key / login / sync)
                       │
                       ▼
                    sync.py  (orquesta una ejecución: fases, lotes, parada, resumen)
                   ╱       ╲
          listing.py       download.py        ← no saben qué cliente hay debajo
                   ╲       ╱
             GarminSource (Protocol, client.py)
              ╱                          ╲
 GarminConnectSource (client.py)    PersonalApiSource (personal_api.py)
   sobre garminconnect + auth.py      requests + clave de la Personal API

 common/  ── db.py (SQLite, migraciones)   pacing.py (pausas, backoff)
             fsutil.py (escritura atómica, lock)   logging_setup.py (redacción)
```

| Módulo | Responsabilidad |
|---|---|
| `collectors/garmin/cli.py` | Argumentos, validación, elección del método de autenticación, códigos de salida. |
| `collectors/garmin/sync.py` | Ciclo de vida de una ejecución: lock, migraciones, listado, descarga, clasificación de la parada, `sync_runs`, resumen. |
| `collectors/garmin/listing.py` | Paginación: parada incremental, modo `--full` con callback por página, filtro de fechas. |
| `collectors/garmin/download.py` | Una actividad: formatos, extracción del FIT, reutilización de ficheros ya escritos, `summary.json`. |
| `collectors/garmin/client.py` | Protocolo `GarminSource`, excepciones propias, traducción de errores de `garminconnect`, adaptador `GarminConnectSource`. |
| `collectors/garmin/auth.py` | Login SSO + MFA (subcomando `login`) y sesión solo con tokens. |
| `collectors/garmin/personal_api.py` | Clave de la Personal API, caché del token, cliente HTTP `PersonalApiSource`. |
| `collectors/garmin/models.py` | `RemoteActivity`, `Format`, `AuthMode`, `SyncOptions`, `SyncResult`. |
| `common/db.py` | Esquema, migraciones (`PRAGMA user_version`), consultas. Genérico por `source`. |
| `common/pacing.py` | `Pacer` (pausas), `RetryingCaller` (reintentos), `TransientError`, políticas. |
| `common/fsutil.py` | `atomic_write_bytes/json`, limpieza de temporales, `RunLock` (`flock`). |
| `common/logging_setup.py` | Consola + fichero diario, filtro que elimina tokens, claves y contraseñas. |

**Regla de dependencias:** solo `client.py` y `auth.py` importan
`garminconnect`, y solo `personal_api.py` habla HTTP con la Personal API.
`common/` no importa nada de `collectors/`.

## 3. Flujo de una ejecución `sync`

1. **CLI.** Valida opciones y resuelve `--auth auto` (si hay clave de API, la
   usa; si no, los tokens de login).
2. **Lock** sobre `<data-dir>/.lock`. Si otro proceso lo tiene, sale con código 4.
3. **BD.** Abre `trail-harvest.db` (WAL), aplica las migraciones pendientes y
   crea la fila de `sync_runs`.
4. **Autenticación.** Llama a `source_factory()`. Así la sesión se abre ya con
   el lock cogido, y dos procesos no refrescan tokens a la vez.
5. **Fase de listado.**
   - *Incremental:* pagina desde la más reciente y para en la primera
     actividad ya conocida. Inserta todas las nuevas como `pending` en **una
     sola transacción** al final.
   - *`--full`:* si hay un offset guardado, primero lista la cabecera
     (incremental) y después continúa desde el offset. Hace commit por
     página y guarda `backfill_next_start`. Al llegar al final marca
     `backfill_complete = '1'` y borra el offset.
6. **Fase de descarga.** Toma la cola (`pending` + `error` con `attempts <
   max_attempts`), de la más reciente a la más antigua, hasta `--limit`. Por
   cada actividad:
   - pausa entre actividades, o pausa larga si toca fin de lote;
   - `download_activity()` escribe cada formato de forma atómica y al final
     `summary.json`;
   - `mark_done()` registra la actividad y sus ficheros en una transacción;
   - si la actividad falla por sí misma → `mark_error()` y sigue con la siguiente.
7. **Parada.** `_classify()` traduce lo que la haya cortado
   (`KeyboardInterrupt`, sesión no válida, reintentos agotados…) en
   `stopped_reason` y código de salida.
8. **Cierre.** Cuenta lo que queda en cola, estima el tiempo, completa
   `sync_runs` y libera el lock.

### Estados de una actividad

```
            listado                descarga OK
  (nueva) ─────────▶ pending ──────────────────▶ done
                       │  ▲
       fallo propio    │  │ siguiente ejecución
       (attempts+1)    ▼  │ (si attempts < 5)
                      error ──── attempts ≥ 5 ──▶ (fuera de la cola)
```

Un corte que no es culpa de la actividad (Ctrl+C, 429 persistente, sesión
caducada, error de disco) **no cambia su estado ni cuenta como intento**.

## 4. Garantías y cómo se consiguen

| Garantía | Mecanismo |
|---|---|
| Nada se duplica | PK `(source, activity_id)` + `INSERT OR IGNORE`; la cola solo incluye `pending`/`error`. |
| No hay ficheros a medias | `atomic_write_bytes`: temporal con `O_EXCL`, `fsync`, `os.replace`, `fsync` del directorio. Los temporales huérfanos se borran al volver a la carpeta. |
| `done` = todo en disco | `mark_done` solo se llama cuando `download_activity` ha terminado; `summary.json` se escribe el último. |
| Reanudar no repite peticiones | Si un fichero ya existe, se reutiliza (se lee de disco para calcular su hash) en vez de volver a pedirlo. |
| El modo incremental no deja huecos | Commit único al final del listado: si se corta a medias no se inserta nada, y la parada en la "primera conocida" no puede saltarse un tramo. |
| `--full` reanudable | Offset por página. Las actividades nuevas solo desplazan los offsets hacia delante: al reanudar se releen algunas (sin efecto) y nunca se salta ninguna. |
| Una sola ejecución a la vez | `flock` no bloqueante; el kernel lo libera si el proceso muere. |
| SIGTERM = Ctrl+C | La CLI convierte SIGTERM en `KeyboardInterrupt`, con el mismo cierre ordenado. |
| `--dry-run` no escribe nada | Ni lock, ni log, ni BD. La BD se abre en `mode=ro&immutable=1` si no hay `-wal` (así no se crean ficheros `-shm`/`-wal`); si existe `-wal`, hay un escritor activo y se abre en `mode=ro` normal. |
| Ningún secreto en logs | `RedactingFilter` en todos los handlers: JWT, `ApiKey …`, `Bearer …` y pares `password=`, `token=`, `api_key=`… |

## 5. Ritmo y reintentos

Toda llamada a la API pasa por `RetryingCaller` (`common/pacing.py`):

1. `Pacer.before_request()`: 1–3 s de pausa × factor (salvo en la primera petición).
2. Ejecuta la llamada.
3. Si lanza un `TransientError`, reintenta según la política de su categoría:

| Categoría | Errores | Política |
|---|---|---|
| `rate_limited` | 429, 427 (bloqueo del SSO) | 4 reintentos, `60 s · 2ⁿ` con jitter 50–100 %, tope 900 s; después, enfriamientos |
| `server_error` | 5xx, errores de red | 4 reintentos, `10 s · 2ⁿ` con jitter, tope 300 s; después, parar |

- Se respeta `Retry-After`.
- Si se agotan los reintentos → `RetriesExhaustedError` → la ejecución
  termina con código 75 y el progreso guardado. En el caso del 429, antes se
  intentan los enfriamientos.
- Entre actividades, `--min/max-delay`. Tras cada `--batch-size`, pausa
  aleatoria entre `--batch-pause-min` y `--batch-pause-max`.
- `sleep` y `rng` son inyectables: los tests no esperan de verdad.

### Ritmo adaptativo

El ritmo base es rápido (≈ 9 s por actividad) y se adapta a lo que permita
Garmin:

- **`Pacer.factor`** multiplica todas las pausas: petición, actividad y lote.
  Empieza en ×1 y su tope es `max_factor` (16).
- **Frenar.** `RetryingCaller` llama a `Pacer.slow_down()` en el **primer**
  429 de cada llamada (los reintentos de esa misma llamada no vuelven a
  frenar) y en cada enfriamiento (`new_block=False`: frena, pero no cuenta
  como un bloqueo nuevo).
- **Enfriamiento.** Si se agotan los reintentos de un 429 (o `Retry-After`
  supera el tope del backoff pero no el del enfriamiento), espera 30–60 min,
  frena y vuelve a empezar los reintentos. Como máximo `max_cooldowns`
  enfriamientos *seguidos*: el contador se reinicia en cuanto una llamada
  funciona. El valor por defecto de `RetryingCaller` es 0; `SyncOptions` usa 3.
- **Acelerar.** `Pacer.record_success()` se llama tras cada actividad
  descargada. Cada `speedup_after` (50) seguidas sin bloqueos, el factor se
  reduce a la mitad. Un 429 reinicia la racha.
- **Persistencia.** `sync_state` guarda `pace_factor` (en cuanto cambia, vía
  `Pacer.on_change`) y `pace_success_streak` (al final de la ejecución). Así,
  con cron y `--limit 10`, la racha se acumula entre ejecuciones y el factor
  también se recupera. El dry-run lee el factor (para estimar), pero no lo
  escribe.
- **Por qué así.** Garmin no publica límites. Un ritmo fijo y conservador
  (la primera versión: ~70 actividades/h) desperdicia tiempo si no hay
  bloqueos, y uno fijo y rápido choca una y otra vez si los hay. El factor
  adaptativo explora rápido y retrocede de forma multiplicativa, como el
  control de congestión de TCP.

## 6. Autenticación

### Personal API (clave)

- `POST https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token`
  con `Authorization: ApiKey <clave>` → devuelve un JWT en texto plano
  (24 h, sin refresh).
- Los datos se piden con `Authorization: Bearer <jwt>`. Los endpoints son los
  de Garmin Connect: `/activitylist-service/activities/search/activities`,
  `/activity-service/activity/{id}`, `/download-service/files/activity/{id}`.
- Caché en `<tokens-dir>/personal_api_token.json` (0600) con una *huella*
  (sha256 de URL base + clave). Si cambia la clave, la caché se ignora. Se
  renueva si al token le queda menos de 1 h.
- Si una petición da 401, se pide un token nuevo **una vez** y se reintenta.
  Si vuelve a dar 401 → `AuthRequiredError`.
- GPX/TCX: no están documentados en la Personal API. Se intentan por
  `/download-service/export/{gpx,tcx}/activity/{id}`. Un 403 se trata como
  "formato no ofrecido": `unavailable`, y no se vuelve a intentar en esa ejecución.
- Referencias: [documentación](https://developer.garmin.com/gc-developer-program/personal/personal-api/)
  y [cliente oficial](https://github.com/garmin/connect-personal-api-python).

### Login (garminconnect 0.3.x)

- Desde la 0.3 ya no usa `garth`. Tokens en `<tokens-dir>/garmin_tokens.json`,
  escritos por la propia librería (0600, atómico, sin seguir symlinks). Los
  refrescos a mitad de ejecución también se persisten solos.
- **Riesgo conocido:** si `Garmin()` tiene email y contraseña y la API rechaza
  los tokens guardados, la librería hace un login SSO completo sin avisar.
  Desde cron eso puede repetir logins y provocar bloqueos (427/429). Por eso:
  - `open_session()` crea `Garmin()` **sin credenciales**: solo tokens;
  - el login con credenciales solo ocurre en el subcomando `login` o si hay
    una terminal y el usuario lo acepta.
- `retry_attempts=0`: la librería no reintenta; lo hace `RetryingCaller`.

## 7. Registro de decisiones

| Decisión | Motivo |
|---|---|
| Sync en dos fases (listado → cola) | Un backfill largo con `--limit` pequeño no vuelve a paginar todo el histórico en cada ejecución; solo vacía la cola. |
| No usar `get_activities_by_date()` | Pagina internamente de 20 en 20 **sin pausas**. Se llama al mismo endpoint (`startDate`/`endDate`) con nuestra paginación. |
| Backoff propio, no el de la librería | La librería no reintenta 429 y no expone `Retry-After`. Así se controla y se testea. |
| Cliente propio para la Personal API | El paquete oficial no está en PyPI con ese nombre y su `HttpError` no conserva cabeceras (no hay `Retry-After`). Son ~100 líneas sobre `requests`. |
| Tabla `files` en vez de una columna `formats` | La app puede consultar exactamente qué ficheros existen (ruta, tamaño, hash, `unavailable`). |
| Guardar `original.zip` **y** `original.fit` | Decisión del usuario: el zip es la copia fiel; el FIT es lo que la app lee directamente. |
| Carpeta `YYYY/MM` por fecha **local** | Decisión del usuario: coincide con cómo se recuerdan las actividades. |
| `activity_id` como `TEXT` | Válido para cualquier plataforma (Strava…). |
| Rutas relativas a `--data-dir` | Se puede mover la carpeta sin romper la BD. |
| `--dry-run` no registra en `sync_runs` | El encargo pedía las dos cosas (registrarlo y no escribir nada); prevalece "no escribir nada". `mode='dry-run'` queda reservado. |
| Subcomandos `login` y `api-key` separados | Ver el riesgo de relogin. Además, `api-key` valida la clave antes de guardarla. |
| Paquetes bajo `trail_harvest/` | Evita que `common` choque con otros paquetes si se instala con pip. |
| Cola de la más reciente a la más antigua | Lo reciente es lo que antes interesa ver. |
| Ritmo base rápido + factor adaptativo | El ritmo fijo y conservador de la primera versión (~70 actividades/h) era demasiado lento. Ver *Ritmo adaptativo*. |

## 8. Tests

```bash
.venv/bin/python -m pytest          # ~3 s, sin red
```

Piezas de `tests/conftest.py`:

- `FakeSource`: imita `GarminSource`. Inyecta errores por llamada
  (`list_errors`, `download_errors[(id, fmt)]`, `unavailable`) y registra
  todas las peticiones en `calls`.
- `FakeSleep` y `FakeClock`: registran las pausas sin esperar.
- `sync(source, **opciones)`: ejecuta `run_sync` con todo lo anterior.
- `isolated_home` (autouse): `HOME` temporal y variables `GARMIN_*` borradas,
  para que ningún test lea ni escriba la clave o los tokens reales.
- `FakeHTTP` (en `test_personal_api.py`): sesión `requests` falsa con rutas
  y emisión de JWT.

| Fichero | Cubre |
|---|---|
| `test_dry_run.py` | Dry-run: no crea ni modifica ningún fichero y solo hace llamadas de listado. |
| `test_incremental.py` | Parada en la primera conocida, `--full`, reanudación por offset, `--since/--until`, `--limit 0`. |
| `test_resume.py` | Fallo de una actividad y reintento, Ctrl+C a mitad de actividad, reutilización de ficheros, máximo de intentos. |
| `test_backoff.py` | Backoff ante 429, `Retry-After`, parada con código 75, jitter en cada petición, pausas de lote. |
| `test_adaptive_pace.py` | Frenar al primer 429, ritmo recordado entre ejecuciones, recuperación tras una racha (también repartida entre ejecuciones), enfriamientos, tope del factor, dry-run sin escrituras. |
| `test_download.py` | Layout, fecha local, formatos `unavailable`, zip con varios ficheros, zip corrupto. |
| `test_client.py` | Traducción de excepciones de `garminconnect` y adaptador. |
| `test_personal_api.py` | Clave, caché del token, renovación, 401/403/429/5xx, sync completo sobre la Personal API, subcomando `api-key`. |
| `test_common.py` | Migraciones, BD de solo lectura, escritura atómica, lock, redacción. |
| `test_cli.py` | Valores por defecto, validación y que no exista ningún argumento de credenciales. |

**Regla: ningún test hace peticiones reales.** Para probar contra Garmin se
usa el escenario 1 del README.

## 9. Cambios habituales

### Cambiar el esquema de la BD

1. Añade una entrada **al final** de `MIGRATIONS` en `common/db.py`. Nunca
   edites una migración que ya existe: hay BD reales creadas con ella.
2. `SCHEMA_VERSION` se recalcula solo (`len(MIGRATIONS)`).
3. Añade un test de migración desde la versión anterior.
4. Actualiza el *Contrato de datos* del README y avisa a la app lectora:
   comprueba `PRAGMA user_version` y rechaza versiones que no conoce.

### Actualizar `garminconnect`

Su API y su autenticación cambian a menudo:

1. Lee el changelog (<https://github.com/cyberjunky/python-garminconnect/releases>).
2. Revisa que sigan existiendo y se comporten igual:
   - `Garmin(..., retry_attempts=)`, `login(tokenstore=)`, `client.dump()`;
   - `connectapi()`, `garmin_connect_activities`, `download_activity()`,
     `ActivityDownloadFormat`, `get_activity()`;
   - las excepciones `GarminConnect*Error` y dónde dejan la respuesta
     (`__cause__.response`).
3. Toca solo `client.py` y `auth.py`. Ejecuta los tests y el escenario 1 del README.
4. Ajusta el rango en `pyproject.toml` (ahora `>=0.3.22,<0.4`).

### Añadir un formato

1. Valor nuevo en `Format` (`models.py`).
2. Ruta en `GarminConnectSource.download` y en `PersonalApiSource`.
3. Nombre de fichero en `FILE_NAMES` y rama en `download_activity`.
4. Tests en `test_download.py` y documentación del layout en el README.

### Añadir un recolector (p. ej. Strava)

1. `trail_harvest/collectors/strava/` con su `__main__.py` y su `cli.py`
   (`python -m trail_harvest.collectors.strava`).
2. `SOURCE = "strava"`. Usa la **misma BD** (todas las tablas tienen
   `source`) y su carpeta `<data-dir>/strava/activities/YYYY/MM/<id>/`.
3. Reutiliza `common/`:
   - `db` (`ActivityRecord`, `insert_pending`, `queue`, `mark_done`…);
   - `pacing` (sus errores heredan de `TransientError` con `category`);
   - `fsutil`, `logging_setup`.
4. Un protocolo de fuente propio, igual que `GarminSource`, para testear con
   un cliente falso.
5. `listing.py` y `sync.py` de Garmin son casi genéricos. Cuando exista el
   segundo recolector, conviene extraer a `common/` lo que compartan de
   verdad. No antes: hoy solo hay un caso y abstraer ahora sería adivinar.
6. Si añade tablas o columnas, sigue el procedimiento de cambio de esquema.

## 10. Entorno de desarrollo

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
# Sin python3-venv (Debian): venv sin pip + pip del sistema
python3 -m venv --without-pip .venv && pip --python .venv/bin/python install -e '.[dev]'
```

En VS Code, selecciona `.venv/bin/python` como intérprete. Si no, el
editor marca `garminconnect` como no instalado.

## 11. Pendiente e ideas

- **Verificar con la API real** si la Personal API permite GPX/TCX, y
  ajustar la documentación según el resultado.
- La Personal API no publica límites de uso. Cuando haya datos reales
  (bloqueos y factor en los logs), ajustar el ritmo base o `speedup_after`.
- Fichero de configuración opcional (p. ej. `~/.config/trail-harvest/config.toml`)
  para no repetir las opciones en el cron.
- El lock usa `fcntl`: solo Linux/macOS.
