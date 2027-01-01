# Desarrollo de trail-harvest

Documento para quien vaya a mantener o ampliar el código: cómo está montado,
por qué se tomaron las decisiones y cómo hacer los cambios habituales.
El uso diario está en el [README](../README.md).

## 1. Objetivos y principios

- **Mis propios datos, sin saturar la API.** El recolector se comporta como
  una persona: pausas aleatorias antes de cada petición, lotes con pausas
  largas y backoff ante errores. Está pensado para ejecutarse muchas veces
  (timer de systemd en cada arranque) hasta completar el histórico.
- **Idempotente y reanudable.** Se puede cortar en cualquier momento (Ctrl+C,
  SIGTERM, apagado, rate limit) y la siguiente ejecución sigue sin duplicar nada.
- **Formato de salida estable.** Otra app lee la carpeta de datos y la BD. El
  esquema está versionado y documentado en el README (*Contrato de datos*).
- **Descargar y consolidar son pasos separados (F-036).** `sync` deja los
  datos tal como los dan los proveedores. Todo lo derivado (el PGN único,
  recorridos, registros unificados) lo genera `consolidate` en su propio
  directorio, leyendo la BD en solo lectura: nunca modifica lo descargado,
  y `sync` nunca lee lo consolidado.
- **Sin dependencias innecesarias.** Biblioteca estándar más `garminconnect`,
  `curl_cffi` y `requests`. Strava solo usa `requests`. `boto3` es opcional
  (extra `s3`) y solo se importa al replicar.

## 2. Arquitectura

```
                    cli.py  (argparse: api-key / login / sync / extract-originals)
                       │
                       ▼
                    sync.py  (GarminCollector: listado y descarga propios de Garmin)
                       │
             common/runner.py  (lock, sync_runs, ritmo, parada, cola, resumen)
                   ╱       ╲
          listing.py       download.py        ← no saben qué cliente hay debajo
                   ╲       ╱
             GarminSource (Protocol, client.py)
              ╱                          ╲
 GarminConnectSource (client.py)    PersonalApiSource (personal_api.py)
   sobre garminconnect + auth.py      requests + clave de la Personal API

 common/  ── runner.py (Collector + run)   db.py (SQLite, migraciones)
             pacing.py (pausas, backoff)
             fsutil.py (escritura atómica, lock)   logging_setup.py (redacción)
```

Strava (`collectors/strava/`) tiene la misma forma:

```
                    cli.py  (auth / sync / relink)
                       │
                    sync.py  ── listing.py (cursor `before` + duplicados de Garmin)
                       │     (StravaCollector sobre common/runner.py)
                       │     ── download.py (detail, streams, laps, GPX generado)
             StravaSource (Protocol, client.py)
                       │
     StravaApiSource (client.py) ── RateBudget (cabeceras de límite)
                       │
              StravaTokens (auth.py: OAuth2, renovación con refresh token)
```

Lichess (`collectors/lichess/`) es más sencillo: no hay cola ni descarga.

```
                    cli.py  (token / sync)
                       │
                    sync.py  (LichessCollector: todo ocurre en el listado)
                       │     ── common/chess.py (color/resultado, NDJSON del mes)
             LichessSource (Protocol, client.py)
                       │
     LichessApiSource (client.py: token opcional, exportación NDJSON)
```

Por encima de los recolectores, `trail_harvest/cli.py` (`python -m
trail_harvest sync --all`, F-026) los lanza seguidos llamando al `main()` de
cada CLI, con los argumentos que salen de `config.py`:

```
          cli.py  (sync --all | sync FUENTE…)
            │  ── config.py (config.toml → data_dir, sources, opciones → argv)
            ├─► garmin/cli.main(["sync", …])
            ├─► strava/cli.main([...])     cada uno: su lock, su log, su resumen
            ├─► lichess/cli.main([...])
            ├─► chesscom/cli.main([...])
            └─► fics/cli.main([...])
```

La consolidación (`python -m trail_harvest consolidate`, F-036) no pasa por
los recolectores: lee la BD en solo lectura y escribe en su directorio.

```
          cli.py  (consolidate [--full] [--dry-run])
            │  ── config.py (consolidate_dir)
          consolidate/run.py  (resolve_dir, BD en solo lectura, escribe si cambia)
            └─► consolidate/chess.py  (chess_games → chess.pgn, F-035)
```

El backup (`python -m trail_harvest backup`, F-041) tampoco pasa por los
recolectores: lee la BD y los ficheros y escribe solo en el destino.

```
          cli.py  (backup [--output DIR] [--dry-run])
            │  ── config.py (backup_dir)
          backup.py  (destino, disco físico, plan del espejo, instantánea con la
                      Backup API, validación, manifiesto y SHA256SUMS)
```

La verificación (`python -m trail_harvest verify`, F-040) solo lee: la BD
(como `immutable`), los ficheros y `/proc/locks`. Reutiliza las reglas de los
recolectores para no duplicarlas: `find_garmin_duplicate` para los enlaces,
`game_id_from_url`/`ID_TAG`/`split_pgn` para los ficheros en bruto y
`build_chess_pgn` para `chess.pgn`.

```
          cli.py  (verify [--source …] [--quick] [--full] [--strict] [--json] [--report F])
            │  ── config.py (consolidate_dir)
          verify.py  (locks, BD, files, actividades, enlaces, huérfanos, ajedrez,
                      consolidación → Report: hallazgos por nivel, resumen o JSON)
```

El estado (`python -m trail_harvest status`, F-043) usa las mismas piezas de
solo lectura que `verify` (`held_locks`, `open_readonly`) y además lee el
`manifest.json` de la última instantánea de `backup_dir`.

```
          cli.py  (status [--source …] [--json] [-v])
            │  ── config.py (consolidate_dir, backup_dir)
          status.py  (collect → diccionario: BD, fuentes, sync_runs, sync_state,
                      consolidación, backup, espacio, atención → texto o JSON)
```

Chess.com (`collectors/chesscom/`) sigue el mismo esquema que Lichess, por
meses en vez de por tandas:

```
                    cli.py  (user / sync)
                       │
                    sync.py  (ChesscomCollector: un mes por petición, cursor con margen)
                       │     ── common/chess.py (color/resultado, layout en bruto)
           ChesscomSource (Protocol, client.py)
                       │
    ChesscomApiSource (client.py: API pública, usuario guardado, sin token)
```

FICS (`collectors/fics/`) es igual, por años, con dos clientes debajo:

```
                    cli.py  (user / sync)
                       │
                    sync.py  (FicsCollector: un año por petición, parada por finger)
                       │     ── common/chess.py (color/resultado, split_pgn, merge_pgn)
              FicsSource (Protocol, client.py)
                       │
          FicsLiveSource (client.py)
            ╱                    ╲
 FicsWebClient                   FicsTelnet + parse_finger
 (ficsgames.org: cookie, zip)    (freechess.org:5000, invitado, block mode)
```

