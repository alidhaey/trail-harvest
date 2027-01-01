# Historial

Entradas cerradas de [TODO.md](../TODO.md): implementadas, divididas y
descartadas, con su fecha, rama y commit, y el motivo de las descartadas.
Qué hace hoy la aplicación, resumido: [ROADMAP.md](../ROADMAP.md).

- Están **en el orden en que se cerraron**, no por número.
- Se trasladaron tal cual desde `TODO.md` el 2026-12-23 (F-045); solo subió
  un nivel el encabezado de cada entrada. Desde entonces, cada entrada que se
  cierra se añade al final de su sección.
- Nada se borra ni se reescribe: una entrada cerrada no cambia de
  significado, y su número no se reutiliza. Si algo vuelve, es una entrada
  nueva con `Origen: F-…`.

## Funcionalidades e ideas

### F-001 · Recolector de actividades de Garmin Connect
- Estado: implementada · Creada: 2026-12-12 · Origen: encargo inicial
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `938fbed`

CLI `sync` con dry-run, `--limit`, `--since/--until`, `--full`, pausas,
lotes y formatos; login SSO + MFA; sync en dos fases con cola; backfill
reanudable; índice SQLite versionado; escritura atómica; lock; tests sin red.

### F-002 · Autenticación con la clave de la Personal API de Garmin
- Estado: implementada · Creada: 2026-12-12 · Origen: conversación
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `938fbed`

Subcomando `api-key`, token de 24 h en caché (0600), `--auth auto|api-key|login`.

### F-003 · Documentación por escenarios y de desarrollo
- Estado: implementada · Creada: 2026-12-12 · Origen: conversación
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `161a7c7`

README con la guía de uso por escenarios (primer uso, sincronización
completa, usos siguientes) y `docs/DESARROLLO.md`.

### F-004 · Ritmo adaptativo
- Estado: implementada · Creada: 2026-12-12 · Origen: conversación (sync completo lento)
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `017094b`

Ritmo base más rápido (~350–400 actividades/h frente a ~70), un factor que
se dobla ante un 429 y se recupera tras rachas sin bloqueos, enfriamientos y
persistencia del ritmo en `sync_state`.

### F-005 · Recoger más fuentes: Strava y partidas de ajedrez
- Estado: dividida → F-006, F-007, F-008, F-009, F-010, F-011, F-012, F-013, F-014, F-015
- Creada: 2026-12-12 · Origen: conversación
- Cerrada: 2026-12-12

Idea original: además de Garmin, recoger las actividades de Strava y todas
las partidas de Lichess, Chess.com y FICS.

### F-013 · Recolector de Strava (solo API)
- Estado: implementada · Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-12 · Rama: `feature/F-013-strava` · Commits: `cf9a50c`, `3962f0b`
- Se implementó sin esperar a F-006 (la orquestación se copió de Garmin y se
  unificará después) e incluye la parte Strava → Garmin de F-014.

Contexto: Strava se alimenta hoy de Garmin (duplicados). Antes se usaba
Polar, cuyas actividades llegaron a Strava a través de una app de terceros,
y puede haber actividades antiguas registradas directamente en Strava. El
valor está en **el histórico anterior a Garmin**.

Decisión: **solo API**, sin el ZIP de exportación de la cuenta.

Limitaciones (la suscripción no cambia nada): la API **no da el fichero
original**; da resumen, detalle, *streams* y vueltas. Se pierde lo exclusivo
del FIT (R-R/HRV, dinámica de carrera…). La "exportación original" de la web
usa la sesión del navegador: no usarla.

- [x] OAuth2: app en strava.com/settings/api (icono: `assets/icon.png`;
      Authorization Callback Domain: `localhost`; Client ID 106604) y subcomando `strava auth`
      (navegador, una vez). Refresh token con permisos 600; el token de
      acceso (6 h) se renueva solo.
- [x] Listado completo (200 por página), con cursor `before`.
- [x] Detectar duplicados **antes** de descargar: por `external_id` (las
      subidas desde Garmin suelen llevar su identificador) o por hora de
      inicio (±1 min) y duración (±5 %). Las de Garmin solo se enlazan.
- [x] Solo para las exclusivas: detalle, *streams* y vueltas (~3 peticiones
      cada una) → `summary.json`, `streams.json`, `laps.json`. Opcional:
      `activity.gpx` generado a partir de los *streams*.
- [x] Clasificar el origen probable (garmin / polar / runtastic / strava /
      manual) en la columna `activities.origin` (esquema v2).
- [x] Presupuesto: leer `X-ReadRateLimit-*`, esperar a la siguiente ventana
      de 15 min y parar con `daily_limit` (código 75) al agotar el día.
- [x] Recomprobar duplicados antes de descargar (Garmin puede
      traer la actividad después del listado).
- [x] Documentación por escenarios (README) y de desarrollo (DESARROLLO.md).
- [x] Primera autorización y sincronización reales: atleta 33652708; 1200
      actividades → 864 enlazadas con Garmin (544 por `external_id`, 320 por
      hora) y 336 exclusivas (2017–2019: Polar y alguna de Runtastic). Las
      reglas de duplicado se ajustaron con los casos reales (`3962f0b`).
- La ejecución automática pasa a F-023 (timer de systemd, no cron).
- Pendiente de datos (no de código): enlazar los 2 tramos de la multideporte
  del 2019-07-21 que se descargaron antes de la corrección (ver F-025).
  Hecho a mano el 2026-12-12.
- La sincronización completa terminó el 2026-12-12: 336/336 exclusivas
  descargadas en 1 h 37 min, sin fallos, dentro del presupuesto de un día.
- [x] Límites verificados en la página de la app (2026-12-12):
      generales 200 peticiones/15 min y 2.000/día; **lectura 100/15 min y
      1.000/día** (todo lo que hace el recolector son lecturas). El
      contador de 15 min se reinicia en los cuartos de hora en punto y el
      diario a medianoche UTC. Con ~3 lecturas por actividad exclusiva salen
      ≈ 30 actividades cada 15 min y ≈ 300 al día, menos las páginas del
      listado (200 actividades por página). Leer las cabeceras
      `X-ReadRateLimit-Limit/Usage` para frenar antes del 429.

### F-023 · Ejecución automática al arrancar (timer de systemd de usuario)
- Estado: implementada · Creada: 2026-12-12 · Origen: conversación (sustituye al cron)
- Cerrada: 2026-12-12 · Rama: `feature/F-023-arranque-systemd` · Commit: `7ec23c0`

El PC no está encendido a horas fijas: en vez de cron, ejecutar la
sincronización una vez, 5 minutos después de arrancar.
- [x] `deploy/systemd/trail-harvest.service` (oneshot): Garmin y después
      Strava (para que Strava encuentre lo que acaba de traer Garmin), sin
      `--limit` y con `--max-cooldowns 0`. Cada paso con prefijo `-` para que
      un fallo de uno no impida el otro.
- [x] `deploy/systemd/trail-harvest.timer` con `OnStartupSec=5min`.
- [x] Decidir *linger* (`loginctl enable-linger`): sin él cuenta desde el
      inicio de sesión; con él, desde el encendido. **Activado** (2026-12-12),
      porque se pidió «5 minutos después del encendido».
- [x] Instrucciones de instalación en el README (en lugar de los ejemplos de
      cron) y cómo ver el resultado (`journalctl --user -u trail-harvest`).
- [x] Instalado (enlaces en `~/.config/systemd/user/`) y probado a mano con
      `systemctl --user start`: Garmin y Strava terminan con código 0 sin
      terminal (2026-12-12).
- [x] Comprobar tras un arranque real que se ejecuta a los 5 minutos
      (`journalctl --user -u trail-harvest -b`): arranque a las 23:05:22,
      ejecución a las 23:11:00 (systemd agrupa los timers con hasta 1 min de
      margen); Garmin y Strava terminaron con código 0.
- [x] Quitar la línea de cron comentada de la crontab (2026-12-12).

### F-006 · Base común para varios recolectores
- Estado: implementada · Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-12 · Rama: `feature/F-006-base-comun` · Commit: `39f9c23`

Extraer a `common/` el "runner" compartido: lock, `sync_runs`,
clasificación de la parada, códigos de salida, resumen, `RetryingCaller` y
ritmo adaptativo. Cada recolector solo implementa su lógica (listado y
obtención de datos).
- [x] Garmin no cambia de comportamiento: sus tests son la red de seguridad.
- [x] `common/runner.py`: clase `Collector` con ganchos y `run()`; Garmin y
      Strava la usan. 117 tests sin cambios + 9 nuevos (`test_runner.py`).
- [x] Probar con datos reales (`--dry-run` de los dos, 2026-12-12): Garmin y
      Strava terminan con código 0, sin nada nuevo y sin escribir en la BD.
- Prerrequisito de F-010, F-011 y F-012. F-013 (Strava) se hizo antes con una copia
  de la orquestación de Garmin: F-006 las unifica.

### F-009 · Modelo de datos de partidas de ajedrez
- Estado: implementada · Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-13 · Rama: `feature/F-009-esquema-ajedrez` · Commit: `545a7a6`

- [x] Migración del esquema a la **v3** (la v2 ya la usa Strava) con la tabla `chess_games`:
      `source (lichess|chesscom|fics), game_id, account, played_at_utc,
      white, black, my_color, result, my_result (win|draw|loss),
      speed/time_control, rated, variant, eco, opening, my_rating,
      opp_rating, url, pgn, raw_json`, con PK `(source, game_id)`.
      Comparte `sync_runs` y `sync_state`.
- [x] Datos en bruto en disco, tal como llegan:
      `chess/<plataforma>/<usuario>/YYYY/MM.<ext>`.
- [x] Sincronización por cursor en `sync_state`, idempotente por
      `(source, game_id)`. No hace falta la cola en dos fases: el listado ya
      trae la partida entera.
- [x] Documentar `chess_games` en el contrato de datos del README.
- Hecho en F-009: migración v3, `db.ChessGameRecord`, `insert_chess_games`
  (idempotente, `ON CONFLICT DO NOTHING`), `known_game_ids` y
  `common/chess.py` (color y resultado propios, `raw_rel_path` con el mes
  UTC, `merge_ndjson`). Añadida la columna `raw_path`. El cursor en
  `sync_state` y la escritura en disco los usará cada recolector (F-010, F-011).
- Decidido: sin hora de fin ni duración (en partidas antiguas no existe).

### F-010 · Recolector de Lichess
- Estado: implementada · Creada: 2026-12-12 · Origen: F-005 · Depende de: F-006, F-009
- Cerrada: 2026-12-13 · Rama: `feature/F-010-lichess` · Commit: `c8fa42a`

- API: `GET /api/games/user/{usuario}` devuelve un *stream* NDJSON con
  `since`/`until` (ms); opciones de relojes, aperturas y evaluaciones.