| Módulo | Responsabilidad |
|---|---|
| `collectors/garmin/cli.py` | Argumentos, validación, elección del método de autenticación, códigos de salida. |
| `collectors/garmin/sync.py` | `GarminCollector`: fase de listado (incremental y `--full` con offset), descarga de una actividad, textos del dry-run y estimación. `run_sync` delega en `common/runner.py`. |
| `collectors/garmin/listing.py` | Paginación: parada incremental, modo `--full` con callback por página, filtro de fechas. |
| `collectors/garmin/download.py` | Una actividad: formatos, extracción del original del zip (`.fit`, `.gpx` o `.tcx`: `extract_single_original`), reutilización de ficheros ya escritos, `summary.json`. |
| `collectors/garmin/extract.py` | `extract-originals` (F-020): extrae en local el original de los zips ya descargados que no lo tenían, sin pedir nada a Garmin. |
| `collectors/garmin/client.py` | Protocolo `GarminSource`, excepciones propias, traducción de errores de `garminconnect`, adaptador `GarminConnectSource`. |
| `collectors/garmin/auth.py` | Login SSO + MFA (subcomando `login`) y sesión solo con tokens. |
| `collectors/garmin/personal_api.py` | Clave de la Personal API, caché del token, cliente HTTP `PersonalApiSource`. |
| `collectors/garmin/models.py` | `RemoteActivity`, `Format`, `AuthMode`, `SyncOptions`, `SyncResult`. |
| `collectors/strava/cli.py` | `auth` (Client Secret por `getpass`, navegador, servidor local de callback) y `sync`. |
| `collectors/strava/auth.py` | OAuth2: URL de autorización, `parse_redirect`, intercambio del `code`, `StravaTokens` (renovación y guardado 0600). |
| `collectors/strava/client.py` | Protocolo `StravaSource`, excepciones, `RateBudget`, cliente HTTP `StravaApiSource`. |
| `collectors/strava/listing.py` | Listado con cursor `before`, parada incremental/`--full`/`--since`, `find_garmin_duplicate`. |
| `collectors/strava/download.py` | Una actividad exclusiva: `activity.json`, `streams.json`, `laps.json`, `activity.gpx` desde streams. |
| `collectors/strava/sync.py` | `StravaCollector`: listado con reparto exclusivas/duplicados, recomprobación antes de descargar (`before_item`), origen tras la descarga (`after_done`), política `daily_limit` y estimación por presupuesto. |
| `collectors/strava/relink.py` | `relink` (F-025): enlaza con Garmin, en local, las exclusivas ya descargadas, con `find_garmin_duplicate` y el detalle guardado. |
| `collectors/strava/models.py` | `RemoteActivity` (hora local sin la `Z` falsa), `Format`, `guess_origin`, `garmin_id_from_external`. |
| `cli.py` | `sync --all` / `sync FUENTE…`: plan (fuentes y `argv` de cada una), validación previa con el parser de cada recolector, ejecución seguida aislando fallos, resumen y código de salida. `consolidate`: carpeta de datos y directorio de consolidación, y llama a `consolidate/run.py`. |
| `config.py` | `config.toml` con `tomllib`: `data_dir`, `sources`, `consolidate_dir` (F-036), una sección de opciones por fuente (`options_to_argv`); rechaza cuentas, claves desconocidas y valores anidados. |
| `consolidate/run.py` | `consolidate` (F-036): `resolve_dir` (por defecto `<data-dir>/consolidate`; rechaza la carpeta de datos y los directorios de `sync`), BD en solo lectura, `write_if_changed` (escritura atómica solo si cambia el contenido, o siempre con `--full`), protección ante menos partidas (B-010: `refused`, código 1, salvo `--allow-shrink`), BD ilegible → código 1, resumen. |
| `backup.py` | `backup` (F-041): `resolve_output` (obligatorio, fuera de la carpeta de datos), `physical_disks`/`same_disk` (por `/sys/dev/block`, atravesando LVM y cifrado), `make_plan` (espejo: `copy`/`replace`/`same`/`corrupt` frente al sha256 de `files`, ficheros que solo quedan en el espejo, exclusiones), `snapshot_db` (Backup API; `immutable` si no hay `-wal` y comprobación de que la BD no cambió, si no `mode=ro`), `validate_db`, manifiesto y `SHA256SUMS`, instantánea en temporal renombrado al final. |
| `verify.py` | `verify` (F-040): `held_locks` (por `/proc/locks`, sin tocar los locks; si no, `flock` compartido de solo lectura), `open_readonly` (`immutable` salvo `-wal` con contenido o sync en curso), una función por grupo (`check_database`, `check_files`, `check_activities`, `check_links`, `check_orphans`, `check_chess`, `check_consolidated`) que añade `Finding` (nivel, `check`, fuente, id, ruta, mensaje) a un `Report`; resumen con ejemplos, JSON y `--report` fuera de la carpeta de datos. |
| `notify.py` | Notificaciones (F-050): credenciales por canal, `send_telegram`/`send_email`, `should_notify` y `build_message`; `cli.run_all` llama a `notify_sync` al final y `cli.run_s3`, a `notify_s3` (F-053). Nunca muestra el texto de las excepciones de `requests` (llevan la URL con el token). |
| `summary.py` | Resumen de las notificaciones (F-052): `known_ids` antes de cada `sync` y `summarize` después; lo nuevo es la diferencia. Solo lee la BD; si falla, la notificación sale sin él. |
| `s3.py` | Réplica en S3 (F-051): `make_plan` compara el sha256 local con `index.json` y con el listado del bucket; `find_losses` compara los recuentos de la BD con los de la subida (B-013); `Store` es lo que se necesita del bucket y `BotoStore`, lo único que usa boto3. |
| `status.py` | `status` (F-043): `collect` reúne en un diccionario serializable (el JSON, `format` 1) la BD, cada fuente (`activities`/`chess_games`, `sync_runs` con la última, la última correcta y las sin terminar, `sync_state`), la consolidación (`build_chess_pgn` frente a `chess.pgn`), el último backup (su `manifest.json`), el espacio y la lista de atención; `print_status` lo presenta. Código 0 siempre que pueda informar. |
| `consolidate/chess.py` | `chess.pgn` (F-035): `build_chess_pgn` (todas las partidas de `chess_games` ordenadas por `played_at_utc`), `add_tags` (añade `Platform`, `PlatformGameId` y `UTCDate`/`UTCTime` si faltan; nunca sobrescribe). |
| `common/runner.py` | Base común de una ejecución (F-006): `Collector` (lo que aporta cada recolector), `run()` (lock, migraciones, `sync_runs`, ritmo persistido, dry-run, clasificación de la parada, resumen), `download_phase` genérica, códigos de salida, `parse_formats`. |
| `collectors/garmin_health/` | Datos diarios de salud (F-048), sobre `common/runner.py` y sin cola: `due` calcula qué falta desde `health_metrics`. `metrics.py`: catálogo fijo (`METRICS`), `has_data`, `loses_data`, `split_by_day`. `store.py`: fichero por día. Para pedir un tipo nuevo basta con añadirlo a `METRICS`. |
| `common/db.py` | Esquema, migraciones (`PRAGMA user_version`), consultas, enlaces entre fuentes, `chess_games` (v3: `ChessGameRecord`, `insert_chess_games`, `replace_chess_games`, `known_game_ids`). Genérico por `source`. |
| `common/chess.py` | Utilidades de ajedrez para los recolectores: `my_color`, `my_result`, `pgn_result`, `epoch_to_iso`, `raw_rel_path` (layout en bruto), `merge_ndjson` (añadir partidas al fichero del mes sin duplicar, atómico) y PGN: `pgn_tags`, `split_pgn` (normaliza CRLF), `merge_pgn` (sustituye por id, ordena por `Date`/`Time`, escribe solo si cambia). |
| `collectors/chesscom/client.py` | Usuario (`find_user`, `save_user`, `check_username`), protocolo `ChesscomSource`, errores, cliente HTTP `ChesscomApiSource`. |
| `collectors/chesscom/models.py` | `ChesscomGame` (partida → `ChessGameRecord`, mes del archivo), `SyncOptions`, `SyncResult`. |
| `collectors/chesscom/sync.py` | `ChesscomCollector`: meses desde el cursor, `month_settled`, escritura solo si cambia, recuento con `/stats`. |
| `collectors/fics/client.py` | Usuario (`find_user`, `save_user`, `check_username`), protocolo `FicsSource`, errores, `FicsWebClient` (cookie de visitante, zip, 404 con «No games»/«not in the database», `Retry-After`), `FicsTelnet` (invitado, *block mode*), `parse_finger`, GameBot (`GameBotEntry`, `GameBotSession`, `parse_history`, `parse_moves`, `gamebot_new`), `FicsLiveSource`. |
| `collectors/fics/models.py` | `FicsGame` (partida PGN → `ChessGameRecord`, `via`), `server_time_to_utc`/`utc_to_server_time` (Este/Pacífico), `gamebot_start_to_utc`, `gamebot_pgn`, `speed_from_time_control`, `move_times` (`%emt`), `SyncOptions`, `SyncResult`. |
| `collectors/fics/sync.py` | `FicsCollector`: años del actual hacia atrás, `year_settled`, años hechos, límite de 12 h para el abierto, parada por `finger`, `oldest`, ficheros por mes con `merge_pgn`, recuento, respaldo por GameBot y sustitución por la web. |
| `common/pacing.py` | `Pacer` (pausas), `RetryingCaller` (reintentos), `TransientError`, políticas. |
| `common/differences.py` | Partidas y actividades guardadas que no coinciden con su web (F-058): `check` y `check_activities` comparan, `record` lo anota en `sync_state` (`differences`), y `cli.run_all` avisa con `pending` y `mark_notified`. |
| `common/overlap.py` | `OverlapWindow`: hasta dónde llega el listado incremental de Garmin y Strava (B-014). |
| `common/fsutil.py` | `atomic_write_bytes/json`, limpieza de temporales, `RunLock` (`flock`). |
| `common/logging_setup.py` | Consola + fichero diario, filtro que elimina tokens, claves y contraseñas. |

**Regla de dependencias:** solo `client.py` y `auth.py` importan
`garminconnect`, y solo `personal_api.py` habla HTTP con la Personal API.
`common/` no importa nada de `collectors/`, y los recolectores no se importan
entre sí; `consolidate/` solo usa `common/` y no importa ningún recolector: Strava solo conoce a Garmin a través de la BD (`source='garmin'`).

## 3. Flujo de una ejecución `sync`

1. **CLI.** Valida opciones y resuelve `--auth auto` (si hay clave de API, la
   usa; si no, los tokens de login).
2. **Lock** sobre `<data-dir>/.lock`. Si otro proceso lo tiene, sale con código 4.
3. **BD.** Abre `trail-harvest.db` (WAL), aplica las migraciones pendientes y
   crea la fila de `sync_runs`.
4. **Autenticación.** Llama a `source_factory()`. Así la sesión se abre ya con
   el lock cogido, y dos procesos no refrescan tokens a la vez.
5. **Fase de listado.**
   - *Incremental:* pagina desde la más reciente y para al pasar de los 30
     días anteriores a la primera ya conocida (`OverlapWindow`). Inserta todas las nuevas como `pending` en **una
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
7. **Parada.** `Collector.classify()` traduce lo que la haya cortado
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

### Mantenimiento local: `extract-originals` (Garmin, F-020)

Las actividades importadas en Garmin (58 grabaciones de Runtastic de
2015–2017 en los datos reales) traen en su `original.zip` un único
`<id>_ACTIVITY.gpx`, sin FIT. Runtastic ya no existe: ese GPX es la única
copia que queda. Desde F-020 `download_activity` lo extrae como
`original.gpx` (o `original.tcx`), y `extract-originals` repara las ya
descargadas:

1. Sin BD → código 2. `--dry-run`: BD en solo lectura, sin lock ni log.
   Si no, el **mismo lock que `sync`** (`.lock`) y migraciones.
2. Candidatas (`extract.candidates`): Garmin, `status='done'`, con
   `original_zip` en `files` y sin ningún `original_fit`/`original_gpx`/
   `original_tcx` `done`. Se revisan de la más antigua a la más reciente.
3. Por cada una: lee el zip de disco, comprueba su sha256 contra `files`,
   `extract_single_original` (la misma función que la descarga). Varios
   ficheros u otra extensión → se salta (solo zip). Zip que falta, no
   coincide o está roto → fallida (código 1) y sigue.
4. `write_extracted` (también compartida con la descarga): si el fichero ya
   está en disco con el mismo contenido se reutiliza; si no, escritura
   atómica. Después `db.add_files`: un *upsert* de esas filas, sin borrar
   las demás ni cambiar estado, intentos o fechas de la actividad (a
   diferencia de `mark_done`).

Idempotencia: una segunda ejecución no encuentra candidatas (salvo los zips
múltiples, que se vuelven a saltar). Un corte entre escribir y registrar
deja el fichero en disco; la siguiente lo reutiliza y lo registra.

### Diferencias en Strava

- **Listado con cursor, no con offset.** `GET /athlete/activities` admite
  `before` (epoch). Cada página pide `before = inicio más antiguo visto + 1 s`,
  así que la actividad del borde se repite y se descarta (`seen`). Las
  actividades nuevas no desplazan nada. `--full` guarda el cursor en
  `sync_state.backfill_before`. `--until` se traduce en un cursor inicial 2
  días después (la fecha es local) y se filtra en local. `--since` para el
  listado al pasar de esa fecha, porque va hacia atrás.
- **Reparto al listar** (`_store`): cada actividad nueva pasa por
  `find_garmin_duplicate`. Las exclusivas entran `pending`; los duplicados
  entran `done` (sin `local_path`) con una fila en `activity_links`, todo en
  la misma transacción que el resto de la página.
- **Recomprobación al descargar.** Antes de pedir una actividad de la cola se
  vuelve a buscar en Garmin, por si Garmin la trajo después del
  listado. Si aparece, se enlaza (`db.mark_linked`) sin gastar peticiones.
- **Origen.** `guess_origin` (por `external_id` y `device_name`) se guarda
  al listar y se recalcula con el detalle (que trae `device_name`) al descargar.
- **Lock propio** (`.lock-strava`): Garmin y Strava pueden ejecutarse a la vez
  sobre la misma BD. SQLite en WAL serializa las escrituras, que son
  transacciones cortas.

**Criterio de duplicado** (`listing.find_garmin_duplicate`):
1. `external_id` = `garmin_push_<id>[-<id>…]` (o `garmin_ping_…`) y alguno
   de esos ids existe en la BD → `method='external_id'`. En las multideporte
   Strava separa los tramos y cada uno lleva todos los ids (tramos y padre);
   Garmin solo tiene la padre, que suele empezar a otra hora.
2. Si no, actividades de Garmin con inicio cercano → la de inicio más
   cercano, `method='start_time'`, si se cumple alguna de estas condiciones:
   - **mismo segundo** (±2 s): es la misma grabación aunque la duración
     difiera (rodillos o caminatas recortados en una de las plataformas:
     diferencias de hasta un 40 % en los datos reales);
   - **origen Garmin** (`guess_origin` = `garmin`): la ventana pasa a ±15 min y
     no se mira la duración (en natación en piscina el inicio difiere 2–5 min
     entre Garmin y Strava), pero solo si es del **mismo deporte**
     (`sport_family`: natación, remo/kayak, ciclismo, carrera, caminata,
     fuerza; un tipo sin familia no vale) y es la **única** actividad de
     Garmin en la ventana (B-008). Así una sesión de fuerza no se toma por el
     ciclismo que vino después, ni un calentamiento por la carrera;
   - si no, inicio a ±60 s y duración (`duration_s`) igual a `elapsed_time` o
     `moving_time` de Strava (±5 %, mínimo ±60 s). Si falta alguna duración,
     basta con la hora.

   En ninguna de las tres si se conocen los dos deportes y son de familias
   distintas (B-018). Si no se conoce alguno, deciden las otras condiciones.
3. En los dos pasos, solo cuenta una actividad de Garmin **descargada con su
   original**: `status='done'` y alguno de `GARMIN_ORIGINAL_FORMATS`
   (`original_zip`, `original_fit`, `original_gpx`, `original_tcx`) `done` en
   `files` (`db.has_done_file`; B-009). Si no, la de Strava se trata como
   exclusiva y se descarga. Si el `external_id` nombra una actividad de
   Garmin que existe pero sin original, no se busca otra por hora (el id es
   inequívoco). Comprobado con la copia de la BD real (2026-12-23): los 868
   enlaces salen iguales y ninguna exclusiva cambia.

Ojo: en `garmin_ping_<n>`, `n` **no** es el id de la actividad en Garmin
(es otro identificador interno), así que esas actividades se emparejan por
hora. Las reglas salen de revisar los no emparejados del primer dry-run real
(2026-12-12): 1200 en Strava → 864 enlazadas y 336 exclusivas.

### Mantenimiento local: `relink` (Strava, F-025)

Una exclusiva ya descargada no vuelve a pasar por `find_garmin_duplicate`:
si Garmin la trae después (p. ej. un backfill de Garmin posterior), su
original llega después (B-009) o las reglas mejoran, se queda sin enlazar. Caso real: los 2 tramos de la
multideporte del 2019-07-21, enlazados a mano el 2026-12-12.

1. Sin BD → código 2. `--dry-run`: BD en solo lectura, sin lock ni log. Si
   no, el lock de Strava (`.lock-strava`) y migraciones.
2. Candidatas (`relink.candidates`): Strava, `done`, con `local_path` y sin
   fila en `activity_links`, de la más antigua a la más reciente.
3. Datos de cada una: `summary_json` completado con el `activity.json`
   guardado (si se puede leer). El detalle trae `device_name`, que el
   listado no trae: con él `guess_origin` reconoce una grabación de un
   Garmin y la ventana pasa a ±15 min, como al listar las que sí lo dicen
   en `external_id`.
4. `find_garmin_duplicate` (sin cambios) → `db.add_link` en su propia
   transacción. No se toca `activities` ni `files`.

Idempotente: lo enlazado deja de ser candidato. No hay red, así que no hay
ritmo ni autenticación.

### Diferencias en Lichess

- **Sin cola.** `LichessCollector` redefine `download_phase`, `remaining` y
  `queued` (vacíos) y `has_queue = False`; todo ocurre en `listing_phase`.
  Las partidas van a `chess_games`, no a `activities`.
- **Exportación por tandas.** `GET /api/games/user/{usuario}` con
  `sort=dateAsc`, `max=--batch-size`, `since=<cursor>`, `ongoing=true`,
  `pgnInJson`, `opening` y `clocks`. Cada tanda se lee entera (unos
  segundos) y se guarda antes de pedir la siguiente, con
  `since = createdAt de la última + 1`. Termina cuando una tanda trae menos
  de `max`.
- **Orden de escritura por tanda:** primero `merge_ndjson` en el fichero del
  mes (atómico, sin duplicar por `id`), después `insert_chess_games` y el
  cursor en una transacción. Si se corta entre medias, la siguiente ejecución
  repite la tanda sin efectos.
- **Cursor y partidas en curso.** `sync_state['cursor_ms:<cuenta>']`. Las
  partidas en curso (`status` `created`/`started`) no se guardan, y el
  cursor se limita a `min(siguiente since, createdAt de la en curso más
  antigua)`. Motivo: `since` filtra por el inicio de la partida y por
  defecto solo salen las terminadas; sin este límite, una partida por
  correspondencia que empezó antes que otras ya guardadas no se descargaría
  nunca. Coste: mientras siga abierta, cada sync vuelve a pedir desde su
  inicio.
- **`--limit`** corta en la primera partida nueva que no cabe y deja el
  cursor justo antes de ella.
- **Resultado.** La etiqueta `Result` del PGN manda. Sin PGN: `winner` →
  `1-0`/`0-1`; `aborted`, `noStart`, `unknownFinish` → `*`; cualquier otra
  terminada sin ganador → tablas. Contra el ordenador, el rival se guarda
  como `Stockfish nivel N`.
- **Recuento.** El perfil (`/api/account` con token, `/api/user/{usuario}`
  con `--user`) da el nombre exacto de la cuenta (se guarda así en
  `account`) y `count.all`. Al terminar sin `--limit`, si BD + en curso <
  `count.all`, avisa y sugiere `--full`. Solo avisa: Lichess no documenta
  qué incluye ese número.

### Diferencias en Chess.com

- **Sin cola**, como Lichess (`has_queue = False`, todo en
  `listing_phase`).
- **Por meses.** `GET /pub/player/{usuario}` (nombre exacto de la cuenta),
  `…/games/archives` (lista de meses con partidas) y `…/games/{YYYY}/{MM}`
  por cada mes desde el cursor, en serie. Cada mes se guarda antes de pedir
  el siguiente.
- **Mes = mes de fin.** Chess.com archiva cada partida en el mes UTC en que
  terminó, y solo las terminadas. El fichero en bruto usa ese mes
  (`ChesscomGame.raw_path`), no el de `played_at_utc`: así cada fichero es
  exactamente la respuesta de un mes. Por eso la correspondencia no necesita
  nada especial (a diferencia de Lichess, no hay partidas en curso que
  vigilar).
- **Cursor con margen.** `sync_state['month_cursor:<cuenta>']` es el primer
  mes que aún puede cambiar. Un mes está **cerrado** cuando han pasado
  `settle_days` (2) desde su fin (`month_settled`): Chess.com refresca sus
  datos cada 12–24 h, y sin margen se perderían las partidas de las últimas
  horas del mes. El cursor avanza mes a mes (`pin or next_month(mes)`) y se
  queda en el primero abierto, ilegible o incompleto.
- **Orden de escritura por mes:** el fichero se reescribe (atómico) solo si
  los bytes de la respuesta cambian, y nunca con una ilegible o a la que le
  falten partidas del fichero (B-017); después `insert_chess_games` de las
  nuevas y el cursor en una transacción.
- **Conversión.** `game_id` = `live/<n>` o `daily/<n>` (sacado de la URL;
  los números de los dos tipos pueden coincidir). `played_at_utc`:
  `start_time` (solo en *daily*), si no `UTCDate`/`UTCTime` del PGN, si no
  `end_time`. Resultado: etiqueta `Result` del PGN; si no, los campos
  `result` de cada lado (`win`, tablas según `DRAW_RESULTS`). `daily` →
  `speed='correspondence'`, `chess` → `variant='standard'`. Apertura: el
  nombre sale del *slug* de la URL `eco` y el código de la etiqueta `ECO`.
- **Recuento.** Suma `win+loss+draw` de cada `chess_*` en `/stats` y lo
  compara con las puntuables de la BD (`chess_game_count(rated=True)`). Solo
  avisa; un fallo de `/stats` no cambia el código de salida.

### Diferencias en FICS

- **Sin cola**, como Lichess y Chess.com.
- **Dos servicios.** Las partidas salen de **ficsgames.org** (FICS Games
  Database, de voluntarios): `GET /download/games?gametype=11&player=…&
  year=AAAA&month=0&movetimes=1` → zip con un PGN del año, con
  `{[%emt H:MM:SS]}` por jugada. `finger` sale del **servidor de juego**
  (`freechess.org:5000`, telnet, como invitado) y sirve para comprobar el
  usuario y el recuento. GameBot, en el mismo servidor, solo como respaldo.
- **Web.** Sin la cookie `fv` responde 302 a la portada: `FicsWebClient` pide
  la portada si no hay cookie, y si la descarga redirige la tira y repite una
  vez. 404 → año vacío («No games of X found in AAAA») o usuario inexistente
  («Player X is not in the database»). `allow_redirects=False` para ver la
  redirección. El zip se lee en memoria con tope de tamaño.
- **Telnet en *block mode*** (`iset block 1`): cada comando va con un id
  (`N finger X`) y su respuesta llega como `\x15N\x16código\x16texto\x17`;
  lo de fuera del bloque (bienvenida, *shouts*, avisos) se descarta. Así no
  hace falta silenciar canales ni adivinar dónde acaba la respuesta. `finger`
  de un prefijo devuelve el de otra cuenta: se exige el nombre completo.
- **Años, del actual hacia atrás** (`_scan`):
  - cerrado (`year_settled`: 2 días tras su fin, UTC) y en
    `years_done:<cuenta>` → no se pide;
  - abierto pedido hace menos de `min_hours` (12) → no se pide
    (`year_fetched_at:<cuenta>:<año>`);
  - primera vuelta (`oldest:<cuenta>` sin fijar): antes de pedir un año
    cerrado, si la BD ya tiene las puntuables de `finger` (sin bughouse) →
    para y fija `oldest = año + 1`. Sin `finger` o sin cuadrar, llega a 1999
    y fija `oldest = 1999`. Después no se baja de `oldest` ni se consulta
    `finger` para esto. `--full`: todos desde 1999.
  - `finger` se pide como mucho una vez por ejecución y solo si hace falta
    (vuelta atrás o recuento tras pedir algún año). Si falla, se sigue sin
    él; si dice que el usuario no existe, código 3.
- **Orden de escritura por año:** los ficheros de mes (`merge_pgn`, solo si
  cambian), después filas nuevas y estado (`years_done` o `year_fetched_at`)
  en una transacción. Un corte entre medias repite el año sin efectos.
  `oldest` se guarda al terminar la vuelta sin fallos.
- **Ficheros por mes UTC de inicio**, no por año: el año de la web es el de
  **fin** (las partidas aplazadas conservan su fecha de inicio, a veces de
  un año anterior) y el mismo layout que Lichess sirve a la app. Cada mes se
  funde con lo que ya había: una partida que vuelve a llegar sustituye a la
  anterior (pensado para F-032: una partida traída sin tiempos se completa).
- **Conversión.** `game_id` = `FICSGamesDBGameNo` (= id de GameBot).
  `played_at_utc`: `Date`/`Time` en hora del servidor → UTC
  (`America/New_York` desde el 2014-12-05, `America/Los_Angeles` antes).
  `Event` = `FICS (rated|unrated) <tipo> game`: `rated`, y el tipo es el
  ritmo (`lightning`/`blitz`/`standard`/`untimed`) o la variante
  (`crazyhouse`, `wild/fr` → `chess960`…); en las variantes, el ritmo sale
  de `TimeControl` con la regla de FICS (base + ⅔ del incremento). Elo 0 →
  `NULL`. Sin `opening` ni `url`. `raw_json` = cabecera + `move_times_s` +
  `via` (`web`).
- **Respaldo por GameBot (F-032).** `_scan` captura `RetriesExhaustedError`
  de categoría `server_error` al pedir un año y, en sync real y con
  partidas de la cuenta en la BD, llama a `_fallback` antes de relanzarla
  (la ejecución sigue acabando en 75). `client.gamebot_new` abre una sesión:
  `tell GameBot history <cuenta> -bot` / `next -bot` (la respuesta llega
  fuera del bloque, tras `(told GameBot)`, hasta `MoreGamesExist`/
  `NoMoreGames`) y, por cada partida hasta la primera conocida,
  `examine <posición en la página>` (el mensaje de GameBot da jugadores,
  inicio **con zona** y final), `forward 999`, `moves` y `unexamine`.
  Comprueba jugadores y número de medias jugadas frente al listado.
  `models.gamebot_pgn` monta un PGN con la misma cabecera que la web (sin
  RD, relojes ni `%emt`); `on_game` guarda cada partida al llegar
  (`merge_pgn` + `insert_chess_games`, `via='gamebot'`, `move_times_s`
  `null`). Una respuesta inesperada de GameBot (`GameBotError`) corta el
  respaldo sin perder lo guardado. Cuando la web vuelve a dar el año,
  `_year` detecta los ids con `via='gamebot'` y `db.replace_chess_games`
  los sustituye; `merge_pgn` ya sustituía el fichero.