- Cursor `last_game_ts`. Una petición a la vez; ante un 429, esperar 1 min.
- [x] Token personal (https://lichess.org/account/oauth/token):
  - creado **sin scopes** (no hace falta para exportar las propias
    partidas, y si se filtra no permite hacer nada);
  - subcomando `lichess token`: lo pide sin mostrarlo, lo valida con
    `GET /api/account` (que da también el usuario) y lo guarda con permisos
    600 en `~/.config/trail-harvest/lichess-token`, o se toma de
    `LICHESS_API_TOKEN`; nunca como argumento de CLI;
  - `Authorization: Bearer`; sin token funciona en modo anónimo, más lento;
  - token rechazado → código 3;
  - añadir el prefijo `lip_` al filtro de redacción de logs.
- [x] Verificar los límites de la exportación con y sin token (del orden de
      20 partidas/s anónimo y 60/s con token al descargar las propias).
      Especificación OpenAPI: 25/s anónimo, 30/s con token y 60/s con token
      descargando las propias; una petición a la vez; 429 → esperar 1 min.
      Medido con token: 877 partidas en 22 s, pausas incluidas. Sin token no
      se ha probado con datos reales (el código es el mismo, sin cabecera).
- [x] Recolector (`collectors/lichess/`): exportación por tandas de 300 con
      commit por tanda; cursor `cursor_ms:<cuenta>` limitado por la partida en
      curso más antigua (correspondencia, decisión 2026-12-13); aviso si
      `count.all` del perfil no cuadra con la BD; `--user`, `--limit`, `--full`,
      `--dry-run`. Documentado en README y DESARROLLO. 24 tests.
- [x] Probar con la cuenta real (2026-12-13): dry-run y sync con token, 877
      partidas (2021-05 a 2026-12) en 3 tandas y 22 s, 11 ficheros NDJSON;
      `count.all` = 877, cuadra exacto (sin partidas en curso ni importadas,
      así que aún no se sabe si las cuenta). Segunda sync: 0 nuevas, 1 s,
      ficheros sin tocar. El token no aparece en el log.
- [x] Añadido al servicio de systemd (tercer `ExecStart`, después de Strava; decisión 2026-12-13).

### F-011 · Recolector de Chess.com
- Estado: implementada · Creada: 2026-12-12 · Origen: F-005 · Depende de: F-006, F-009
- Cerrada: 2026-12-13 · Rama: `feature/F-011-chesscom` · Commit: `3e32954`

- API pública *Published-Data*, sin autenticación:
  `/pub/player/{usuario}/games/archives` → meses;
  `/pub/player/{usuario}/games/{YYYY}/{MM}` → JSON con PGN.
- Cursor `last_archive_month`: los meses cerrados no cambian; solo se vuelve
  a pedir el mes en curso.
- Peticiones siempre en serie (en paralelo responde 429). User-Agent
  genérico, sin datos personales.
- Decidido al empezar (2026-12-13):
  - [x] Usuario: subcomando `chesscom user` que lo valida con Chess.com y lo
        guarda en `~/.config/trail-harvest/chesscom-user` (600), como los
        tokens de los demás; también `CHESSCOM_USERNAME` y `--user`. Nunca en
        el repo (el servicio de systemd no lleva `--user`).
  - [x] Fichero en bruto por mes de **fin** de la partida (el del archivo de
        Chess.com), no de inicio: corregir README y `common/chess.py`.
  - [x] Al cambiar de mes, volver a pedir el anterior una última vez. Chess.com
        refresca los datos cada 12–24 h: un mes se da por cerrado cuando han
        pasado 2 días desde su fin.
  - [x] Reescribir el fichero del mes solo si la respuesta ha cambiado.
  - [x] Correspondencia: no hay hueco, porque el archivo solo trae partidas
        terminadas y por mes de fin.
- Prueba real (2026-12-13): 743 partidas (2021/04–2026/12) en 21 meses,
  1 min; recuento de `/stats` 742 = puntuables en la BD (no cuenta
  amistosas). Segunda sync: 1 mes pedido, 0 nuevas, ningún fichero
  reescrito. Añadido al servicio de systemd, después de Lichess.

### F-007 · Fichero de configuración y `sync --all`
- Estado: dividida → F-026, F-027
- Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-13

- [ ] `~/.config/trail-harvest/config.toml`, leído con `tomllib` (biblioteca
      estándar): `data_dir`, y una sección por fuente con sus cuentas
      (`[chess.lichess] accounts = [...]`, etc.). Los secretos van aparte,
      con permisos 600, nunca en el TOML.
- [ ] `python -m trail_harvest sync --all`: lanza cada recolector configurado
      con su propio ritmo (Garmin antes que Strava). El servicio de systemd
      (F-023, `deploy/systemd/trail-harvest.service`) pasa a tener un único
      `ExecStart` con `sync --all` en lugar de uno por recolector, sin perder
      que el fallo de uno no impida los demás.

Al empezarla (2026-12-13) se decidió **no poner cuentas en el TOML**: desde
F-010 y F-011 cada recolector sabe la cuenta por su token o usuario guardado,
y ninguno sincroniza varias cuentas en una ejecución. Lo demás pasa a F-026;
varias cuentas por plataforma, a F-027.

### F-026 · Fichero de configuración y `sync --all`
- Estado: implementada · Creada: 2026-12-13 · Origen: F-007
- Cerrada: 2026-12-13 · Rama: `feature/F-026-config-sync-all` · Commit: `a213cdf`

- [x] `~/.config/trail-harvest/config.toml` (o `--config`), leído con
      `tomllib`: `data_dir`, `sources` (qué recolectores y en qué orden) y
      una sección opcional por fuente con las opciones de su `sync`
      (`[garmin] formats = [...]`). **Sin cuentas**: cada recolector usa la
      de su token o usuario guardado. **Sin secretos**: siguen aparte, 0600.
- [x] `python -m trail_harvest sync --all`: lanza cada recolector de
      `sources` en orden (Garmin antes que Strava), cada uno con su ritmo,
      su lock y su log. El fallo de uno no impide los demás.
- [x] El servicio de systemd (F-023) pasa a un único `ExecStart` con
      `sync --all`.
- Decidido al empezar (2026-12-13): el servicio sin `-` (opción B): si una
  fuente falla, queda `failed`; `sync --all` devuelve el primer código
  distinto de 0. También `sync FUENTE…` y log propio `logs/all-*.log`.

### F-015 · Importar el histórico de Polar
- Estado: descartada · Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-13
- Motivo: el usuario se dio de baja en Polar; ya no hay cuenta de la que exportar.

Primero **revisar si la cuenta de Polar Flow sigue existiendo** y si permite
exportar los datos. Tendría los registros originales, mejores que las copias
que llegaron a Strava a través de terceros.

### F-021 · Importar el histórico de Runtastic (adidas Running)
- Estado: descartada · Creada: 2026-12-12 · Origen: F-020
- Cerrada: 2026-12-13
- Motivo: Runtastic (adidas Running) cerró el servicio. Esas actividades
  solo quedan como GPX importados en Garmin (F-020).

En 2015–2017 se usó la app Runtastic (después adidas Running). Esas
actividades están en Garmin solo como GPX importados (F-020).
- [ ] Revisar si la cuenta de Runtastic / adidas Running sigue existiendo y
      si permite exportar los datos (formato, qué incluye: pulso, vueltas…).
- Si existe, la exportación original podría tener más datos que los GPX de
  Garmin. Se enlazarían con las copias de Garmin (y de Strava, si llegaron)
  mediante F-014.

### F-024 · Enlaces entre otras fuentes y duplicados dentro de una fuente
- Estado: dividida → F-028
- Creada: 2026-12-12 · Origen: F-014
- Cerrada: 2026-12-13

`activity_links` ya existe (esquema v2) y Strava enlaza con Garmin. Falta:
- [ ] Otras parejas: Polar ↔ Strava (F-015), Runtastic ↔ Garmin/Strava (F-021).
- [ ] Duplicados dentro de una misma fuente (la misma actividad subida dos veces).

Al descartar F-015 (Polar) y F-021 (Runtastic) el 2026-12-13, las otras
parejas dejan de tener sentido: no habrá esas fuentes. Los duplicados dentro
de una misma fuente pasan a F-028.

### F-008 · Renombrar el proyecto
- Estado: descartada · Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-13
- Motivo: el usuario prefiere mantener `trail-harvest`. Además, la carpeta de
  datos y `trail-harvest.db` son parte del contrato que lee la otra app.

`trail-harvest` sugiere solo deporte; con el ajedrez quizá convenga un
nombre más general. Afecta al paquete, al repo y a la BD (`trail-harvest.db`).

### F-012 · Recolector de FICS
- Estado: dividida → F-029, F-030
- Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-13

No tiene API REST. El servidor solo guarda las últimas partidas (`history`
por telnet); el histórico parece estar en ficsgames.org (PGN por jugador y
año). **Verificar** qué permite, en qué formato y con qué límites antes de
refinar.

- 2026-12-13: ficsgames.org **caído**. Por https no conecta (3 intentos,
  hasta 45 s); por http solo contesta una redirección 301 a https. El
  servidor de juego (`freechess.org:5000`) sí acepta conexiones; la web
  `www.freechess.org` tampoco responde. Bloqueada hasta que vuelva.
- 2026-12-13: ficsgames.org respondía con normalidad al menos hasta el
  2026-08-12 (copias de archive.org). Lo mantienen voluntarios: seberg (autor
  de GameBot) y Ludens (lo opera); contacto en su página *About*:
  fics.ludens@gmail.com, o `message` a seberg/Ludens en FICS.
- 2026-12-13: **alternativa sin la web: GameBot**, en el propio servidor
  (`freechess.org:5000`, telnet), que responde también a invitados. Guarda
  todas las partidas desde 2008 (salvo bughouse y contra invitados);
  268.902.702 en total. Probado como invitado:
  - `tell GameBot history JUGADOR -bot`: 20 partidas por tanda, de la más
    reciente hacia atrás, una por línea (`<gb> id:blancas:negras:elo_b:elo_n:
    resultado:variante:puntuable:tiempo:incremento:fin:ECO:medias:epoch`), y
    `<gb> MoreGamesExist` / `NoMoreGames` al final. `tell GameBot next` da la
    siguiente tanda; `-d <yyyy-mm-dd` salta atrás; filtros `-v`, `-r/-u`,
    `-o`…
  - `tell GameBot examine N` (o `examine -bot ID`) carga la partida en modo
    examen; después `forward 999` y `moves` dan la lista de jugadas en SAN
    (esperar unos segundos a que GameBot termine de cargarla).
  - Limitaciones: no da PGN (hay que montarlo); en la copia de examen los
    tiempos por jugada salen a 0:00; varios comandos por partida; GameBot
    bloquea un rato a quien hace consultas lentas; texto por telnet mezclado
    con mensajes del servidor (desactivar `seek`, `shout`, `pin`, `gin`).
  - El historial del servidor (`history`) solo guarda las ~10 últimas
    partidas; el `journal`, 26 huecos guardados a mano.
- 2026-12-13, prueba con la cuenta del usuario (como invitado, sin guardar
  nada):
  - **Paginación:** `history JUGADOR -bot` y después **`next -bot`**
    (sin `-bot`, `next` responde en el formato para personas, sin id). Cada
    `next -bot` da las 20 anteriores, con ids nuevos, hasta `NoMoreGames`.
    Cada consulta tarda menos de 1 s.
  - **`-d` no sirve para paginar:** ignora la hora y filtra solo por día.
    Un día con más de 20 partidas deja la consulta atascada (bucle real el
    2026-12-13: el 2016-11-27 tiene más de 20). Si hiciera falta, se puede
    partir con `-w`/`-b`, `-result` o `-ply`.
  - **Recuento para comprobar:** `finger JUGADOR` da puntuables por ritmo
    (blitz 680/407/65 = 1152, lightning 3). GameBot guarda además las no
    puntuables.
  - Antes del bucle salieron 483 partidas (blitz 5+5, de 2026-03 a
    2016-11-27); hay más anteriores (mejor elo en 2015).

Refinada el 2026-12-13: el histórico se saca de GameBot (F-029); los tiempos
por jugada, que GameBot no da, quedan para F-030.

### F-014 · Enlaces entre fuentes de actividades
- Estado: dividida · Creada: 2026-12-12 · Origen: F-005
- Cerrada: 2026-12-12 · Rama: `feature/F-013-strava` · → F-013, F-024, F-025

Tabla `activity_links` que empareje la misma actividad en distintas fuentes
(Garmin ↔ Strava, Polar ↔ Strava) y detecte duplicados dentro de una misma
fuente. Permite a la app mostrar una "línea de vida" única, priorizando el
dato más original.
- [x] Tabla `activity_links` (esquema v2) con `method` (`external_id`,
      `start_time`, `manual`) y FKs a las dos actividades.
- [x] Enlaces Strava → Garmin (los crea el recolector de Strava).
- Lo que falta sigue en F-024 (otras parejas y duplicados dentro de una
  fuente) y F-025 (revincular).

### F-020 · Extraer el original GPX/TCX cuando el zip no trae FIT
- Estado: implementada · Creada: 2026-12-12 · Origen: primera sincronización completa (2026-12-12)
- Cerrada: 2026-12-13 · Rama: `feature/F-020-original-gpx-tcx` · Commit: `cc68684`

Observado en la primera sincronización: las actividades más antiguas
(agosto de 2015 – febrero de 2017, 58: 57 de ciclismo y 1 de carrera) no tienen FIT. Su `original.zip` contiene un único `<id>_ACTIVITY.gpx`. Se importaron en
Garmin Connect años después (identificadores `7258…`, sin dispositivo
asociado). Por su `creator="Runtastic: …"` y sus nombres
(`runtastic_AAAAMMDD_HHMM`), **son grabaciones de la app Runtastic**,
confirmado por el usuario (ver F-021). Hoy solo se guarda el zip, así que la
app tendría que descomprimirlo.

- [x] Si el zip contiene un único fichero `.gpx` o `.tcx`, extraerlo como
      `original.gpx` / `original.tcx`, igual que ya se hace con `original.fit`.
- [x] Registrarlo en `files` con el formato `original_gpx` / `original_tcx`.
- [x] Reprocesar **en local** las actividades ya descargadas (subcomando o
      paso de mantenimiento que recorra los `original.zip` sin FIT), sin
      volver a pedir nada a Garmin.
- [x] Actualizar el layout y la lista de formatos de `files` en el contrato
      de datos del README.
- Hecho: subcomando `extract-originals` (`--dry-run`; idempotente; mismo
  lock que `sync`; comprueba el sha256 del zip). Además, si Garmin
  devuelve un GPX/TCX suelto (sin zip), se guarda como `original.gpx`/`.tcx`,
  igual que el FIT suelto. Tests sin red en
  `test_download.py` y `test_extract_originals.py`.
- Aplicado a los datos reales (2026-12-13), tras copiar la BD
  (`trail-harvest.db.bak-f020-2026-12-13`): 58 `original.gpx` extraídos,
  0 fallidos; un segundo dry-run ya no encuentra nada.
- Relacionada: F-018 (generar GPX/GeoJSON a partir del FIT).

### F-025 · Revincular actividades ya descargadas
- Estado: implementada · Creada: 2026-12-12 · Origen: F-014
- Cerrada: 2026-12-13 · Rama: `feature/F-025-strava-relink` · Commit: `79a4baa`

Hoy los duplicados se buscan al listar y justo antes de descargar. Si las
reglas mejoran o Garmin trae la actividad después, una exclusiva ya
descargada se queda sin enlazar.
- [x] Subcomando (p. ej. `strava relink`) que repase las exclusivas
      descargadas contra Garmin y cree los enlaces, conservando los ficheros.
- Caso real: los 2 tramos de la multideporte del 2019-07-21 (Strava
  2549888466 y 2549888405 → Garmin 3866640556). Enlazados a mano en la BD
  el 2026-12-12 (`external_id`, conservando sus ficheros); el subcomando
  sigue haciendo falta para casos futuros.
- Hecho: `strava relink --data-dir … [--dry-run]`, en local y sin pedir nada
  a Strava. Mismas reglas que `sync` (`find_garmin_duplicate`), con el
  detalle guardado (`device_name`) además del resumen. Solo añade la fila de
  `activity_links`; conserva ficheros, `local_path` y estado. Idempotente;
  lock de Strava. Contrato: un duplicado enlazado después de descargarse
  conserva su carpeta (README). Tests sin red en `test_strava_relink.py`.
- Dry-run con los datos reales (2026-12-13): 334 exclusivas revisadas, 0
  enlaces nuevos. Ninguna tiene una actividad de Garmin a menos de 1 h
  (332 de Polar, 2017-02 – 2019-05, y 2 de Runtastic, 2018-09-10): no hay
  casos al límite de las reglas.

### F-019 · Lock portable
- Estado: descartada · Creada: 2026-12-12 · Origen: F-001
- Cerrada: 2026-12-13
- Motivo: la solución está pensada para Linux (timer de systemd, permisos
  0600/0700, escritura atómica con fsync del directorio, SIGTERM) y también
  funciona en macOS. La portabilidad a Windows no es un objetivo y exigiría
  mucho más que cambiar el lock.

El lock usa `fcntl`: solo funciona en Linux/macOS.

### F-017 · Ajustar el ritmo con datos reales
- Estado: descartada · Creada: 2026-12-12 · Origen: F-004
- Cerrada: 2026-12-13
- Motivo: sin bloqueos en la carga completa (Garmin: 826 actividades en
  2 h 7 min, ≈ 390/h; Strava: 336, limitado solo por su presupuesto de
  15 min, sin 429) ni en las ejecuciones posteriores; factor ×1 en todas
  las fuentes. No hay datos con los que ajustar y ya solo quedan
  incrementales. Si aparecen bloqueos, se abrirá un bug con el log.

Garmin no publica límites. Con logs de ejecuciones reales (bloqueos y
factor), ajustar el ritmo base o `speedup_after`.

### F-027 · Varias cuentas por plataforma
- Estado: descartada · Creada: 2026-12-13 · Origen: F-007
- Cerrada: 2026-12-13
- Motivo: es un sistema personal y el usuario no tiene varias cuentas en
  ninguna fuente. El layout (`chess/<plataforma>/<cuenta>/`) y
  `chess_games.account` ya lo admitirían si algún día hiciera falta.

Sincronizar más de una cuenta de la misma plataforma (p. ej. dos usuarios de
Chess.com). Hoy cada recolector usa una sola cuenta, la del token o usuario
guardado. El layout (`chess/<plataforma>/<cuenta>/`) y `chess_games.account`
ya lo admiten; faltaría guardar varias credenciales y recorrerlas.

### F-028 · Duplicados dentro de una misma fuente
- Estado: descartada · Creada: 2026-12-13 · Origen: F-024
- Cerrada: 2026-12-13
- Motivo: revisados los datos reales (868 actividades de Garmin y 1200 de
  Strava): ningún duplicado dentro de una misma fuente. Las actividades
  cercanas son consecutivas (calentamiento de fuerza + ciclismo en sala;
  arranque en falso + salida, en Runtastic) y las de misma duración y
  distancia el mismo día son ida y vuelta. Si aparece alguno, se enlaza a
  mano en `activity_links` o se abre una entrada nueva con el caso.

La misma actividad subida dos veces a una fuente (p. ej. dos copias en
Strava o en Garmin). `activity_links` (esquema v2) ya permite enlazarlas;
falta detectarlas y decidir con qué reglas (hora de inicio, duración,
distancia).

### F-016 · Verificar GPX/TCX con la Personal API de Garmin
- Estado: implementada · Creada: 2026-12-12 · Origen: F-002
- Cerrada: 2026-12-13 · Rama: `feature/F-016-gpx-tcx-personal-api` · Commit: `aa192d6`

La Personal API solo documenta el original; GPX y TCX se intentan por las
rutas de exportación. Comprobar con la API real y ajustar la documentación.
(Poco urgente: los FIT ya contienen el recorrido completo; ver F-018.)
- Resultado (2026-12-13): la primera prueba real (2026-12-12) no servía: las
  2 actividades eran de ciclismo en sala, sin GPS. Repetida con una con GPS
  (24046110022, ciclismo de montaña de 24 km): GPX y TCX → **404** (no 403).
  Con la Personal API no hay GPX/TCX de Garmin; el recorrido está en el FIT
  (F-018). Documentado en README y DESARROLLO; sin cambios de código.

### F-029 · Recolector de FICS por GameBot
- Estado: dividida → F-031, F-032 · Creada: 2026-12-13 · Origen: F-012
- Cerrada: 2026-12-14
- Motivo: ficsgames.org vuelve a responder (2026-12-13) y da por jugador y
  año el PGN con los tiempos por jugada. La web pasa a ser la fuente
  principal (F-031) y GameBot queda solo de respaldo cuando la web no
  responda (F-032). El correo a Ludens ya no bloquea: ver F-030.
- En espera desde 2026-12-13: pendiente de la respuesta de Ludens (ver F-030).

Traer **todas** las partidas propias de FICS sin depender de ficsgames.org,
por GameBot en el servidor de juego (`freechess.org:5000`, telnet, como
invitado: sin contraseña). Detalles de la API en F-012.

- [ ] Usuario: subcomando `fics user`, como en Chess.com
      (`~/.config/trail-harvest/fics-user`, 0600; nunca en el repo).
- [ ] Cliente telnet: login como invitado, silenciar `seek`/`shout`/
      `cshout`/`pin`/`gin`, leer las respuestas de GameBot (`:`, `<gb>`)
      separándolas de los mensajes del servidor. Protocolo propio para
      testear con transcripciones falsas, sin red.
- [ ] Listado: `history <cuenta> -bot` + `next -bot` (de más reciente a más
      antigua) hasta `NoMoreGames` o hasta la primera partida ya guardada.
      Nunca `-d` para paginar.
- [ ] Jugadas: `examine -bot <id>`, `forward 999`, `moves`; inicio de la
      partida del mensaje de GameBot. Comprobar que el número de medias
      coincide con el del listado; si no, fallida y se reintenta.
- [ ] Una partida a la vez, con pausas, guardando cada una (reanudable por
      id). Si GameBot avisa de bloqueo, parar con código 75.
- [ ] `chess_games` con `source='fics'`, `game_id` = id de GameBot. Fichero
      en bruto por mes (`chess/fics/<cuenta>/YYYY/MM.<ext>`): decidir el
      formato al empezar (las líneas de GameBot tal cual y/o un PGN
      montado).
- [ ] Recuento: puntuables por ritmo de `finger <cuenta>` frente a la BD.
- [ ] Documentación (README por escenarios, DESARROLLO) y decidir si entra
      en `sync --all`.
- Primera descarga: ~1155 partidas, estimado 2–3 h; después, solo las
  nuevas.
- Antes de la primera descarga, esperar la respuesta de Ludens (F-030):
  puede dar el PGN completo o el ritmo máximo para GameBot.

### F-030 · Tiempos por jugada de las partidas de FICS
- Estado: dividida → F-031 · Creada: 2026-12-13 · Origen: F-012
- Cerrada: 2026-12-14
- Motivo: la web ha vuelto y su PGN trae el tiempo de cada jugada
  (`%emt`); se recogen en F-031 junto con las partidas, sin pasar por
  GameBot. Ya no hace falta pedírselos a Ludens.

GameBot no da los tiempos de cada jugada (en la copia de examen salen a
0:00); ficsgames.org sí los tenía en su PGN. Opciones: que vuelva la web, o
pedírselos a Ludens. Se añadirían a las partidas de F-029 sin volver a
pedir las jugadas.

- 2026-12-13: correo enviado a Ludens (fics.ludens@gmail.com). Se le
  pregunta si la web volverá, si puede pasar el PGN de todas las partidas
  de la cuenta con tiempos (`%clk`) y, si no, si se pueden pedir una a una
  por GameBot y a qué ritmo. **Esperando respuesta.**
- 2026-12-13: respuesta de Ludens: la web estaba saturada por crawlers de IA;
  ha bloqueado IP de centros de datos y la ha reiniciado. Sugiere la web;
  GameBot, como alternativa con más trabajo. Pide que se le avise si vuelve
  a fallar.
- 2026-12-14: se le explica el recolector (una petición por año con pausas,
  User-Agent propio, solo las partidas de la cuenta, GameBot de respaldo) y
  responde. **Ya no bloquea**: se sigue con F-031 y F-032.

### F-031 · Recolector de FICS desde ficsgames.org
- Estado: implementada · Creada: 2026-12-14 · Origen: F-029, F-030
- Cerrada: 2026-12-14 · Rama: `feature/F-031-fics-web` · Commit: `769b644`

Verificado el 2026-12-13/14 (pocas peticiones, sin descargas masivas):
- Descarga por jugador y año: `GET /download/games?gametype=11&player=…&
  year=AAAA&month=0&movetimes=1` → zip con un único PGN. Solo años
  completos. 2026: 2 partidas en 0,5 s; 2015: 176 partidas, 58 KB, 4 s.
- *Visitor gate*: sin la cookie `fv` (la da cualquier página, sin JavaScript
  ni captcha, válida 30 días) responde 302 a la portada.
- PGN: `FICSGamesDBGameNo` (= id de GameBot), Elo y RD, `TimeControl`,
  `WhiteClock`/`BlackClock`, `ECO`, `PlyCount`, `Result`, y `{[%emt
  H:MM:SS]}` tras cada jugada (tiempo empleado, no `%clk`). Incluye
  amistosas y lightning. Sin bughouse (está en otra base de datos).
- `Date`/`Time` = **inicio en hora local del servidor**: hora del Este
  desde el 2014-12-05, del Pacífico antes (página *About*; comprobado con
  `history` del servidor, que da el fin con zona).
- Sin límites ni condiciones publicados; robots.txt cierra
  `/download/games` a los agentes. Consultado con Ludens (F-030).

Decidido (2026-12-14): web como fuente principal; GameBot solo si la web no
responde (F-032).
- [x] `fics user NOMBRE`: lo comprueba con `finger` por telnet y lo guarda
      en `~/.config/trail-harvest/fics-user` (0600); `FICS_USERNAME`, `--user`.
- [x] Años: del actual hacia atrás; un año cerrado ya pedido no se repite.
      La vuelta atrás para cuando la BD tiene tantas puntuables como
      `finger` (sin bughouse); si `finger` falla, hasta 1999. `--full`: todos.
      Pausas de 15–30 s entre años, User-Agent propio, cookie de visitante.
- [x] `chess_games` con `source='fics'`, `game_id` = `FICSGamesDBGameNo`;
      `played_at_utc` desde la hora del servidor; tiempos por jugada en el
      PGN (`%emt`) y en `raw_json`.
- [x] En bruto: `chess/fics/<cuenta>/YYYY/MM.pgn` por mes UTC de inicio, las
      partidas tal cual llegan, ordenadas; solo se reescribe si cambia.
- [x] Recuento frente a `finger` (hoy 1152 blitz + 3 lightning puntuables).
- [x] Tests sin red, README, DESARROLLO y decidir si entra en `sync --all`.
- Hecho: `collectors/fics/` (cliente web con cookie y zip, telnet en *block
  mode* para `finger`, conversión con la hora del servidor y `%emt`, años
  hacia atrás con `years_done`, `year_fetched_at` y `oldest`),
  `common/chess.py` (`split_pgn`, `merge_pgn`). Entra en `sync --all` (y en
  el servicio de systemd), el último. 32 tests.
- Prueba real (2026-12-14): la web respondió **429** tras 11 años pedidos en
  ~5 min con pausas de 15–30 s; se subieron a 45–90 s y se respeta
  `Retry-After` (`4beeb22`). Hecho en tres tandas (una cortada a mano y otra
  al cerrarse la sesión; cada una siguió donde la anterior): 1160 partidas
  (2010-08 a 2026-03), 65 ficheros de mes, 16 años pedidos más el actual;
  la vuelta atrás paró en 2010 al cuadrar con `finger`: **1155 = 1155**
  puntuables (blitz 1152, lightning 3) + 5 amistosas. Todas con tantos
  tiempos por jugada como `PlyCount`. Segunda sync: nada que pedir, 0 s.
- Encontrado en la prueba: la web archiva por año de **fin**; 3 partidas
  aplazadas tienen fecha de inicio de un año anterior (van al mes de su
  inicio). El PGN llega con CRLF (se normaliza a `\n`).

### F-032 · Respaldo por GameBot cuando ficsgames.org no responde
- Estado: implementada · Creada: 2026-12-14 · Origen: F-029
- Cerrada: 2026-12-14 · Rama: `feature/F-032-fics-gamebot` · Commit: `d7385cd`

Si la web no responde (reintentos agotados), traer por GameBot (telnet, como
invitado) solo las partidas nuevas, sin tiempos por jugada, y completarlas
con la web cuando vuelva. El protocolo de GameBot está en F-012 y F-029.
- [x] Listado `history <cuenta> -bot` + `next -bot` hasta la primera ya
      guardada; jugadas con `examine -bot`, `forward 999`, `moves`.
- [x] El epoch de GameBot va desplazado: +4 h en verano y +5 h en invierno
      respecto a UTC (aplica dos veces la zona del Este). Comprobado el
      2026-12-14 con `history` del servidor.
- [x] PGN montado sin `%emt`; marcar la partida como incompleta y
      sustituirla (BD y fichero) cuando la web la dé con tiempos.
- Hecho: `client.gamebot_new` (una sesión: `history -bot`/`next -bot`,
  `examine N` con la posición en la página —`examine -bot <id>` no existe:
  pide un entero—, `forward 999`, `moves`, `unexamine`), comprobación de
  jugadores y de medias jugadas, `models.gamebot_pgn` (misma cabecera que la
  web) y el inicio del mensaje de `examine`, que trae la zona. En la sync,
  solo si la web agota los reintentos por 5xx/red, en sync real y con
  partidas ya guardadas; 3–8 s entre partidas, máximo 100. La ejecución
  sigue terminando en 75. Al volver la web, `db.replace_chess_games` y
  `merge_pgn` sustituyen las de GameBot. 10 tests (`test_fics_gamebot.py`).
- Prueba real (2026-12-14): transcripciones reales de `history -bot`,
  `examine 1`, `moves` y de los errores de GameBot (tests con el mismo
  formato). Traída por GameBot la última partida (740237783) y comparada con
  la de la web: mismas 67 jugadas, misma cabecera y mismo inicio UTC. El
  respaldo completo (web caída → GameBot → la web lo completa) solo se ha
  probado con fakes: no se puede tirar la web a propósito.
- 2026-12-14, **probado de punta a punta** sobre una copia de los datos
  (BD y `chess/fics`) sin las 2 partidas de 2026, con la web inalcanzable
  solo para el proceso (`HTTPS_PROXY` a un puerto cerrado; el telnet no
  pasa por el proxy, como con una regla de firewall): 4 reintentos, GameBot
  trae las 2 (`via='gamebot'`, inicio correcto, sin tiempos), código 75.
  Sin el proxy: la web las sustituye (`Completadas (web): 2`, 53 y 67
  tiempos), código 0, `2026/03.pgn` idéntico byte a byte al original y PGN
  igual al de los datos reales. Destapó B-007.

### F-018 · Exportar el recorrido del FIT a GeoJSON/GPX
- Estado: dividida → F-033, F-034, F-035 · Creada: 2026-12-12 · Origen: conversación (FIT con GPS)
- Cerrada: 2026-12-14
- Motivo: se enmarca en una fase 2 de ficheros derivados. El recorrido desde
  el FIT pasa a F-033; el registro unificado de actividades, a F-034; el
  archivo unificado de partidas de ajedrez, a F-035.

Comprobado que los FIT contienen el recorrido (mensajes `record` con
`position_lat`/`position_long`). Generar un GeoJSON/GPX local, sin pedir
nada a Garmin, para facilitar la lectura a la app.

### F-037 · Licencia GPLv3
- Estado: implementada · Creada: 2026-12-14 · Origen: conversación (repositorio en GitHub)
- Cerrada: 2026-12-14 · Rama: `feature/F-037-licencia-gpl3` · Commit: `f6941e5`

Primero se planteó la GPLv2; al explicar *only* frente a *or later*, el
usuario eligió la GPLv3.
- [x] `LICENSE` con el texto oficial de la GPLv3 (copia de
      `/usr/share/common-licenses/GPL-3`).
- [x] `pyproject.toml`: `license = "GPL-3.0-or-later"` y
      `license-files = ["LICENSE"]` (PEP 639; `setuptools>=77`). Comprobado
      construyendo la rueda: `License-Expression: GPL-3.0-or-later` y el
      `LICENSE` dentro.
- [x] Sección «Licencia» en README.md y README-en.md.
- Sin cabeceras de licencia en cada fichero de código (opcional en la GPL).

### F-036 · Base común de la consolidación (fase 2)
- Estado: implementada · Creada: 2026-12-14 · Origen: conversación (F-033, F-034, F-035) · Fase: 2
- Cerrada: 2026-12-14 · Rama: `feature/F-035-consolidate-ajedrez` · Commit: `e07f46c`

**Criterio (2026-12-14):** la sincronización descarga las actividades y
partidas de los proveedores y las deja tal como llegan. Todo lo derivado
(recorridos generados, registros unificados, el PGN único) es
**consolidación**: un proceso aparte que solo lee lo descargado (ficheros y
BD) y escribe en su propio directorio. `sync` nunca lee ni escribe lo
consolidado, y la consolidación nunca modifica lo descargado ni la BD.

Motivos: un fallo de la consolidación solo estropea su salida, que se borra
y se regenera sin volver a pedir nada a los proveedores; lo descargado es lo
único que hay que respaldar; las reglas de consolidación pueden cambiar sin
tocar `sync`.

Decidido (2026-12-14):
- Lo consolidado va **dentro de `data_dir`**, en un subdirectorio propio que
  `sync` no toca: por defecto **`<data_dir>/consolidate/`**. Se puede
  cambiar desde `config.toml` (clave de primer nivel; una ruta relativa se
  toma respecto a `data_dir`).
- Se lanza con el subcomando **`consolidate`**, y el servicio de systemd
  (F-023) lo ejecuta después de `sync --all` para que no quede desfasado.
- Regeneración: **por defecto, solo lo que ha cambiado** desde la última
  consolidación; con **`--full`** se regenera todo (mismo nombre que en
  `sync`). Útil tras cambiar las reglas o si se borra el directorio.
- Lo consolidado se refiere a actividades y partidas por **fuente + ID**, no
  por rutas, para que no se rompa si se mueve `data_dir`.
- Excepción consciente: el `activity.gpx` de Strava lo genera `sync` desde
  los streams (es lo único que da la API como fichero de recorrido). Se
  queda donde está.

- [x] Clave en `config.toml`: `consolidate_dir` (primer nivel). No puede
      ser la carpeta de datos ni estar en `garmin/`, `strava/`, `chess/` o
      `logs/` (código 2).
- [x] Cómo sabe qué ha cambiado: cada fichero se genera en memoria y se
      compara con el que hay; solo se escribe (de forma atómica) si es
      distinto. No guarda estado (la consolidación no escribe en la BD) y
      detecta también cambios en las reglas de generación. Para las
      actividades (F-034, un fichero por actividad) habrá que ver si basta
      o hace falta algo más fino.
- [x] Subcomando `python -m trail_harvest consolidate [--full] [--dry-run]
      [-v]`, con `--config`/`--data-dir` como `sync`. BD en solo lectura;
      log en `logs/consolidate-*.log`.
- [x] systemd: `ExecStopPost` después de `sync --all`, para que se ejecute
      también si alguna fuente falla.
- Prueba real (2026-12-14): `systemctl --user start trail-harvest.service` con la unidad recargada: `sync --all` (5 fuentes, código 0) y después `consolidate` por `ExecStopPost`: `chess.pgn` escrito con 2.781 partidas en `~/datos/trail-harvest/consolidate/`.

### F-035 · Archivo unificado de partidas de ajedrez (FICS + Lichess + Chess.com)
- Estado: implementada · Creada: 2026-12-14 · Origen: F-018 (conversación) · Fase: 2 · Depende de: F-036
- Cerrada: 2026-12-14 · Rama: `feature/F-035-consolidate-ajedrez` · Commit: `e07f46c`

Ahora las partidas se guardan por proveedor, cuenta y mes en
`chess/<proveedor>/<cuenta>/`. Generar un PGN con todas las partidas, con
cabeceras normalizadas (plataforma, hora en UTC, ritmo…).
Independiente de F-033/F-034.

**Principio (2026-12-14, general en F-036):** la sincronización deja los datos tal como los
dan los proveedores; la unificación es un **proceso aparte** que solo los
lee (`chess_games` y los ficheros de `chess/`) y genera un fichero
consolidado **nuevo**, que es el que se usa. No modifica ni los ficheros de
`chess/<proveedor>/` ni la BD; la normalización de cabeceras se aplica solo
en el consolidado.
- [x] Partición (2026-12-14): **un único PGN** con todas las partidas,
      ordenadas por `played_at_utc`. Al ser un único fichero, cuando hay
      partidas nuevas o cambiadas se **reescribe entero** desde
      `chess_games`; si no hay cambios no se toca (por defecto de F-036),
      y con `consolidate --full` se reescribe siempre. Volumen a
      2026-12-14: 2.780 partidas (FICS 1.160, Lichess 877, Chess.com 743,
      de 2010 a 2026), ~6 MB de PGN. Partir por año no aporta nada con este
      volumen; si hiciera falta, se añadiría como opción.
- [x] Chess960 (2026-12-14): **dentro del mismo fichero, tal como llegan**.
      Las 8 partidas (Chess.com, diarias) ya traen `[Variant "Chess960"]`,
      `[SetUp "1"]` y `[FEN …]` con enroque estilo Shredder-FEN (`GAga`).
      Comprobado con python-chess 2.0: las 8 se leen enteras (jugadas
      leídas = jugadas del texto, enroques correctos, los 5 mates
      confirmados en el tablero final) y las 2.780 partidas de las tres
      fuentes se leen sin errores. No probado con programas estrictos
      (Scid o ChessBase antiguos, visores web, chess.js): si alguno falla,
      opción para excluirlas.
- [x] Cabeceras (2026-12-14, al implementar): las de cada partida **no se
      tocan**; solo se añaden las que falten: `[Platform
      "lichess|chesscom|fics"]`, `[PlatformGameId]` (= `game_id`, para
      enlazar con la BD) y `[UTCDate]`/`[UTCTime]` desde `played_at_utc`
      (solo faltan en FICS). `Site` no se cambia: FICS no tiene URL en la
      BD y en Lichess ya es la URL.
- [x] Fichero: `<consolidate_dir>/chess.pgn`. Probado con una copia de la
      BD real: 2.780 partidas, ~6 MB; python-chess las lee todas sin
      errores, con las 8 de Chess960, las cuatro etiquetas y en orden.
- Prueba real (2026-12-14): una partida nueva de Chess.com (`live/189660407984`) entró con la sync y quedó al final de `chess.pgn` con `Platform` y `PlatformGameId`. Total: 2.781 partidas (Chess.com 744, FICS 1.160, Lichess 877).

### F-038 · Novedades por fuente en el resumen de `sync --all`
- Estado: implementada · Creada: 2026-12-23 · Origen: conversación (log `all-2026-12-23.log`)
- Cerrada: 2026-12-23 · Rama: `feature/F-038-resumen-novedades` · Commit: `4d38636`

El resumen final de `sync --all` solo mostraba el código de salida
(`garmin   :   0  ok`), y se leía como «0 novedades» aunque la sync del
2026-12-23 trajo 2 actividades y 30 partidas.
- [x] `cli.run_all` anota el último id de `sync_runs` de cada fuente antes
      de lanzarla y, al terminar, lee la fila nueva (`found`, `downloaded`,
      `failed`) en solo lectura: `· N nuevas, M descargadas[, K fallidas]`.
      Sin cambios en los recolectores ni en el esquema.
- [x] Sin fila nueva (paró por el lock o la autenticación) o sin BD: solo el
      código, como antes. Leer el recuento no crea la BD.
- [x] Tests en `tests/test_sync_all.py`; README y README-en.
- Prueba real (2026-12-23): `systemctl --user start trail-harvest.service`: `sync --all` (5 fuentes, código 0), sin novedades; el resumen de `all-2026-12-23.log` muestra `· 0 nuevas, 0 descargadas` en cada fuente. Leyendo la BD real, las filas de la sync de las 13:18 dan garmin 2/2, strava 2/0, lichess 9/9 y chesscom 21/21.

### F-040 · `verify`: verificación de integridad en solo lectura
- Estado: implementada · Creada: 2026-12-23 · Origen: revisión técnica externa
- Cerrada: 2026-12-23 · Rama: `feature/F-040-verify` · Commit: `5aa6035`

Sin red y sin escribir nada: ficheros registrados que faltan o con otro
tamaño o sha256, huérfanos, `done` sin datos válidos, enlaces incoherentes o
cuyo original no está disponible, integridad de SQLite, partidas sin PGN,
BD frente a los ficheros mensuales y `chess.pgn` frente a la BD.
- [x] `python -m trail_harvest verify [--source S…] [--quick] [--full]
      [--strict] [--json] [--report FICHERO] [-v]`.
- [x] Niveles error, aviso, información y esperado; códigos 0/1/2 (avisos →
      1 solo con `--strict`).
- [x] Sin escribir en la carpeta de datos: la BD como `immutable` (salvo
      `-wal` con contenido o sync en curso), locks por `/proc/locks`,
      `--report` fuera de la carpeta de datos.
- Decidido (2026-12-23): sha256 **por defecto**; `--quick` lo omite.
- Hecho: `trail_harvest/verify.py`, subcomando en `cli.py`; 26 tests
  (`test_verify.py`); README (ES/EN) y DESARROLLO (`d5ffed4`).
- Con los datos reales (2026-12-23, también con `--full --strict`): 0
  errores y 0 avisos; 4.171 ficheros con sha256 (327 MiB) en 1,5 s, 868
  enlaces que las reglas actuales siguen creando igual, 2.813 partidas en
  sus 98 ficheros mensuales; 1 información (la multideporte con 2 de Strava)
  y 987 esperados (866 enlazadas, 121 formatos `unavailable`). La carpeta de
  datos, la BD, su `-wal`/`-shm` y `logs/` quedan sin cambios (tamaño y
  fecha).
- Las reparaciones, si llegan, serán un comando aparte y con `--dry-run`.

### F-041 · `backup`: copia consistente de la BD y manifiesto
- Estado: implementada · Creada: 2026-12-23 · Origen: revisión técnica externa
- Cerrada: 2026-12-23 · Rama: `feature/F-041-backup` · Commit: `9b1c0ee`

Sin `trail-harvest.db` se pierde: los 866 duplicados de Strava enlazados
(sin ficheros; habría que volver a listar Strava y recalcular los
enlaces), `sync_runs`, `first_seen_at`, intentos y errores. Se reconstruye
desde disco: ajedrez (ficheros en bruto) y Garmin y exclusivas de Strava
(`summary.json`, `activity.json`, ficheros).
- [x] `python -m trail_harvest backup [--output RUTA] [--dry-run]`: SQLite
      Backup API (válida con WAL y escritores activos), manifiesto con
      versión del esquema y del programa, fecha y checksums, validación de
      la copia (`integrity_check`), escritura atómica y sin secretos.
- [x] Documentar qué se puede reconstruir y qué no; evaluar
      `rebuild-index` y sus límites.
- Las copias `.bak-*` actuales están dentro de la carpeta de datos, en el
  mismo disco.
- Decidido (2026-12-23): `backup` copia **siempre la BD y los originales**
  (el objetivo es conservar lo que hay en las fuentes); el destino es
  **obligatorio** (`--output` o `backup_dir`, ruta absoluta) y avisa si está
  en el **mismo disco físico** (por `/sys/dev/block`, atravesando LVM). El
  equipo tiene un solo disco: hace falta un USB, NAS u otro equipo.
- Hecho: `trail_harvest/backup.py` (instantánea con la Backup API —
  `immutable` si no hay `-wal` y la BD no cambia, si no con bloqueos—,
  validación, espejo incremental que nunca borra y guarda lo sustituido en
  `versions/`, original con otro sha256 que no pisa la copia buena,
  manifiesto y `SHA256SUMS`, temporal renombrado al final, lock en el
  destino, permisos 0600/0700, `--dry-run`, códigos 0/1/2/4/130),
  `backup_dir` en `config.py`. 23 tests (`test_backup.py`), restauración
  incluida; README (escenario, restauración y qué se recupera sin backup) y
  DESARROLLO (`2f844ea`).
- Dry-run con los datos reales (2026-12-23, solo lectura): 4.304 originales
  (335 MB), **ninguno con sha256 distinto del registrado**, 1,3 s. Falta el
  primer backup real a otro dispositivo. `rebuild-index` no se ha hecho
  (los 866 duplicados enlazados exigen volver a consultar Strava).

### F-045 · Roadmap, TODO e historial por separado
- Estado: implementada · Creada: 2026-12-23 · Origen: conversación
- Cerrada: 2026-12-23 · Rama: `feature/F-045-roadmap-historial` · Commit: `1c3af92`

`TODO.md` tenía 1.127 líneas, casi todas de entradas cerradas, y no dejaba
ver qué hace la aplicación ni el orden de lo pendiente.
- [x] `ROADMAP.md`: qué hace la aplicación y qué hará, por áreas, con el
      estado de cada capacidad y sus entradas.
- [x] `TODO.md`: solo lo abierto, por orden de prioridad.
- [x] `docs/HISTORIAL.md`: las entradas cerradas, movidas tal cual (solo
      sube un nivel el encabezado).
- [x] Lo mismo en inglés (`-en`) y los enlaces de README y DESARROLLO.
- Decidido (2026-12-23): historial en un fichero aparte, también en inglés.
- Comprobado con un script que el texto de las 54 entradas (47 cerradas y
  7 abiertas) está entero en los ficheros nuevos.

### F-043 · `status`: estado global en solo lectura
- Estado: implementada · Creada: 2026-12-23 · Origen: revisión técnica externa
- Cerrada: 2026-12-23 · Rama: `feature/F-043-status` · Commit: `fee6bdd`

`python -m trail_harvest status [--json]`, local y rápido: actividades y
partidas por fuente, enlazadas y exclusivas, cola y errores, partidas
provisionales (GameBot), última sincronización y última correcta con su
duración, estado de la consolidación, espacio ocupado y versión del
esquema. Lo costoso, solo con opciones.
- [x] `python -m trail_harvest status [--source FUENTE…] [--json] [-v]`:
      BD, fuentes, últimas ejecuciones (última, última correcta, sin
      terminar, en curso), estado del histórico y ritmo, `chess.pgn`, último
      backup (su `manifest.json`), espacio y «requiere atención».
- [x] Solo lee, como `verify`; sin sha256: 0,3 s con los datos reales.
- Decidido (2026-12-23): **código 0 siempre que pueda informar** (2 sin BD):
  `status` informa, no comprueba; para comprobar, `verify --strict`.
- Hecho: `trail_harvest/status.py`, subcomando en `cli.py`; 15 tests
  (`test_status.py`); README (ES/EN) y DESARROLLO (`d9eb8ea`).
- Con los datos reales (2026-12-23): nada que requiera atención; las cinco
  fuentes con su última sync correcta, `chess.pgn` al día (2.813 partidas),
  el backup del USB de prueba leído de su manifiesto (4.305 ficheros, sin
  errores) y 410 MiB en total. Sin `config.toml` en el equipo, sin
  `--config` dice «backup sin configurar». La carpeta de datos queda sin
  cambios.
- Las 2 actividades de Strava de la multideporte están descargadas y además
  enlazadas: `status` lo explica bajo la tabla.

### F-046 · Guía de iniciación para quien no conoce trail-harvest
- Estado: implementada · Creada: 2026-12-24 · Origen: conversación
- Cerrada: 2026-12-24 · Rama: `feature/F-046-guia-iniciacion` · Commit: `7660adf`

El README documenta cada comando a fondo, pero no hay un punto de entrada
para alguien que no sabe qué es la aplicación.
- [x] `docs/GUIA.md`: qué hace, primer uso paso a paso, casos que cubre
      (Garmin, Strava, ajedrez en un solo PGN, ejecución automática,
      backup, comprobación y recuperación), PC frente a servidor en la
      nube, dónde quedan los datos y qué hacer con cada código de salida.
- [x] `docs/GUIA-en.md`, y un enlace al principio de los dos README.
- Enfoque: instructivo sin abrumar; las opciones completas se dejan al
  README.
- Comprobado con `--help` que existen todas las opciones citadas.
- Revisado (2026-12-24, `b1414e9`): no se da por supuesto que Garmin envía las
  actividades a Strava; se explica cada combinación.

### F-048 · Datos diarios de salud de Garmin (pasos, pulsaciones, sueño…)
- Estado: implementada · Creada: 2026-12-24 · Origen: conversación
- Cerrada: 2026-12-24 · Rama: `feature/F-048-garmin-health` · Commit: `87c4960`

Traer con la Personal API los datos diarios que no son actividades: pasos,
estrés, resumen diario, pulsaciones, sueño, Body Battery, HRV, SpO2, VO2
máx., edad física, peso, hidratación, comidas y zonas de pulso.

Decidido (2026-12-24):
- [x] Ubicación: `<data-dir>/garmin/health/YYYY/MM/YYYY-MM-DD.json`, un
      fichero por día con la respuesta de Garmin tal cual para cada tipo.
      Otra marca iría en su carpeta (`<fuente>/health/`).
- [x] Independiente del reloj: se piden siempre todos los tipos; lo que no
      mida queda como «sin datos», no como error. Los campos desconocidos se
      conservan y una respuesta vacía nunca sustituye a datos guardados.

Comprobado con la API (2026-12-24, solo lectura):
- **Garmin archiva las muestras de pulso antiguas**: con la clave de API
  llegan (~700 por día, cada 2 min) desde más o menos agosto de 2026; antes,
  solo el resumen. No se borran: el móvil las muestra porque pide que se
  restauren (`POST …/wellness/epoch/request/{fecha}`), petición que la
  Personal API no ofrece (404).
- Tampoco ofrece (404) las series de estrés, respiración, movimiento o pisos.
- Pasos y estrés por rango: 28 días funcionan; un año da HTTP 400.
- «Sin datos» llega de varias formas: 204, lista vacía o campos a `null`.

Tareas:
- [x] Tabla índice por día y tipo (migración nueva), sin valores de salud.
- [x] Recolector `garmin_health`, también en `sync --all`: de lo más
      reciente a lo más antiguo; volver a pedir los últimos días (sincronización tardía).
- [x] Permisos solo para el usuario en `health/` (0700) y ficheros (0600).
- [x] `verify`, `backup` y `status` conocen los ficheros nuevos.
- [x] Detalle archivado: «Recargar gráfico» en el móvil lo devuelve 7 días y
      entonces llega por la API; se trae con `--recheck`. El de años enteros
      queda para F-049.
- [x] Descargar el histórico disponible por la API: 4.153 días pedidos, 2.774
      con datos, en unas 7 h 35 min. El único fallo (un HTTP 400 en las
      comidas de un día) se resolvió al repetir. `verify`: 0 errores y 0 avisos.
- [x] README y DESARROLLO: documentar el recolector y el esquema v4; corregir que la Personal API solo documenta actividades.

### F-051 · Réplica de los datos en un bucket S3
- Estado: implementada · Creada: 2026-12-26 · Origen: conversación
- Cerrada: 2026-12-30 · Rama: `feature/F-050-notificaciones` · Commit: `e098694`

Decidido (2026-12-26): originales, BD y consolidados; `boto3` como
dependencia opcional; automática tras cada sync.
- [x] Comando `s3`, sección `[s3]` y `trail-harvest-s3.service`.
- [x] Probar con el bucket real e instalar la unidad (2026-12-30): primera
      subida, 8.522 ficheros y la BD en unos 2 min; la segunda, solo su log.
      Restaurada en otra carpeta: `verify` sin errores y originales idénticos.

### F-053 · Avisar si falla la réplica en S3
- Estado: implementada · Creada: 2026-12-30 · Origen: F-051
- Cerrada: 2026-12-30 · Rama: `feature/F-053-aviso-fallo-s3` · Commit: `549ba6c`

Si la subida falla una y otra vez, la copia se queda anticuada sin que nadie
lo sepa. Decidido (2026-12-30): aviso propio, por los canales de `[notify]`,
solo si falla y con el motivo.
- [x] `s3` avisa al fallar; no con `--dry-run`, Ctrl+C u otra réplica en marcha.
- [x] Probar con un fallo real: bucket inexistente, 2026-12-30.
- [x] Integrar en `main`.

### F-052 · Resumen de lo nuevo y de los totales en las notificaciones
- Estado: implementada · Creada: 2026-12-30 · Origen: conversación
- Cerrada: 2026-12-31 · Rama: `feature/F-052-resumen-en-avisos` · Commit: `f6d0f6b`

Que el aviso diga, además de cuántas novedades hay, qué suman y cómo quedan
los totales. Decidido (2026-12-30): totales y variación en vez de una línea
por partida o actividad; sin datos de salud, por privacidad; opcional
(`summary = true` en `[notify]`) y desactivado por defecto.
- [x] Actividades: número, distancia y tiempo, de lo nuevo y del total.
- [x] Ajedrez: victorias, derrotas y tablas, y cambio de puntuación por ritmo.
- [x] Integrar en `main`, activarlo y comprobar un aviso real: 2026-12-31, con
      una partida nueva (aún sin actividades nuevas).

### F-054 · Avisar también de los fallos que hoy pasan en silencio
- Estado: implementada · Creada: 2026-12-31 · Origen: auditoría (R-08)
- Cerrada: 2026-12-31 · Rama: `feature/F-054-avisos-en-silencio` · Commit: `2442a47`

Hoy solo avisan `sync` y `s3`. Si `consolidate` falla o se niega, o si
`config.toml` no es válido, solo queda en el log. Tampoco se nota si
trail-harvest deja de ejecutarse.
- [x] Aviso si falla `consolidate`.
- [x] Aviso si la configuración no es válida, por los canales con credenciales.
- [x] Recordar en el aviso que hace más de 30 días (`verify_days`) que no se
      pasa `verify`. No se lanza solo.
- Fuera del alcance (decisión del usuario): vigilar que trail-harvest se
  ejecute y que el propio aviso funcione.
- [x] Integrar en `main`.

### F-055 · Carpeta de datos legible solo por su usuario
- Estado: implementada · Creada: 2026-12-31 · Origen: auditoría (R-11)
- Cerrada: 2026-12-31 · Rama: `feature/F-055-carpeta-privada` · Commit: `e37aed0`

Salud ya usa `0600`, pero los recorridos, la BD y los logs dependen de la
`umask`: con la habitual (022), otros usuarios del equipo pueden leerlos.
- [x] Crear la carpeta de datos con `0700`.
- [x] Que `verify` lo compruebe. Las carpetas que ya existen no se cambian
      solas: `verify` avisa y da el comando.
- [x] Integrar en `main`.

### F-056 · Comprobar el contenido de la réplica en S3
- Estado: implementada · Creada: 2026-12-31 · Origen: auditoría (R-14)
- Cerrada: 2026-12-31 · Rama: `feature/F-056-verificar-s3` · Commit: `6b4abc0`

La réplica se fía de `index.json` y del tamaño: no ve un objeto cambiado desde
fuera con el mismo tamaño.
- [x] En cada réplica, comparar el ETag del listado: un aviso por cambio, y se
      vuelve a subir el bueno. Los logs no avisan.
- [x] `s3 --verify`: descargar todo y comprobar que se puede recuperar.
- [x] Recordarlo en el aviso a los 180 días (`s3_verify_days`). No se lanza solo.
- [x] Integrar en `main`.

### F-042 · Integración continua (GitHub Actions)
- Estado: descartada · Creada: 2026-12-23 · Origen: revisión técnica externa
- Cerrada: 2026-12-31
- Motivo: GitHub es una copia, no donde se trabaja. En su lugar,
  `scripts/check.sh` comprueba lo mismo en local antes de fusionar (F-057).

pytest en la matriz de Python que admite `pyproject.toml`, Ruff (lint y
formato), construcción e instalación de la rueda y prueba básica de la
CLI. Permisos mínimos, sin secretos ni red hacia los proveedores. Antes,
medir la cobertura de partida (sin umbral impuesto). GitHub es un espejo
que se actualiza a mano (`origin` es el servidor propio).

### F-058 · Avisar si un dato guardado no coincide con lo que dice la web
- Estado: implementada · Creada: 2026-12-31 · Origen: conversación (B-022)
- Cerrada: 2026-12-31 · Rama: `feature/F-058-datos-distintos`, `feature/F-058-garmin-strava` · Commit: `653846d`, `51fb9dd`, `6b5ea2f`

Un apartado propio en el aviso de `sync` (Telegram y correo), separado de los
fallos. Decidido (2026-12-31): se envía aunque no haya novedades, una sola vez
por diferencia, y no cuenta como fallo. Se conserva siempre lo guardado.
- [x] Partidas de Chess.com, Lichess y FICS, solo las que se vuelven a pedir.
- [x] Chess.com: que el fichero del mes tampoco cambie una partida guardada.
- [x] Garmin y Strava: fecha, distancia y duración, con aviso. El nombre y el
      deporte se actualizan sin avisar: se corrigen en la web. Cada fuente se
      compara solo consigo misma, esté o no enlazada. Los datos de salud
      quedan fuera.
- [x] Integrar en `main`.

### F-057 · Instalación reproducible y versiones publicadas
- Estado: implementada · Creada: 2026-12-31 · Origen: auditoría (R-15)
- Cerrada: 2026-12-31 · Rama: `docs/changelog`, `feature/F-057-instalacion-y-comprobacion` · Commit: `49feff1`, `3d7c38d`

Las dependencias solo tienen versión mínima y no hay etiquetas ni versiones
publicadas. La parte de CI está en F-042.
- [x] `constraints.txt`, con las versiones probadas de las dependencias.
- [x] Etiquetas `v0.1.0` a `v0.7.0` sobre los commits de cada etapa, y
      `CHANGELOG.md`. Regla: `0.x.y`, `x` con función nueva o cambio de
      esquema, `y` solo con arreglos.
- [x] Integrar en `main` y publicar `v0.8.0` (con su número en
      `pyproject.toml`) tras una ejecución real con todo junto.
- [x] `scripts/check.sh`: linter, tipos y pruebas; con `--clean`, instalando
      antes en un entorno nuevo.

## Bugs

Detectados y corregidos durante el desarrollo, antes del commit indicado.

### B-001 · El dry-run creaba ficheros `-wal`/`-shm` junto a la BD
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `938fbed`
- Síntoma: tras un `--dry-run` aparecían `trail-harvest.db-wal` y `-shm`.
- Causa: en modo WAL, SQLite crea esos ficheros incluso con una conexión de
  solo lectura.
- Corrección: abrir con `mode=ro&immutable=1` cuando no hay `-wal` (no hay
  ningún escritor activo).

### B-002 · `--full` interrumpido informaba de 0 actividades nuevas
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `938fbed`
- Síntoma: si el listado `--full` se cortaba, el resumen decía `Nuevas: 0`
  aunque ya se habían guardado páginas.
- Corrección: `result.found` se actualiza tras cada commit de página.

### B-003 · El filtro de logs no ocultaba `Authorization: ApiKey …`
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `938fbed`
- Causa: el patrón solo contemplaba `Bearer`.
- Corrección: redactar también `ApiKey …` y las claves `api_key=`.

### B-004 · Tracebacks de `BrokenPipeError` con `sync … | head`
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `938fbed`
- Corrección: `logging.raiseExceptions = False`.

### B-005 · Cada enfriamiento multiplicaba las pausas por 4 en vez de por 2
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `017094b`
- Causa: tras un enfriamiento, el primer 429 del nuevo ciclo volvía a frenar.
- Corrección: cada llamada frena una vez por el primer 429, más una por
  enfriamiento.

### B-006 · Los enfriamientos contaban como bloqueos nuevos en el resumen
- Cerrada: 2026-12-12 · Rama: `main` · Commit: `017094b`
- Corrección: `slow_down(new_block=False)` en los enfriamientos.

### B-007 · El log de FICS contaba como nuevas las partidas completadas por la web
- Cerrada: 2026-12-14 · Rama: `fix/B-007-fics-log-completadas` · Commit: `237018a`
- Síntoma: al volver la web tras el respaldo por GameBot, el log del año decía
  `2026: 2 partidas, +2 nuevas` aunque no había ninguna nueva (eran 2
  completadas; el resumen sí decía `Nuevas encontradas : 0`).
- Cómo reproducirlo: prueba de punta a punta de F-032 (web caída, GameBot,
  web de vuelta).
- Causa: `_year` añadía las partidas de GameBot a la lista `new` antes de
  escribir el log.
- Corrección: se pasan a `_store` en una lista aparte; test en
  `test_fics_gamebot.py`.

### B-008 · Falso positivo de duplicado en la ventana ampliada de Strava → Garmin
- Cerrada: 2026-12-23 · Rama: `fix/B-008-ventana-ampliada` · Commit: `cbc1aae`

- Síntoma: una actividad de Strava grabada con un Garmin se enlaza con otra
  actividad de Garmin distinta y no se descarga.
- Cómo reproducirlo: Garmin tiene solo una sesión de fuerza de 5 min a las
  18:30; Strava lista un `Ride` de 60 min a las 18:41 con
  `garmin_ping_<n>` (el ciclismo de Garmin aún no está en la BD: Garmin
  falló y `sync --all` siguió, o Strava se lanzó antes) →
  `find_garmin_duplicate` devuelve la de fuerza (`start_time`).
- Causa: con origen Garmin la ventana pasa a ±15 min y se acepta el
  candidato más cercano sin mirar duración, tipo ni si hay otro candidato.
  Un enlace erróneo es permanente: `relink` solo revisa exclusivas con
  carpeta. En los datos reales hay 8 pares fuerza → ciclismo en sala a
  menos de 15 min (hoy enlazados bien por `garmin_push_<id>`).
- Corrección: fuera de las reglas fuertes (mismo segundo; ±60 s con la
  misma duración), la ventana ampliada exige la misma familia de deporte
  (`sport_family`: natación, remo/kayak, ciclismo, carrera, caminata,
  fuerza) y que sea la única actividad de Garmin en la ventana; si no, la
  de Strava se descarga. 30 tests en `test_strava_sync.py` (26 de la tabla
  de familias con los tipos reales); README y DESARROLLO (`317f2a3`). Con
  la copia de la BD real: los 868 enlaces salen iguales y ninguna
  exclusiva cambia. Ninguna actividad real estaba afectada: los 6 enlaces
  que usaban la ventana son nataciones sin otro candidato.

### B-009 · Se enlaza con una actividad de Garmin sin original descargado
- Cerrada: 2026-12-23 · Rama: `fix/B-009-enlace-sin-original` · Commit: `16344a9`

- Síntoma: la actividad de Strava queda `done` sin descargar aunque la de
  Garmin nunca se descargó: no queda ninguna copia.
- Cómo reproducirlo: Garmin en `error` con 5 intentos (fuera de la cola) o
  `pending` → `find_garmin_duplicate` la devuelve igual (por hora o por
  `external_id`).
- Causa: `db.find_by_id` y `db.find_near_start` no miran `status` ni
  `files`.
- Corrección: `find_garmin_duplicate` solo acepta una actividad de Garmin
  `done` con algún original (`original_zip`/`fit`/`gpx`/`tcx`) `done` en
  `files` (`db.has_done_file`). Si no, la de Strava se descarga y `relink`
  la enlaza cuando llegue el original. Si el `external_id` nombra una de
  Garmin sin original, no se busca otra por hora. 4 tests
  (`test_strava_sync.py`, `test_strava_relink.py`); README y DESARROLLO
  (`a8ec326`). Con la copia de la BD real: los 868 enlaces salen iguales y
  ninguna de las 334 exclusivas cambia.

### B-010 · `consolidate` sustituye un `chess.pgn` válido por uno vacío
- Cerrada: 2026-12-23 · Rama: `fix/B-010-consolidate-vacio` · Commit: `c60a8ee`

- Síntoma: `chess.pgn` pasa a 0 bytes y el comando sale con código 0.
- Cómo reproducirlo: `chess.pgn` válido y una BD vacía, de esquema v2 (sin
  `chess_games`) o v3 sin partidas (p. ej. restaurada de una copia antigua)
  → `consolidate`.
- Causa: `consolidate_chess` solo se salta el fichero si no hay partidas
  **y** no existe; si existe, `write_if_changed` lo reescribe. Tampoco hay
  protección ante una reducción grande del número de partidas, y una BD
  corrupta (`sqlite3.DatabaseError`) acaba en traceback.
- Corrección: `consolidate` cuenta las partidas del fichero existente
  (`PlatformGameId`, o `Event` si es ajeno) y se niega a sustituirlo por
  otro con menos (código 1, el fichero se conserva), también con `--full`
  y en dry-run; `--allow-shrink` permite una reducción legítima. Una BD
  ilegible acaba en código 1 sin traceback. 9 tests en
  `test_consolidate.py`; README y DESARROLLO (`18fb1f2`). Comprobado que el
  `chess.pgn` real lleva una `PlatformGameId` por partida (2.813).

### B-011 · El error de un solo tipo de dato para toda la salud de Garmin
- Cerrada: 2026-12-29 · Rama: `fix/B-011-salud-error-por-tipo` · Commit: `522cd27`

- Síntoma: desde el 2026-12-27, `garmin-health` acaba con código 75 y no
  guarda nada: ni sueño, ni pulsaciones, ni pasos.
- Cómo reproducirlo: que un tipo responda siempre 5xx. Caso real:
  `nutrition-service` da HTTP 500 para cualquier fecha, también las que antes
  respondía sin datos; los demás tipos probados responden bien.
- Causa: el 403 y los errores 4xx ya se trataban por tipo, pero al agotarse
  los reintentos de un 5xx `RetriesExhaustedError` salía de `Fetcher` y
  paraba la ejecución antes de guardar el día.
- Corrección: ese tipo queda pendiente, no se vuelve a pedir en la ejecución
  y se sigue con los demás. Se para si caen 3 seguidos sin ninguna respuesta
  entre medias o si Garmin limita. El resumen de `sync`, y con él la
  notificación, dice qué tipos quedan pendientes. No se excluye ningún tipo
  (decisión del usuario). 5 tests.

### B-012 · El resumen llama «fallidos» a días de salud casi completos
- Cerrada: 2026-12-29 · Rama: `fix/B-012-texto-resumen-salud` · Commit: `2c21f16`

- Síntoma: el aviso de `sync` dice «3 nuevas, 3 descargadas, 8 fallidas» y
  parece que faltan 8 días; solo les falta la nutrición (B-011).
- Causa: el texto es el de actividades y partidas, que se descargan o fallan
  enteras. En `garmin-health` se cuentan días, que pueden quedar a medias.
- Corrección: solo para `garmin-health`, «3 días nuevos, 8 días incompletos
  (falta: food)», en el resumen de `sync`, la notificación y `status`. Los
  recuentos de la BD no cambian.

### B-013 · `s3` sustituye la BD de la réplica por una con menos datos
- Cerrada: 2026-12-30 · Rama: `fix/B-013-replica-bd-reducida` · Commit: `0f99aba`

- Síntoma: la BD de la réplica pasa a tener menos datos, el comando sale con
  código 0 y no se envía ningún aviso.
- Cómo reproducirlo: una réplica correcta; después, una BD local vacía o
  recreada, con el esquema actual → `s3`.
- Causa: `validate_db` solo comprueba que la BD es íntegra y tiene el esquema
  esperado. `_replicate` no compara sus recuentos con los de la última subida.
- Corrección: `index.json` guarda los recuentos de la BD subida por tabla y
  fuente; si alguno baja, no se sustituyen ni la BD ni los ficheros ya subidos,
  solo se suben los nuevos, el código es 1 y el aviso (F-053) dice qué falta.
  No cuentan `files` (baja al volver a descargar), `sync_runs` ni
  `sync_state`. Con un índice sin recuentos se compara con la BD del bucket.
  `--allow-shrink` permite una reducción legítima, como en `consolidate`
  (B-010). 9 tests. Comprobado leyendo el bucket real, sin escribir en él: la
  BD real pasa y una copia con 7 partidas menos se rechaza, con su aviso
  enviado por Telegram.
- Fuera del alcance de trail-harvest (decidido 2026-12-30): la gestión del
  bucket (versionado, política de ciclo de vida, clase de almacenamiento). Es
  de quien lo administra.

### B-014 · El listado incremental no ve actividades antiguas subidas tarde
- Cerrada: 2026-12-31 · Rama: `fix/B-014-actividades-subidas-tarde` · Commit: `da44a51`

- Síntoma: una actividad anterior a la última conocida no se descarga, y nada
  lo avisa.
- Cómo reproducirlo: sincronizar; subir después a Garmin o a Strava una
  actividad más antigua (un reloj que sincroniza tarde, una importación) →
  `sync` encuentra 0 nuevas. `sync --full` sí la trae.
- Causa: sin `--full`, el listado de Garmin y el de Strava paran en la primera
  actividad conocida.
- Corrección: Garmin y Strava vuelven a mirar los 30 días anteriores a la
  última actividad conocida (`OverlapWindow`), y paran al salir de esa
  ventana aunque no conozcan la actividad. Se cuentan desde la última
  conocida, no desde hoy. Con más retraso sigue haciendo falta `--full`; está
  en el README. 9 tests nuevos.

### B-015 · La BD copiada puede citar ficheros que no están en la copia
- Cerrada: 2026-12-31 · Rama: `fix/B-015-B-016-copias-completas` · Commit: `b6df970`

- Síntoma: `backup` y `s3` salen con código 0, pero su BD registra un fichero
  que no se copió. La copia siguiente lo corrige.
- Cómo reproducirlo: que `sync` registre un fichero entre el plan y la
  instantánea de la BD.
- Causa: el plan de ficheros se hace antes que la instantánea, y `sync` no
  comparte lock con las copias.
- Corrección: `backup` y `s3` copian primero la BD, leen de ella los sha256 y
  miran después los ficheros. Lo que llegue a mitad puede sobrar en la copia,
  pero la BD copiada no cita nada que falte. 2 tests nuevos.

### B-016 · `backup` y `s3` no avisan si falta un original registrado
- Cerrada: 2026-12-31 · Rama: `fix/B-015-B-016-copias-completas` · Commit: `b6df970`

- Síntoma: falta en disco un fichero que la BD da por descargado y la copia
  sale con código 0. `verify` sí lo detecta, pero no se ejecuta solo.
- Cómo reproducirlo: borrar un original registrado → `backup` o `s3`.
- Causa: el plan recorre el disco y no lo compara con la lista de ficheros
  registrados.
- Corrección: `backup` y `s3` comparan el disco con todo lo que cita la BD
  (también los ficheros mensuales de ajedrez), nombran lo que falta, dicen si
  la copia lo tiene y salen con código 1. Lo demás se copia igual. 4 tests
  nuevos.

### B-017 · Una respuesta mala de Chess.com sustituye el fichero mensual bueno
- Cerrada: 2026-12-31 · Rama: `fix/B-017-respuesta-mala-chesscom` · Commit: `d4fd7b5`

- Síntoma: el fichero en bruto del mes queda ilegible o vacío. Las partidas
  siguen en la BD. Si el mes llega vacío, el código es 0.
- Cómo reproducirlo: un mes ya descargado que responda HTTP 200 con HTML, o
  con `{"games":[]}`.
- Causa: `_store` escribe la respuesta sin comprobar que se lee y que no
  pierde partidas.
- Corrección: una respuesta ilegible, o a la que le falta alguna partida que
  el fichero ya tenía, no lo sustituye: cuenta como fallo (código 1) y el mes
  se reintenta. Las partidas nuevas que traiga sí entran en la BD. 6 tests
  nuevos.

### B-018 · Strava se da por duplicada de Garmin sin comparar el deporte
- Cerrada: 2026-12-31 · Rama: `fix/B-018-deporte-distinto` · Commit: `4021337`

- Síntoma: dos actividades distintas que empiezan a la vez se enlazan, y la de
  Strava no se descarga. No se conoce ningún caso real.
- Cómo reproducirlo: una carrera en Garmin y una salida en bici en Strava, con
  menos de 2 s entre los inicios, o de 60 s si la duración es parecida o
  desconocida.
- Causa: solo la ventana de ±15 min exige el mismo deporte (B-008).
- Revisión (2026-12-31): de los 322, 321 son del mismo deporte y el otro es
  tenis/`other` con igual inicio, duración y distancia. Todos correctos.
- Corrección: por hora no se enlazan dos deportes conocidos de familias
  distintas, ni con el mismo segundo; la de Strava se descarga. Por
  `external_id` no cambia nada. 7 tests nuevos.

### B-019 · `s3` sube la BD aunque un fichero local no se haya podido leer
- Cerrada: 2026-12-31 · Rama: `fix/B-019-B-020-copias-fallos` · Commit: `e6fe389`

- Síntoma: la BD del bucket cita un fichero que no está. El código es 1 y se
  avisa.
- Cómo reproducirlo: un error de lectura en un original que aún no está en el
  bucket.
- Causa: un `OSError` local no para la réplica, a diferencia de un error de
  S3; contradice la garantía escrita en `s3.py`.
- Además: si el fichero ya no se podía leer al hacer el plan, `backup` y `s3`
  se paraban enteros y no copiaban nada.
- Corrección: un fichero ilegible se nombra, se dice si la copia lo tiene, se
  copia lo demás (también la BD, como en B-016) y el código es 1. Corregida la
  garantía escrita en `s3.py`. 3 tests nuevos.

### B-020 · Un disco lleno puede dejar el espejo de `backup` sin un fichero
- Cerrada: 2026-12-31 · Rama: `fix/B-019-B-020-copias-fallos` · Commit: `e6fe389`

- Síntoma: falta un fichero en `files/` y `sha256sum -c` falla. La versión
  anterior está en `versions/` y la siguiente copia lo corrige.
- Cómo reproducirlo: que el disco se llene al sustituir un fichero que ha
  cambiado.
- Causa: la versión anterior se mueve antes de escribir la nueva; el README
  dice que un disco lleno no deja nada a medias.
- Corrección: la versión anterior se copia a `versions/` en vez de moverse, y
  el fichero nuevo la sustituye de una vez. 1 test nuevo.

### B-021 · Un día de salud antiguo sin respuesta no se vuelve a pedir
- Cerrada: 2026-12-31 · Rama: `fix/B-021-salud-no-disponible` · Commit: `bf8aa53`

- Síntoma: un dato queda como `no_data` o `unavailable` aunque Garmin lo
  tenga. `--recheck` lo resuelve; lo ya guardado está protegido.
- Cómo reproducirlo: que Garmin responda vacío o 403 al pedir un día antiguo,
  y que después responda bien.
- Causa: los días ya cerrados no se repasan, sea cual sea el motivo por el que
  falta el dato.
- Corrección: lo denegado (`unavailable`, 403) se vuelve a pedir cuando Garmin
  da acceso a ese tipo, después de lo pendiente y sin pasar de `--limit`. Lo
  vacío (`no_data`) sigue siendo definitivo (decidido 2026-12-31): no es un
  error, y los días reales son de antes de tener el reloj (2015–2019). 1 test
  nuevo.

### B-022 · FICS: el fichero y la BD pueden tener jugadas distintas
- Cerrada: 2026-12-31 · Rama: `fix/B-022-fics-jugadas` · Commit: `e2e4e76`

- Síntoma: el PGN mensual tiene la versión nueva de una partida y la BD, la
  anterior. `verify` no lo ve.
- Cómo reproducirlo: que ficsgames.org devuelva la misma partida con otras
  jugadas.
- Causa: `merge_pgn` sustituye por identificador y la BD ignora las conocidas;
  `verify` solo compara identificadores.
- Corrección: manda la versión guardada, en la BD y en el fichero, y queda un
  aviso en el log (decidido 2026-12-31); las de GameBot se siguen sustituyendo
  por las de la web. `verify` compara el contenido (`chess.raw_differs`). 2
  tests nuevos. El aviso por Telegram y correo, en F-058.

### B-023 · Dos recolectores a la vez no pueden crear o migrar la BD
- Cerrada: 2026-12-31 · Rama: `fix/B-023-crear-bd-a-la-vez` · Commit: `6756768`

- Síntoma: uno falla con «table activities already exists». No se dañan datos,
  y `sync --all` no lo sufre porque va en orden.
- Cómo reproducirlo: lanzar a mano dos recolectores sobre una BD nueva o de un
  esquema anterior.
- Causa: cada recolector tiene su lock, y `migrate` lee la versión antes de
  abrir la transacción.
- También: `database is locked` al pasar a WAL a la vez.
- Corrección: `BEGIN IMMEDIATE` y volver a leer la versión dentro; el paso a
  WAL se reintenta. Con cuatro procesos a la vez, de 42 fallos en 60 intentos a
  0 en 240. 3 tests nuevos.

### B-024 · Un fichero de ajedrez dañado sustituye al bueno en las copias
- Cerrada: 2027-01-01 · Rama: `fix/B-024-ajedrez-copias` · Commit: `d9a6808`

- Síntoma: `s3` y `backup` copian un fichero mensual de ajedrez dañado encima
  del bueno, con código 0 y sin avisar. Las partidas siguen en la BD; el
  fichero bueno queda en `versions/` y, si el bucket tiene versionado, en él.
- Cómo reproducirlo: una copia correcta; vaciar o cortar un fichero de
  `chess/` → `s3` o `backup`. `verify` sí lo ve, pero no se lanza solo.
- Causa: esos ficheros cambian con cada partida y no tienen sha256 en la BD,
  así que el daño parece un cambio normal. B-013 solo protegió la BD.
- Corrección: antes de copiarlo se comprueba que tiene las partidas que la BD
  le asigna (de FICS, también su PGN). Si no, se conserva el bueno, se nombra
  en cada copia hasta que se arregle y el código es 1. 33 tests nuevos.