- **El epoch de GameBot no se usa**: va desplazado +4 h (verano) o +5 h
  (invierno) respecto a UTC (aplica dos veces la zona del Este; comprobado
  con `history` del servidor). El inicio sale del mensaje de `examine`
  (`Tue Mar 10, 12:52 PDT 2026`).

## 4. Garantías y cómo se consiguen

| Garantía | Mecanismo |
|---|---|
| Nada se duplica | PK `(source, activity_id)` + `INSERT OR IGNORE`; la cola solo incluye `pending`/`error`. |
| No hay ficheros a medias | `atomic_write_bytes`: temporal con `O_EXCL`, `fsync`, `os.replace`, `fsync` del directorio. Los temporales huérfanos se borran al volver a la carpeta. |
| `done` = todo en disco | `mark_done` solo se llama cuando `download_activity` ha terminado; `summary.json` se escribe el último. |
| Reanudar no repite peticiones | Si un fichero ya existe, se reutiliza (se lee de disco para calcular su hash) en vez de volver a pedirlo. |
| El modo incremental no deja huecos | Commit único al final del listado: si se corta a medias no se inserta nada, y la siguiente vuelve a empezar por lo más reciente. |
| El modo incremental ve lo subido tarde (B-014) | Vuelve a mirar 30 días desde la última conocida, no desde hoy: así vale también tras un tiempo sin actividades. Para al salir de la ventana aunque no conozca la actividad; si no, con un backfill a medias lo recorrería entero. Suele ser una sola petición. |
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
- `Pacer.service` solo cambia el nombre del servicio en los mensajes
  ("Garmin está limitando…" / "Strava está limitando…").

### Presupuesto de Strava

Strava sí publica sus límites: por app y atleta, 100 lecturas cada 15 min y
1.000 al día (200/2.000 en total). La ventana corta se reinicia a :00, :15,
:30 y :45, y la diaria a medianoche UTC. `RateBudget` (`strava/client.py`):

- lee `X-ReadRateLimit-Limit/Usage` (o `X-RateLimit-*` si faltan) de cada
  respuesta;
- antes de cada petición, si a la ventana corta le quedan `reserve` (3)
  lecturas o menos, **duerme hasta el siguiente cuarto de hora** (+5 s);
- si al día le quedan 3 o menos, lanza `DailyLimitError`
  (`category='daily_limit'`). Su política tiene `max_retries=0`, así que
  `RetryingCaller` la convierte en `RetriesExhaustedError` y la ejecución
  para con código 75 y `stopped_reason='daily_limit'`. No llama a
  `slow_down()`, porque no es un bloqueo;
- un 429 lleva `retry_after` hasta la siguiente ventana (o hasta medianoche si
  el día está agotado), así que el backoff normal ya espera lo justo;
- al cambiar de cuarto de hora o de día sin cabeceras nuevas, pone el
  contador a cero.

El reloj de pared (`wall_clock`) y `sleep` son inyectables. La estimación del
resumen usa como mínimo `lecturas por actividad × 900/97 s`.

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
  entre ejecuciones con `--limit`, la racha se acumula entre ejecuciones y el factor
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
  **Verificado el 2026-12-13 (F-016):** esas rutas responden **404**, no 403,
  incluso en una actividad con GPS (ciclismo de montaña de 24 km con su FIT
  de 245 KB). Así que con la Personal API nunca hay GPX/TCX de Garmin. Un 404
  se registra como `unavailable` de esa actividad y se vuelve a intentar en
  la siguiente, porque con el login también significa «sin recorrido». No se
  cambió para cortar tras el primer 404: por defecto solo se pide `original`.
  El recorrido sale del FIT (F-018).
- Referencias: [documentación](https://developer.garmin.com/gc-developer-program/personal/personal-api/)
  y [cliente oficial](https://github.com/garmin/connect-personal-api-python).

### Strava (OAuth2)

- `auth` construye `https://www.strava.com/oauth/authorize?...&scope=read,activity:read_all&state=<aleatorio>`
  con `redirect_uri=http://localhost:<puerto>/callback`. Strava solo exige que
  el dominio coincida con el *Authorization Callback Domain* de la app
  (`localhost`); el puerto puede ser cualquiera.
- `wait_for_redirect` levanta un `http.server` en `127.0.0.1` que atiende
  peticiones hasta recibir `/callback` (máximo 5 min) y responde con una
  página "ya puedes cerrar". El `code` solo se loguea en DEBUG. Con
  `--manual` no hay servidor: el usuario pega la URL.
- `parse_redirect` comprueba `state` (CSRF) y `error`. `check_scope` exige
  `activity:read_all`; si solo hay `activity:read`, avisa de que las privadas
  no se verán.
- `POST /oauth/token` con `grant_type=authorization_code` → `access_token`
  (6 h), `refresh_token`, `expires_at` y `athlete`. Se guarda todo, con el
  Client ID y el Client Secret (hace falta para renovar), en
  `~/.config/strava/trail-harvest.json` (0600).
- `StravaTokens.access_token()` renueva con `grant_type=refresh_token` si al
  token le queda menos de 1 h, y **guarda el refresh token devuelto**, porque
  Strava puede rotarlo. Un 400/401/403 en la renovación → `AuthRequiredError`
  (código 3). Un 401 en una petición de datos fuerza una renovación y se
  reintenta una vez.
- El Client ID se acepta por `--client-id` (no es secreto), por
  `STRAVA_CLIENT_ID` o se toma del fichero existente. El Client Secret, solo
  por `getpass` o `STRAVA_CLIENT_SECRET`. `client_secret=` está en el filtro
  de redacción del log.

### Lichess (token personal, opcional)

- Se crea **sin scopes** en lichess.org/account/oauth/token: exportar las
  propias partidas no necesita ninguno (verificado en la especificación
  OpenAPI), y un token sin scopes no permite nada si se filtra.
- `token` lo pide con `getpass` (o lo lee de la entrada estándar sin
  terminal), lo valida con `GET /api/account` y solo entonces lo guarda en
  `~/.config/trail-harvest/lichess-token` (0600, directorio 0700). También
  `LICHESS_API_TOKEN` (prioridad sobre el fichero salvo `--token-file`).
  Nunca como argumento (`test_cli_never_accepts_token_as_argument`).
- `Authorization: Bearer <token>`; sin token, peticiones anónimas (más
  lentas). 401/403 → `AuthRequiredError` (código 3). El filtro de
  redacción oculta `lip_…` en cualquier parte del mensaje.

### Chess.com (sin autenticación)

- La API *Published-Data* es pública: no hay token. Solo hace falta el
  usuario, que no es secreto pero es un dato personal y no va en el repo.
- `user NOMBRE` (argumento posicional, al no ser secreto) lo valida con
  `GET /pub/player/{usuario}` y guarda el nombre en minúsculas en
  `~/.config/trail-harvest/chesscom-user` (0600, directorio 0700).
  Prioridad en `sync`: `--user` > `CHESSCOM_USERNAME` > fichero (salvo
  `--user-file`, que manda sobre la variable).
- 404/410 → `UserNotFoundError` (código 3, «guarda el correcto con `user`»).
  User-Agent genérico, sin datos personales.

### FICS (sin autenticación)

- La web y `finger` son públicos. Solo hace falta el usuario: `user NOMBRE`
  lo comprueba con `finger` (telnet, como invitado: sin contraseña) y guarda
  el nombre tal como lo escribe FICS en `~/.config/trail-harvest/fics-user`
  (0600, directorio 0700). `FICS_USERNAME` y `--user` como en Chess.com. En
  la BD y en las rutas, la cuenta va en minúsculas.
- User-Agent propio (`trail-harvest/0.1 (+personal data sync)`), sin datos
  personales, para que la web pueda distinguirlo de los crawlers.

### Login (garminconnect 0.3.x)

- Desde la 0.3 ya no usa `garth`. Tokens en `<tokens-dir>/garmin_tokens.json`,
  escritos por la propia librería (0600, atómico, sin seguir symlinks). Los
  refrescos a mitad de ejecución también se persisten solos.
- **Riesgo conocido:** si `Garmin()` tiene email y contraseña y la API rechaza
  los tokens guardados, la librería hace un login SSO completo sin avisar.
  Desde una ejecución automática eso puede repetir logins y provocar bloqueos (427/429). Por eso:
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
| Extraer también un `.gpx`/`.tcx` único como `original.gpx`/`original.tcx` (F-020) | Las actividades importadas (Runtastic) no tienen FIT; sin esto la app tendría que descomprimir el zip. Formatos nuevos `original_gpx`/`original_tcx`, distintos de `gpx`/`tcx` (exportaciones generadas por Garmin), para no pisarlos y para que la app sepa cuál es el fichero subido. Solo amplía el contrato: no hay migración (`files.format` es texto libre). |
| Reproceso como subcomando aparte (`extract-originals`), no dentro de `sync` (F-020) | Es un arreglo puntual del histórico: no tiene sentido recorrer los zips en cada arranque. Al no tocar la red, no necesita autenticación ni ritmo. No se registra en `sync_runs` (`mode` solo admite `sync`/`dry-run` y cambiar el `CHECK` exige reconstruir la tabla). |
| GPX/TCX suelto (sin zip) como `original.gpx`/`.tcx` (F-020) | No se ha visto nunca, pero ya se admitía el FIT suelto: sin esto, la actividad quedaría en `error` cinco veces. Se reconoce por el contenido (`<gpx`, `<TrainingCenterDatabase` al principio); cualquier otro XML sigue siendo un original no válido. |
| Strava: la ventana ampliada (±15 min) exige mismo deporte y candidato único (B-008) | Solo la hora y el origen Garmin no distinguen dos actividades seguidas (fuerza → ciclismo, calentamiento → carrera): si la segunda aún no está en Garmin, se enlazaba la primera y la de Strava no se descargaba. La distancia no sirve de evidencia (en las nataciones reales difiere hasta un 11 %) y la duración tampoco (Strava cuenta los descansos). Familias por palabras clave del tipo, válidas para los dos proveedores; con los datos reales, los 6 enlaces que usan la ventana (natación, sin otro candidato) y los 868 en total salen iguales. Las reglas fuertes (mismo segundo; ±60 s con la misma duración) no cambian. |
| Strava: por hora no se enlazan dos deportes distintos, ni con el mismo segundo (B-018) | Antes la de Strava no se descargaba, y podía ser la única copia. Si el deporte se cambió en una sola web, sobra una descarga, que es el error barato. Por `external_id` no se mira: el id es inequívoco, y hay 2 casos reales con el deporte cambiado. Revisado el 2026-12-31: ninguno de los 322 enlaces por hora cambia. |
| Strava: solo se omite la descarga si el original de Garmin ya está (B-009) | Una actividad de Garmin `pending`, en `error` (también fuera de la cola) o sin original no garantiza ninguna copia: omitir la de Strava podía dejar la actividad sin datos. Un duplicado temporal cuesta 3 lecturas de Strava y `relink` lo enlaza después conservando ficheros. Se mira `files` en la BD, no el disco (eso es de `verify`, F-040). |
| `relink` conserva los ficheros del duplicado (F-025) | Ya se descargaron y no se pueden volver a pedir gratis (3 lecturas del presupuesto diario cada una). Pueden tener datos que la copia de Garmin no tiene. La línea de vida se basa en `activity_links`, no en `local_path`, así que no hace falta borrarlos. |
| `relink` como subcomando aparte, no dentro de `sync` (F-025) | Mismo criterio que `extract-originals`: es local y rara vez hace falta. Dentro de `sync` costaría repasar todas las exclusivas en cada arranque. |
| `relink` usa el detalle guardado además del resumen (F-025) | El resumen del listado no trae `device_name`; sin él, una actividad grabada con un Garmin y subida a Strava por otro camino solo se enlazaría con la regla estricta (±60 s y duración). |
| Comprobar el sha256 del zip antes de extraer (F-020) | Es la única copia de esos GPX: si el zip en disco no es el que se descargó, mejor avisar que registrar algo dudoso. |
| Carpeta `YYYY/MM` por fecha **local** | Decisión del usuario: coincide con cómo se recuerdan las actividades. |
| `activity_id` como `TEXT` | Válido para cualquier plataforma (Strava…). |
| Rutas relativas a `--data-dir` | Se puede mover la carpeta sin romper la BD. |
| `--dry-run` no registra en `sync_runs` | El encargo pedía las dos cosas (registrarlo y no escribir nada); prevalece "no escribir nada". `mode='dry-run'` queda reservado. |
| Subcomandos `login` y `api-key` separados | Ver el riesgo de relogin. Además, `api-key` valida la clave antes de guardarla. |
| Paquetes bajo `trail_harvest/` | Evita que `common` choque con otros paquetes si se instala con pip. |
| Cola de la más reciente a la más antigua | Lo reciente es lo que antes interesa ver. |
| Ritmo base rápido + factor adaptativo | El ritmo fijo y conservador de la primera versión (~70 actividades/h) era demasiado lento. Ver *Ritmo adaptativo*. |
| Strava: solo API, sin el ZIP de exportación | Decisión del usuario (F-013). El ZIP queda como complemento futuro (F-022). |
| Strava: duplicados de Garmin se enlazan, no se descargan | El valor está en lo que no está en Garmin. Ahorra 3 lecturas por actividad del presupuesto diario. |
| Strava: tabla `activity_links` (esquema v2) en vez de un estado nuevo | Cambiar el `CHECK` de `status` exige reconstruir la tabla en SQLite. Una tabla de enlaces sirve además para futuras fuentes (Polar, Runtastic: F-014). |
| Strava: `origin` como columna de `activities` | Saber de dónde viene cada actividad (Polar, app de Strava…) es justo lo que se busca en el histórico de Strava. `ALTER TABLE ADD COLUMN` es barato. |
| Strava: cursor `before` en vez de `page` | Con páginas, una actividad nueva desplaza todo y obliga a releer. Con el cursor, el listado es estable y reanudable. |
| Strava: esperar a la siguiente ventana en vez de backoff | Strava dice exactamente cuándo se reinicia el límite; esperar a ciegas desperdiciaría tiempo o chocaría otra vez. |
| Strava: orquestación copiada de Garmin | Extraer la base común (F-006) es más seguro con dos casos reales delante. Se hizo después, en su propia rama. |
| Salud: un fichero por día y solo el índice en la BD (F-048) | Uno por tipo y día serían miles al año, y `backup` hace un `fsync` por fichero. La BD la puede leer cualquier usuario del equipo; los ficheros, no. |
| Salud: lo vacío es definitivo; lo denegado, no (B-021) | Decisión del usuario: un error no es lo mismo que una respuesta vacía. Los días vacíos reales son anteriores al reloj (2015–2019), y repasarlos costaría miles de peticiones. Lo denegado (403) se pide después de lo pendiente, cuando ya se sabe si el tipo sigue denegado: si lo está, no cuesta nada. |
| Salud: no se cambia una respuesta por otra más pobre (F-048) | Garmin archiva las muestras de pulso a los ~5 meses y la misma petición pasa a dar solo el resumen. |
| Salud: un error 5xx de un tipo no para a los demás; 3 tipos seguidos, sí (B-011) | Cada tipo es un servicio distinto de Garmin y puede caer solo. Se trata igual que los demás errores por tipo, sin excluir ninguno (decisión del usuario). Varios seguidos sin respuesta entre medias indican que cae Garmin entero, y un límite afecta a todos: ahí se para. |
| Ajedrez en su propia tabla `chess_games` (v3), no en `activities` (F-009) | Una partida no se parece a una actividad (no tiene distancia ni ficheros por formato) y el listado ya la trae entera: no hace falta la cola `pending`/`done` ni `files`. Comparte `sync_runs` y `sync_state`. |
| `chess_games`: `ON CONFLICT DO NOTHING`, no `INSERT OR IGNORE` | `OR IGNORE` también descarta en silencio las filas que no cumplen un `CHECK`: un fallo al convertir `my_color`/`my_result` se perdería sin error. |
| Ficheros en bruto de ajedrez por mes UTC | Chess.com archiva por mes UTC; con el mismo corte, su respuesta mensual se guarda tal cual. Lichess acumula su NDJSON en el mismo layout (`merge_ndjson`). |
| Chess.com: mes del fichero = mes de **fin** (F-011) | Es el mes del archivo de Chess.com: un fichero = una respuesta, sin repartir partidas entre meses. La fecha de inicio sigue en `played_at_utc`. Corrige lo que decía F-009 (mes de la partida). |
| Chess.com: un mes se cierra 2 días después de terminar (F-011) | Chess.com refresca los datos cada 12–24 h: una partida de la última noche del mes puede publicarse ya en el mes siguiente. Coste: los dos primeros días de cada mes se pide uno más. |
| Chess.com: reescribir el fichero del mes solo si cambia (F-011) | Sin partidas nuevas no se toca el disco (ni la fecha de modificación que pueda vigilar la app lectora). |
| Chess.com: una respuesta peor no sustituye al fichero (B-017) | Se compara con las partidas del fichero, no con las de la BD: un fichero dañado o ausente sí se puede rehacer. Es un fallo (código 1) y no se mezclan respuestas, para que el fichero siga siendo la de Chess.com tal cual. |
| Chess.com: usuario guardado con `user`, como los tokens (F-011) | Mantiene el patrón de los demás recolectores y deja el `ExecStart` de systemd sin datos personales. |
| Chess.com: recuento con `/stats` solo como aviso | No está documentado. Con datos reales (2026-12-13) cuadra exactamente con las puntuables (742 de 743; la otra es amistosa), pero se actualiza con retraso: justo después de jugar puede no cuadrar. |
| `chess_games` sin hora de fin ni duración | Decisión del usuario (F-009): en partidas antiguas (o importadas) ese dato no existe y no se puede obtener. Lo que sí envíe la plataforma (`lastMoveAt` en Lichess, `end_time` en Chess.com) queda en `raw_json` y en el fichero en bruto: se podría añadir después con una migración, sin volver a pedir nada. |
| Lichess: cursor limitado por la partida en curso más antigua (F-010) | `since` filtra por inicio y solo salen las terminadas: sin el límite, una partida larga (correspondencia) que acaba después de otras más nuevas se perdería. Alternativa descartada: vigilar `/api/account/playing` (necesita token y devuelve como mucho 50). |
| Lichess: tandas de 300 con commit por tanda, sin *streaming* | Un corte no pierde lo ya traído y no hay que manejar un stream a medias. 300 partidas tardan unos segundos. |
| Lichess: comprobar el recuento solo como aviso | `count.all` no está documentado (¿importadas?, ¿abortadas?). Se ajustará con datos reales. |
| FICS: ficsgames.org como fuente principal, GameBot solo de respaldo (F-031, F-032) | La web da por año el PGN entero con tiempos por jugada (`%emt`): unas 15 peticiones para todo el histórico. GameBot no da tiempos, necesita varios comandos por partida y bloquea a quien va lento. Decisión del usuario (2026-12-14), consultado Ludens porque robots.txt cierra `/download/games` a los agentes. |
| FICS: pausas de 45–90 s entre años | La web es de voluntarios y limita sin publicarlo: 429 tras 11 descargas en ~5 min con pausas de 15–30 s (prueba real, 2026-12-14). La primera descarga sigue siendo de minutos. |
| FICS: el año en curso como mucho cada 12 h | El servicio corre en cada arranque: varios al día darían descargas repetidas del mismo año sin nada nuevo. |
| FICS: parada de la vuelta atrás por `finger` y `oldest` | La web no dice desde qué año hay partidas; pedir desde 1999 son ~28 peticiones, la mitad vacías. `oldest` evita además un `finger` (telnet) en cada arranque. Coste: amistosas anteriores a la primera puntuable no entrarían (`--full` las trae). |
| FICS: fichero por mes UTC de inicio y `merge_pgn` (sustituir por id) | Mismo layout que Lichess. El año de la web es el de fin (aplazadas), así que un fichero por año no daría la fecha. Sustituir permite completar después una partida traída sin tiempos (F-032). |
| FICS: GameBot solo trae novedades y solo si ya hay partidas (F-032) | Es un respaldo para no quedarse sin las partidas recientes mientras la web cae; el histórico entero por GameBot serían horas y sin tiempos. Una partida a la vez, 3–8 s entre ellas, como mucho 100 por ejecución. No ante un 429: la web responde, solo pide calma. |
| FICS: si la web da otra versión de una partida guardada, manda la guardada (B-022) | Una partida terminada no cambia, y así el fichero y la BD son iguales. Se avisa (F-058), sin contar como fallo. `_different` pasa a `merge_pgn` el PGN de la BD, así que también corrige un fichero que ya fuera distinto. `verify` lo comprueba (`chess.raw_differs`). |
| FICS: la partida de GameBot se sustituye entera por la de la web | Sin `%emt`, RD ni relojes, la de GameBot es un subconjunto; probado con datos reales (2026-12-14): mismas jugadas y cabecera. Excepción a «una partida terminada no cambia». |
| FICS: telnet en *block mode* | Separa la respuesta de cada comando de los mensajes sueltos sin silenciar canales ni heurísticas de prompt. |
| `chess_games.raw_path` (no estaba en el diseño inicial de F-009) | Como `activities.local_path`: la app sabe en qué fichero está cada partida sin recalcular la ruta. |
| Base común como clase `Collector` con ganchos (F-006) | Cada recolector redefine solo lo suyo (listado, descarga, textos); el ciclo de vida, la parada y el resumen están en un único sitio. El listado se queda en cada recolector porque su cursor es distinto (offset, `before`, timestamp) y los de ajedrez no tienen cola en dos fases. |
| Strava: un único fichero de tokens con el Client Secret | El secreto hace falta en cada renovación. Un fichero 0600 es lo mismo que la clave de Garmin. |

## 8. Tests

```bash
.venv/bin/python -m pytest          # solo las pruebas, sin red
scripts/check.sh                    # linter, tipos y pruebas a la vez (~25 s)
scripts/check.sh --clean            # lo mismo, instalando antes en un entorno nuevo (usa PyPI)
```

Piezas de `tests/conftest.py`:

- `FakeSource`: imita `GarminSource`. Inyecta errores por llamada
  (`list_errors`, `download_errors[(id, fmt)]`, `unavailable`), permite
  otro original por actividad (`originals[id]`, con `zip_of` y `gpx_bytes`)
  y registra todas las peticiones en `calls`.
- `FakeSleep` y `FakeClock`: registran las pausas sin esperar.
- `sync(source, **opciones)`: ejecuta `run_sync` con todo lo anterior.
- `isolated_home` (autouse): `HOME` temporal y variables `GARMIN_*`, `STRAVA_*`, `LICHESS_API_TOKEN`, `CHESSCOM_USERNAME` y `FICS_USERNAME` borradas,
  para que ningún test lea ni escriba la clave o los tokens reales.
- `FakeHTTP` (en `test_personal_api.py`): sesión `requests` falsa con rutas
  y emisión de JWT.
- `tests/strava_fakes.py`: `FakeStrava` (listado por cursor, errores por
  clave `"detail:<id>"`, `"laps:<id>"`…, actividades sin streams),
  `add_garmin()` para sembrar actividades de Garmin (por defecto `done` con
  su original en `files`; `status`, `original` y `attempts` para los casos
  de B-009) y `run_strava()`.

| Fichero | Cubre |
|---|---|
| `test_dry_run.py` | Dry-run: no crea ni modifica ningún fichero y solo hace llamadas de listado. |
| `test_incremental.py` | Ventana de solape y subidas tardías (B-014), `--full`, reanudación por offset, `--since/--until`, `--limit 0`. |
| `test_resume.py` | Fallo de una actividad y reintento, Ctrl+C a mitad de actividad, reutilización de ficheros, máximo de intentos. |
| `test_backoff.py` | Backoff ante 429, `Retry-After`, parada con código 75, jitter en cada petición, pausas de lote. |
| `test_adaptive_pace.py` | Frenar al primer 429, ritmo recordado entre ejecuciones, recuperación tras una racha (también repartida entre ejecuciones), enfriamientos, tope del factor, dry-run sin escrituras. |
| `test_download.py` | Layout, fecha local, formatos `unavailable`, zip con varios ficheros, zip corrupto. F-020: zip con un único GPX (`original_gpx`) o TCX (`original_tcx`, extensión en mayúsculas), `original.gpx` y `activity.gpx` juntos sin pisarse, zip con otro fichero o con GPX y FIT (solo zip), GPX y TCX sueltos sin zip (con BOM), reutilización del GPX suelto al reintentar, otro XML (página de error) sigue siendo error. |
| `test_extract_originals.py` | `extract-originals` (F-020) sobre actividades descargadas como antes de F-020: candidatas, extracción y registro sin tocar el resto de `files` ni la actividad, segunda ejecución sin cambios, dry-run sin escrituras, corte entre escribir y registrar, fichero a medias, zip que falta o con otro hash, FIT sin registrar, solo `done`, lock compartido con `sync`, CLI (log y códigos 0/2/4). |
| `test_client.py` | Traducción de excepciones de `garminconnect` y adaptador. |
| `test_personal_api.py` | Clave, caché del token, renovación, 401/403/429/5xx, sync completo sobre la Personal API, subcomando `api-key`. |
| `test_differences.py` | F-058: qué se compara, Chess.com, FICS, Lichess, Garmin y Strava, un solo aviso por diferencia, reintento si no llega. |
| `test_overlap.py` | Ventana de solape (B-014): desde la primera conocida, sin fecha y con fecha futura. |
| `test_common.py` | Migraciones, BD de solo lectura, escritura atómica, lock, redacción; cuatro procesos que crean o migran la BD a la vez y migración fallida (B-023). |
| `test_garmin_health.py` | Qué cuenta como dato, reparto por días, rangos, repetición de los recientes, `--recheck`, respuestas más pobres, errores por tipo, cortes, permisos, `verify`/`backup`/`status`; tipo denegado que se recupera al volver el acceso (B-021). |
| `test_chess_schema.py` | Migración v2→v3 conservando datos, inserción idempotente por `(source, game_id)`, mismo id en dos plataformas, campos nulos, `CHECK` que sí fallan, utilidades de `common/chess.py`, `merge_ndjson` sin duplicados ni temporales. |
| `test_lichess.py` | Con `FakeLichess` (`tests/lichess_fakes.py`): primera sync (filas, NDJSON por mes, cursor, `sync_runs`), incremental sin reescribir, corte en la 2.ª tanda y reanudación, partida por correspondencia en curso que fija el cursor y entra al terminar, `--limit`, `--full` sin duplicar, dry-run sin escrituras, aviso de recuento, `--user` sin token, 401 y 429, línea ilegible. Conversión (sin PGN, abortada, contra el ordenador, cuenta ajena). Token (prioridades, 0600, validar antes de guardar), CLI sin argumento de token, redacción `lip_`, cliente HTTP (parámetros, cabeceras, errores, usuario no válido). |
| `test_chesscom.py` | Con `FakeChesscom` (`tests/chesscom_fakes.py`): utilidades de meses, primera sync con el mes abierto que fija el cursor, reescritura solo si cambia, cambio de mes y cierre a los 2 días, partida *daily* en el mes de fin, ids `live`/`daily` sin colisión, `--full`, dry-run sin escrituras, recuento (y fallo de `/stats`), usuario inexistente y 429, mes ilegible que fija el cursor, respuesta ilegible, vacía o incompleta que no sustituye al fichero (B-017). Conversión (alternativas de fecha y resultado), prioridad del usuario, subcomando `user`, `sync` sin usuario, cliente HTTP (URLs y errores). |
| `test_fics.py` | Con `FakeFics` y `FakeTelnetServer` (`tests/fics_fakes.py`): hora del servidor a UTC (EDT/EST/Pacífico y el día del cambio), ritmo por `TimeControl`, `%emt`, `year_settled`, `merge_pgn` (sustituir, ordenar, no reescribir). Primera sync que para por `finger` (filas, PGN sin CRLF, partida del 31/12 en el mes siguiente, estado), 12 h del año abierto, cambio de año, sin `finger` hasta el primer año una sola vez, `--full`, dry-run sin escrituras, aviso de recuento sin bughouse, usuario inexistente, 503 y 429 con lo anterior guardado, partida ilegible que deja el año abierto. Conversión (variantes, Elo 0, cuenta ajena), usuario (prioridades, 0600, `user` con `finger`), telnet (block mode con mensajes sueltos, prefijos, silencio, conexión rechazada) y web (cookie, renovación, zip, 404, 429 con `Retry-After`, red); otra versión de una partida guardada (B-022). |
| `test_fics_gamebot.py` | F-032 con `FakeGameBotServer` (transcripciones como las reales, por trozos) y `FakeFics.gamebot`: inicio con zona → UTC y vuelta a la hora del servidor, `parse_history`/`parse_moves`, PGN igual que el de la web, paginación hasta la primera conocida (comandos exactos), límite y fin del historial, jugadores o jugadas que no cuadran, aviso de GameBot. Sync: respaldo con la web caída (código 75, filas `via='gamebot'`, fichero) y sustitución cuando vuelve; sin respaldo sin partidas, en dry-run o ante un 429; corte a mitad. |
| `test_consolidate.py` | `add_tags` (solo añade, no sobrescribe, escapa, PGN sin cabecera), `chess.pgn` (orden por UTC, etiquetas por plataforma, CRLF de FICS, Chess960 intacta, partidas sin PGN), `consolidate` (no toca la BD ni lo descargado, no reescribe sin cambios, `--full`, `--dry-run` sin escribir ni log, sin BD, sin partidas, `consolidate_dir` del fichero), B-010 (BD vacía, de esquema v2 o sin partidas no sustituyen un `chess.pgn` válido ni con `--full`; menos partidas solo con `--allow-shrink`; negativa en dry-run; fichero ajeno contado por `Event`; fichero vaciado se regenera; BD corrupta sin traceback; sustitución sin cambiar el número) y `resolve_dir` (por defecto, relativo, absoluto, rechaza la carpeta de datos y los directorios de `sync`). |
| `test_backup.py` | `backup` (F-041) sobre una carpeta de datos sintética: instantánea y espejo (comprobados con `sha256sum -c`), BD autónoma y válida, permisos 0600/0700, sin secretos de `~/.config` ni `consolidate/`/`.bak`/locks; segunda ejecución sin copias; fichero cambiado a `versions/`; original dañado que no pisa la copia buena (código 1); fichero borrado que se conserva; destino obligatorio, dentro de los datos (código 2) o desde `backup_dir`; avisos de disco; dry-run sin escrituras; lock del destino (4); Ctrl+C, sin espacio y disco lleno sin instantáneas a medias; BD que cambia durante la copia (se repite con bloqueos); escritor activo; restauración en un temporal y `consolidate`; fichero citado por la BD que falta (B-016), sync que escribe durante la copia (B-015); fichero ilegible (B-019), disco lleno al sustituir (B-020). |
| `test_damaged_chess.py` | B-024, en `backup` y en `s3`: fichero de ajedrez vacío, con una partida menos, ilegible o cortado, de las tres fuentes; dañado ya en la copia o nunca copiado; partida que llega durante la copia; GameBot. |
| `test_verify.py` | `verify` (F-040) sobre una carpeta sintética sana (Garmin con original, exclusiva y enlazada de Strava, una partida por fuente, `chess.pgn` al día): sin hallazgos salvo los esperados; árbol idéntico después (contenido y fechas: ni `-wal`/`-shm`, ni log, ni lock), también con un `-wal` vacío olvidado; cada comprobación provocada (sha256 con el mismo tamaño y `--quick`, truncado, borrado, carpeta, sin original y enlace que hoy no se crearía, errores agotados y `--strict`, exclusiva sin detalle o sin carpeta, enlaces múltiples y compartidos, huérfanos/temporales/carpetas vacías, partida que falta en su fichero y al revés, fichero en bruto que falta o ilegible, sin PGN y `chess.pgn` con otro número o desactualizado, esquema más nuevo y más antiguo, clave ajena rota, no es una BD); lock tomado (con y sin `/proc/locks`); JSON estable; `--source`; `--report` y su negativa dentro de los datos; resumen con ejemplos y `-v`; partida de FICS distinta en el fichero (B-022). |
| `test_status.py` | `status` (F-043) sobre la carpeta sintética de `test_verify.py` con ejecuciones en `sync_runs`: recuentos por fuente (enlazadas, también las que tienen ficheros), última, última correcta, sin terminar, en curso (lock tomado), dry-run que no cuenta; sync de hace más de 7 días y ninguna correcta; errores agotados, GameBot y sin PGN; `chess.pgn` al día, desactualizado o sin generar; backup sin configurar, no accesible, vacío, antiguo, con errores, temporal ignorado y manifiesto ilegible; árbol idéntico después; esquema antiguo y más nuevo; `--source`; sin BD (2); código 0 aunque haya atención; JSON estable. |
| `test_sync_all.py` | `config.toml` (sin fichero, fichero por defecto y explícito, TOML roto, cada error de validación, `options_to_argv`), que las opciones generadas valen para los parsers reales, y `sync --all` con recolectores falsos: orden y argumentos, fuentes con nombre y precedencia de `--max-cooldowns`/`--dry-run`/`-v`, fallos que no paran a los demás y primer código, error inesperado, Ctrl+C que para las siguientes, opciones inválidas detectadas antes de lanzar nada, log propio (no en dry-run). |
| `test_notify.py` | Cuándo se avisa, mensaje, fallos que no cambian el código ni muestran el token, un canal que falla sin parar al otro, SSL y STARTTLS, `notify telegram/email/test`, `[notify]`; fallos de `s3` (F-053). |
| `test_summary.py` | Lo nuevo y los totales por fuente, la puntuación según la plataforma, el mensaje con y sin `summary` y que un fallo del resumen no afecte a la notificación. |
| `test_silent_failures.py` | Avisos de `consolidate` y de la configuración no válida, y recordatorio de `verify` (F-054) |
| `test_s3.py` | Con `FakeStore`: primera subida, segunda sin cambios, solo lo cambiado y sin borrar, objetos que faltan o truncados, original dañado, cortes y reanudación, BD no válida, índice ilegible, BD con menos datos y `--allow-shrink` (B-013), dry-run, lock, carpeta de datos intacta, `[s3]`; `BotoStore` con `Stubber` (se salta sin boto3); fichero citado que falta (B-016), sync durante la réplica (B-015); fichero ilegible al planificar o al subir (B-019). |
| `test_runner.py` | `common/runner.py` con un recolector mínimo sin cola: `sync_runs` y estado, dry-run sin escrituras, clasificación de cada tipo de parada, lock propio, `parse_formats`. |
| `test_cli.py` | Valores por defecto, validación y que no exista ningún argumento de credenciales. |
| `test_strava_sync.py` | Strava de principio a fin con `FakeStrava`: primera sincronización y layout, duplicados por `external_id` y por hora, parada incremental, dry-run sin escrituras, `--full` reanudable por cursor, `--since/--until`, actividad manual sin streams, límite diario, 429, reanudación con ficheros ya escritos, `--formats`, locks separados, enlace al recomprobar. B-009: Garmin en error, pendiente o sin original no cuenta como duplicado (ni por `external_id`, sin pasar a buscar por hora); en la recomprobación, se descarga si Garmin aún no tiene el original. B-008: `sport_family` con los tipos reales; en la ventana ampliada no enlaza otro deporte (fuerza → ciclismo), ni con varios candidatos (calentamiento y carrera), ni un tipo sin familia; el mismo segundo sigue enlazando. |
| `test_strava_relink.py` | `relink` (F-025): enlaza las exclusivas descargadas que Garmin trajo después conservando ficheros, carpeta y estado; segunda ejecución sin cambios; dry-run sin escrituras; `device_name` del detalle guardado amplía la ventana (y sin él, la regla estricta); detalle ilegible; `external_id`; solo `done` sin enlazar; lock de Strava (no el de Garmin); CLI (log y códigos 0/2/4). B-009: enlaza cuando llega el original de Garmin. |
| `test_strava_client.py` | Tokens (reutilizar, renovar y guardar el refresh token rotado, 400 → `auth`), URL de autorización, `state`, permisos, servidor local de callback, cliente HTTP (cursor, 401, 404, ids no numéricos), `RateBudget` (espera de ventana, límite diario, cambio de día, 429), modelos, GPX, migración v1→v2, redacción y CLI. |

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

### Añadir un recolector

Strava es el ejemplo a seguir para actividades (con cola de descarga);
Lichess y Chess.com, para fuentes cuyo listado ya trae el dato entero (ajedrez):

1. `trail_harvest/collectors/<nombre>/` con su `__main__.py` y su `cli.py`
   (`python -m trail_harvest.collectors.<nombre>`), y su script en
   `pyproject.toml`.
2. `SOURCE = "<nombre>"`. Usa la **misma BD** (todas las tablas tienen
   `source`) y su carpeta `<data-dir>/<nombre>/…`. Un lock propio
   (`.lock-<nombre>`) y su log (`setup_logging(name=...)`).
3. Reutiliza `common/`:
   - `db` (`ActivityRecord`, `insert_pending`, `queue`, `mark_done`…);
   - `pacing` (sus errores heredan de `TransientError` con `category`);
   - `fsutil`, `logging_setup`.
4. Un protocolo de fuente propio, igual que `GarminSource`, para testear con
   un cliente falso.
5. En `sync.py`, una subclase de `runner.Collector` y un `run_sync()` que
   llame a `runner.run()`. Lo común (lock, migraciones, `sync_runs`, ritmo
   persistido, dry-run, parada, códigos de salida, resumen) ya está hecho.
   - Obligatorio: `source`, `service`, `auth_error`, `source_error`,
     `new_result`, `auth_message`, `dry_listing`, `listing_phase`,
     `download`, `report_dry_run` y `per_item_estimate`.
   - Opcional: `lock_filename`, `extra_policies` (p. ej. `daily_limit`),
     `before_item`/`after_done` (Strava), `summary_counts`, `estimate_hint`.
   - **Sin cola en dos fases** (el listado ya trae el dato entero, como en
     ajedrez): todo en `listing_phase`, y `download_phase` y `remaining`
     redefinidos. `tests/test_runner.py` tiene un ejemplo mínimo y
     `collectors/lichess/sync.py`, uno real.
   - Su `SyncResult` hereda de `runner.RunResult`.
6. Si añade tablas o columnas, sigue el procedimiento de cambio de esquema.

## 10. Entorno de desarrollo

```bash
python3 -m venv .venv && .venv/bin/pip install -c constraints.txt -e '.[dev]'
# Sin python3-venv (Debian): venv sin pip + pip del sistema
python3 -m venv --without-pip .venv && pip --python .venv/bin/python install -c constraints.txt -e '.[dev]'
```

En VS Code, selecciona `.venv/bin/python` como intérprete. Si no, el
editor marca `garminconnect` como no instalado.
| Timer de systemd de usuario en vez de cron | El PC no está encendido a horas fijas: con cron se perdían ejecuciones. `OnStartupSec=5min` da una por arranque, con la red ya levantada (F-023). `OnCalendar` a las 13:00 cubre el equipo que pasa días encendido; repetir el mismo día casi no pide nada. |
| Las unidades de `deploy/systemd/` son ejemplos: se copian, no se enlazan | Decisión del usuario (2026-12-29): con enlaces, un `git pull` o un cambio de rama alteraba el servicio en uso. A cambio, las mejoras de los ejemplos hay que pasarlas a mano a las copias. |
| Garmin y Strava en un solo servicio, en ese orden | Strava enlaza lo que Garmin acaba de traer en vez de descargarlo. El prefijo `-` evitaba que un fallo de Garmin impidiera Strava (desde F-026 lo hace `sync --all`). |
| Lichess en el mismo servicio, al final (F-010) | No depende de Garmin ni de Strava. Sin partidas nuevas es una tanda de ~1 s. Usa el token guardado para saber la cuenta, así que el `ExecStart` no lleva `--user`. |
| Chess.com en el mismo servicio, después de Lichess (F-011) | Tampoco depende de nadie. Sin partidas nuevas son 4 peticiones (~3 s). Usa el usuario guardado con `user`: el `ExecStart` no lleva datos personales. |
| FICS en `sync --all`, el último (F-031) | No depende de nadie. Casi siempre no pide nada (12 h) o un año (portada + descarga + `finger`). Va el último porque, si la web limita, puede esperar hasta 4 × 5 min antes de rendirse. |
| `sync --all` en el mismo proceso, llamando al `main()` de cada CLI (F-026) | Reutiliza tal cual la validación, los mensajes y los códigos de cada recolector, sin otra capa de opciones. Cada uno reconfigura el logging, así que el orquestador recupera el suyo (`all-*.log`) entre fuentes. Alternativa descartada: subprocesos (más lento y más difícil de testear, sin ventaja: los locks y las BD ya son por recolector). |
| Fichero de configuración sin cuentas ni secretos (F-026) | Las cuentas salen del token o usuario guardado de cada recolector (F-010, F-011): un solo sitio para cada dato. Los secretos siguen en sus ficheros 0600. Varias cuentas: F-027. |
| Opciones del fichero = opciones del `sync` (`min_delay` → `--min-delay`) | Nada nuevo que aprender ni que mantener: el fichero admite lo que admite cada CLI, y el parser del recolector es quien lo valida, antes de lanzar ninguna fuente. |
| Servicio de systemd: un solo `sync --all`, sin `-` (F-026) | Decisión del usuario (opción B): si una fuente falla, el servicio queda `failed` y se ve en `systemctl --user --failed`. `sync --all` sigue con las demás, así que no se pierde nada; devuelve el código de la primera que falló. Coste: un corte de red puntual también lo marca `failed` hasta el siguiente arranque. |
| Consolidación aparte de `sync`, en `<data-dir>/consolidate/` (F-036) | Decisión del usuario: lo descargado queda tal como lo dan los proveedores y lo derivado se puede borrar y regenerar sin pedirles nada; solo hay que respaldar lo descargado. Dentro de `data_dir` (configurable con `consolidate_dir`); nunca en la carpeta de datos ni en los directorios de `sync`. |
| `consolidate`: nunca menos partidas sin `--allow-shrink` (B-010) | `sync` no borra partidas: una BD que da menos (vacía, restaurada de una copia antigua, de otro esquema o equivocada) es una anomalía, y sustituir el fichero perdería la única salida buena. Se cuenta en el fichero (`PlatformGameId`, o `Event` si es ajeno), sin manifiesto ni estado aparte. Cualquier reducción, no un umbral: no hay reducciones legítimas en el uso normal. Un flag propio y no `--full`, que sigue significando «reescribir aunque no cambie». |
| `consolidate`: por defecto solo lo que cambia; `--full` todo (F-036) | Decisión del usuario. En el PGN único (F-035), «lo que cambia» se decide comparando el contenido generado con el fichero: generar 2.780 partidas cuesta menos de un segundo, no necesita guardar estado (la consolidación no escribe en la BD) y también detecta cambios en las reglas de generación. |
| PGN único con las partidas intactas; solo se añaden etiquetas (F-035) | Decisión del usuario: un único fichero (~6 MB, 2.780 partidas a 2026-12-14). Las etiquetas originales no se sobrescriben (p. ej. `Date`/`Time` de FICS en hora del servidor); se añaden `Platform`/`PlatformGameId` para filtrar y enlazar con la BD, y `UTCDate`/`UTCTime` donde falten. Chess960 dentro, tal cual: comprobado con python-chess que se leen enteras. |
| `consolidate` en el servicio con `ExecStopPost` (F-036) | Un segundo `ExecStart` no se ejecuta si `sync --all` falla, y suele fallar por una sola fuente (red, límite); lo que ya está en la BD sigue valiendo. |
| Notificar al final y solo con novedades o fallos (F-050) | Decisión del usuario: hay dos o más sync al día y casi todas sin nada nuevo. Las novedades son las descargadas; un lock ocupado no es un fallo. |
| Notificaciones: credenciales con un subcomando, no en `config.toml` (F-050) | Mismo patrón que los recolectores: `config.toml` no lleva secretos. |
| Resumen: totales y variación, no una línea por partida o actividad (F-052) | Decisión del usuario: ocupa lo mismo con 3 partidas que con 300 y no enseña nombres ni lugares. Sin datos de salud, por privacidad. Desactivado por defecto. |
| `s3` avisa solo si falla, con los errores del log (F-053) | Decisión del usuario: si va bien no aporta nada. `ErrorCollector` recoge lo que ya se anota, así que cualquier fallo, también uno nuevo, lleva su motivo. |
| La carpeta de datos se crea con `0700`; si existe, no se toca (F-055) | Cerrar la raíz protege todo lo de dentro sin cambiar miles de ficheros. Una carpeta que ya existe puede estar compartida a propósito: `verify` avisa y da el comando. Todo lo que puede crearla (log, lock, BD) pasa por `make_private_dir`. |
| `consolidate` y la configuración no válida también avisan; que se ejecute, no (F-054) | Decisión del usuario: trail-harvest avisa de lo que hace él; vigilar que se lance, o que el propio aviso funcione, es de quien administra el equipo. Con `config.toml` ilegible se usan los canales con credenciales, y solo avisa `sync --all`, para no repetirlo en cada paso de la cadena. |
| `verify` no se lanza solo: el aviso lo recuerda a los 30 días (F-054) | Decisión del usuario. Se añade a un aviso que ya sale, no lo provoca. La fecha va en `~/.local/state`, porque `verify` no escribe en los datos ni en `~/.config`; solo cuenta una comprobación de todo, con o sin problemas. |
| Cambios en el bucket: por el ETag del listado, un aviso por cambio (F-056) | El listado ya se pide, así que no cuesta nada. Pedir el sha256 de cada objeto (`HEAD`) aportaba poco más por ~8.500 peticiones. Si no se puede reponer, el índice guarda `notified` con el ETag avisado; se compara también con el fichero local (MD5), por si se subió y no dio tiempo a anotarlo. Los logs crecen siempre: no avisan (decisión del usuario). |
| `s3 --verify` va en `s3`, no en `verify` (F-056) | `verify` solo mira lo local: sin red, credenciales ni `boto3`. Se lanza a mano, y el aviso lo recuerda a los 180 días (decisión del usuario). |
| Versiones exactas en `constraints.txt`, no en `pyproject.toml` (F-057) | `pyproject.toml` dice qué es compatible; `constraints.txt`, qué se ha probado. Un solo fichero vale para todos los extras. `scripts/check.sh --clean` falla si se instala algo que no está fijado. |
| Comprobación local con `scripts/check.sh` (F-057) | GitHub es una copia (F-042): se comprueba aquí antes de fusionar. Reglas en `pyproject.toml`: Ruff sin formato ni longitud de línea, y mypy estricto en `trail_harvest/`. |
| Resumen: comparar los identificadores de antes y después (F-052) | Las fechas de descarga cambian con `--full`; los identificadores, no. |
| Datos distintos: aviso aparte, una vez por diferencia (F-058) | Decisión del usuario. Se anota en `sync_state`, sin migración, y se marca solo si el aviso ha salido por algún canal. Sin nombres ni apertura, que cambian de forma normal. Comprobado con el histórico real de Chess.com y Lichess (2026-12-31): 1.664 partidas, ninguna diferencia. |
| Garmin y Strava: cada fuente se compara solo consigo misma (F-058) | Decisión del usuario: `sync` guarda lo de cada fuente y el enlace no cambia ninguna; el nombre y el deporte se actualizan (los corrige su dueño en la web, que es el original), y las medidas se conservan con aviso, por si es un error de la web; decidir qué dato es más fiable es cosa de la consolidación (F-034). Se comparan las conocidas que devuelve el listado (`ListingResult.known`), sin peticiones de más. Comprobado con el histórico real (2026-12-31): 870 de Garmin y 1.202 de Strava, ninguna diferencia. |
| Chess.com: el fichero del mes lleva la versión guardada de una partida que cambia (F-058) | Si no, el fichero y la BD dirían cosas distintas, como en FICS (B-022). Solo entonces deja de ser la respuesta tal cual. |
| Resumen: puntuación final según la plataforma (F-052) | `my_rating` es la de después de la partida en Chess.com y la de antes en Lichess (se suma `ratingDiff`) y FICS (no da la final: se omite). |
| `s3`: lee la carpeta de datos, no el destino de `backup` (F-051) | Decisión del usuario: el USB no siempre está conectado. Incluye también lo consolidado. |
| `s3`: índice propio en el bucket (F-051) | El `ETag` no siempre es el MD5 y pedir el sha256 de cada objeto serían miles de peticiones. El listado confirma que lo indexado sigue ahí con su tamaño. |
| `s3`: unidad de systemd aparte, con `OnSuccess`/`OnFailure` (F-051) | Un `ExecStopPost` tiene un límite de 90 s (la primera subida puede durar más) y no se ejecutaría si falla `consolidate`. |
| `s3`: sin claves ni role en `config.toml`, solo `profile` (F-051) | Un perfil de `~/.aws` ya cubre *access key* y *role*, y renueva las credenciales temporales. |
| `s3`: nunca una BD con menos datos sin `--allow-shrink` (B-013) | Mismo criterio que `consolidate` (B-010). Se compara por tabla y fuente, para que lo nuevo de una no tape lo perdido de otra. No cuentan `files` (baja al volver a descargar), `sync_runs` ni `sync_state`; una tabla nueva queda protegida por defecto. Tampoco se sustituyen ficheros: si faltan datos en la BD, pueden faltar también en ellos. Sin recuentos en el índice se leen de la BD del bucket. |
| Crear o migrar la BD: `BEGIN IMMEDIATE` y releer la versión dentro (B-023) | Cada recolector tiene su lock, así que dos distintos pueden llegar a la vez a una BD nueva o antigua. Las sentencias van una a una porque `executescript` hace un `COMMIT` antes de empezar. El paso a WAL no respeta el tiempo de espera de SQLite: se reintenta. |
| `s3`: no gestiona el bucket (B-013) | Decisión del usuario: versionado, ciclo de vida y clase de almacenamiento son de quien lo administra. |
| Las copias: primero la BD y después los ficheros (B-015) | `sync` no comparte lock con ellas. Así un fichero que llega a mitad puede sobrar en la copia, pero la BD copiada no cita ninguno que falte. |
| Las copias avisan de lo que falta en los datos, y siguen (B-016) | Se compara el disco con `files`, `health_files` y el `raw_path` de ajedrez (`cited_files`). Código 1, pero la BD y lo demás se copian: parar dejaría sin copia todo lo nuevo. Se nombran 3 como mucho, para que el aviso de Telegram se pueda leer. |
| Un fichero ilegible tampoco para las copias (B-019) | Decisión del usuario, igual que B-016: la BD se sube aunque lo cite. Antes, un error de lectura al hacer el plan detenía la copia entera, y un solo fichero dañado dejaba sin copia todo lo nuevo. |
| Las copias no sustituyen un fichero de ajedrez al que le faltan partidas de la BD (B-024) | Cambia con cada partida, así que no tiene un sha256 fijo con el que compararlo. `sync` escribe el fichero antes que la BD, y las copias leen la BD antes que los ficheros: a uno sano nunca le falta ninguna. De FICS se compara también el PGN, porque uno cortado conserva su identificador; las de GameBot no, porque la web las sustituye. Se avisa en cada copia hasta que se arregle, como en B-016. |
| `backup`: la versión anterior se copia a `versions/`, no se mueve (B-020) | Con mover, un disco lleno al escribir la nueva dejaba el espejo sin el fichero. No se usa un enlace duro: un USB en FAT o exFAT no los admite. |
| `backup`: BD y originales siempre, no solo la BD (F-041) | Decisión del usuario: el objetivo es conservar lo que hay en las fuentes, y una copia solo de la BD no sirve si muere el disco. Con los datos reales el espejo incremental cuesta ~1–3 s (4.304 ficheros, 335 MB); si el volumen creciera, cabría `--db-only`. |
| `backup`: destino obligatorio y aviso de mismo disco físico (F-041) | Decisión del usuario: sin destino por defecto no se crea por error una «copia» en el mismo disco. El aviso mira el disco físico (por `/sys/dev/block`, atravesando LVM, cifrado y particiones), no el sistema de ficheros: en el equipo real `/`, `/home` y `/tmp` son volúmenes LVM distintos del mismo NVMe. |
| `backup`: espejo de ficheros planos + `SHA256SUMS`, sin tar ni formato propio (F-041) | Pensado para leerse dentro de 20 años: se restaura con `cp` y se comprueba con `sha256sum -c`, sin trail-harvest. |
| `backup`: nunca borra en el destino; lo cambiado va a `versions/` (F-041) | Un borrado o una corrupción en los datos no deben propagarse a la copia. Un original registrado cuyo sha256 ya no coincide no se copia (código 1). Los logs solo crecen: se sustituyen sin versión. |
| `backup`: no escribe en la carpeta de datos ni en la BD (F-041) | Salvo su log, como los demás comandos. El lock va en el destino (evita dos backups al mismo destino). La fecha del último backup se lee del manifiesto, no de la BD (`sync_runs.mode` no admitiría otro valor sin reconstruir la tabla). |
| `backup`: instantánea con `immutable` si no hay `-wal`, y si no con bloqueos (F-041) | Con `mode=ro` normal SQLite crea `-wal`/`-shm` junto a la BD (visto en la auditoría). Sin `-wal` no hay escritor; si al terminar sigue sin `-wal` y la BD no cambió (tamaño y fecha), la copia es coherente. Si no, se repite con `mode=ro`, que sí es coherente con un escritor activo. |
| `verify`: solo informa, nunca repara (F-040) | Requisito de la revisión: nada de reparaciones destructivas automáticas. Cada hallazgo dice qué hacer (otra sync, `relink`, `consolidate`, restaurar del backup). |
| `verify`: sha256 por defecto; `--quick` lo omite (F-040) | Decisión del usuario: la verificación de verdad es la que lee los datos; con los datos reales son ~330 MB en segundos. `--full` es otra cosa (el `integrity_check` completo de la BD). |
| `verify`: niveles `error`/`warning`/`info`/`expected` y `--strict` (F-040) | Lo esperado (formatos que el proveedor no ofrece, duplicados enlazados sin ficheros) se cuenta para que se vea que se ha revisado, pero no ensucia el resumen ni el código de salida. Un aviso no es un fallo salvo que se pida (`--strict`, p. ej. en un timer). |
| `verify`: locks por `/proc/locks` (F-040) | Un `flock` de prueba, aunque compartido y breve, podría coincidir con una sync que arranca y hacerla salir con código 4. `/proc/locks` lo dice sin tocar el fichero; el `flock` queda para sistemas sin él. |
| `verify`: BD `immutable` también con un `-wal` vacío y sin sync (F-040) | El `-wal` vacío que quedó de la auditoría (B-001) obligaría a `mode=ro`, que actualiza el `-shm`. Vacío y sin ningún lock tomado no hay nada que leer en él. Sin `-wal` siempre `immutable`: `mode=ro` lo crearía. |
| `verify`: `--report` no puede ir dentro de la carpeta de datos (F-040) | Así «solo lee» es comprobable: el árbol de datos queda idéntico byte a byte. |
| `status`: código 0 siempre que pueda informar (F-043) | Decisión del usuario: `status` informa, no comprueba. Los fallos de sync ya los marca systemd y la integridad la vigila `verify --strict`; mezclar las dos cosas haría que un USB desenchufado o un `chess.pgn` sin regenerar parecieran un fallo. |
| `status`: rápido, sin sha256 ni recorrer el contenido (F-043) | Solo `stat` de los ficheros y consultas agregadas: 0,3 s con los datos reales. Lo costoso es `verify`. El `chess.pgn` sí se genera en memoria para compararlo (menos de un segundo). |
| `status`: un destino de backup no accesible no requiere atención (F-043) | El destino normal es un USB que no siempre está enchufado. Sí lo requieren no tener `backup_dir`, no tener ninguna copia, o que la última tenga más de 30 días o errores. |
| *Linger* activado | Sin él, el gestor de usuario (y los 5 minutos) empiezan al iniciar sesión, no al encender. |

## 11. Pendiente e ideas

El registro está en tres ficheros (F-045), cada uno con su versión `-en`:

- [ROADMAP.md](../ROADMAP.md): qué hace la aplicación y qué hará, por
  áreas, con el estado de cada capacidad y sus entradas.
- [TODO.md](../TODO.md): las entradas abiertas, por orden de prioridad, con
  su detalle. Las reglas de uso están al principio del fichero.
- [HISTORIAL.md](HISTORIAL.md): las entradas cerradas, en el orden en que se
  cerraron.

Al trabajar en una entrada, usa una rama `feature/F-NNN-…` o `fix/B-NNN-…`.
Al cerrarla, anota la fecha, la rama y el commit, muévela al final de su
sección en el historial y actualiza su estado en el roadmap.
