# Guía de iniciación

Para quien no conoce trail-harvest: qué hace, cómo se pone en marcha la
primera vez y qué casos cubre. Los detalles de cada comando (todas las
opciones, códigos de salida, formato de los datos) están en el
[README](../README.md); aquí solo lo necesario para empezar.

---

## 1. Qué hace

Tus entrenamientos están en Garmin Connect o en Strava, y tus partidas de
ajedrez en Lichess, Chess.com o FICS. Son tuyos, pero viven en servidores
ajenos: si una plataforma cierra, cambia sus condiciones o pierdes la
cuenta, se van con ella.

**trail-harvest trae una copia de esos datos a tu propio equipo y la
mantiene al día.** Es una aplicación personal, de línea de comandos, que se
ejecuta en tu PC o en un servidor tuyo (también uno en la nube).

- **Guarda los originales tal como los da cada plataforma** (por ejemplo,
  el fichero FIT de tu reloj Garmin) y un índice en una base de datos SQLite
  para saber qué tienes.
- **Solo descarga lo que falta.** La primera vez trae todo el historial;
  las siguientes, solo lo nuevo.
- **Nunca borra nada** de lo descargado.
- **No sube tus datos a ningún sitio.** Solo habla con las plataformas para
  leer tu cuenta, respetando sus límites de uso.

Lo que **no** es: no es una aplicación para ver gráficas ni analizar tus
entrenamientos. Es el almacén. Lo que guarda está en formatos abiertos
(FIT, GPX, JSON, PGN, SQLite) que puedes abrir con otros programas.

### Cinco ideas que conviene saber desde el principio

1. **Todo va a una carpeta de datos** (en esta guía,
   `~/datos/trail-harvest`). Usa siempre la misma para todas las fuentes.
2. **Se puede cortar y relanzar.** Si se corta la red, apagas el equipo o
   pulsas Ctrl+C, vuelve a lanzar el mismo comando: sigue donde se quedó.
3. **`--dry-run` enseña lo que haría sin escribir nada.** Úsalo siempre la
   primera vez.
4. **Si Garmin Connect envía tus actividades a Strava, Garmin va antes.**
   En ese caso casi todas tus actividades de Strava son copias de las de
   Garmin. trail-harvest las reconoce y no las descarga dos veces, pero solo
   si Garmin ya está sincronizado. Si no usas las dos plataformas así, no
   pasa nada: [más abajo](#cómo-se-relacionan-garmin-y-strava) está cada caso.
5. **Las claves y contraseñas no se guardan en la carpeta de datos**, sino
   en `~/.config/` con permisos solo para ti, y nunca se escriben en los
   logs.

---

## 2. Primer uso, paso a paso

### Lo que necesitas

- Linux (o macOS) con **Python 3.12 o superior**.
- Una cuenta en al menos una de las plataformas: Garmin Connect, Strava,
  Lichess, Chess.com o FICS.
- Espacio en disco: unos cientos de megas para varios años de
  entrenamientos.

### Paso 1. Instalar

```bash
git clone https://github.com/alidhaey/trail-harvest.git
cd trail-harvest
python3 -m venv .venv
.venv/bin/pip install -c constraints.txt -e .
```

(Si `.venv/bin/pip` no existe, el README explica la alternativa en
*Instalación*.)

En los ejemplos de esta guía se usan dos variables para acortar los
comandos. Defínelas en cada terminal nueva, desde la carpeta `trail-harvest`:

```bash
PY=.venv/bin/python
DATA=~/datos/trail-harvest      # tu carpeta de datos (se crea sola)
```

### Paso 2. Conectar tus cuentas (solo las que uses)

Cada plataforma se conecta una sola vez. Ninguno de estos comandos pide la
contraseña como argumento: la preguntan sin mostrarla.

| Plataforma | Qué necesitas | Comando |
|---|---|---|
| Garmin Connect | Una clave de la *Personal API*, que se crea en tu cuenta de Garmin | `$PY -m trail_harvest.collectors.garmin api-key` |
| Strava | Una «app» propia creada en strava.com/settings/api (gratis, dos minutos) | `$PY -m trail_harvest.collectors.strava auth --client-id TU_CLIENT_ID` |
| Lichess | Un token sin permisos, creado en tu cuenta de Lichess (así sabe tu usuario; sin él hay que dar `--user` en cada sync y `sync --all` no puede lanzarlo) | `$PY -m trail_harvest.collectors.lichess token` |
| Chess.com | Solo tu nombre de usuario | `$PY -m trail_harvest.collectors.chesscom user TU_USUARIO` |
| FICS | Solo tu nombre de usuario | `$PY -m trail_harvest.collectors.fics user TU_USUARIO` |

El README explica cada caso paso a paso: dónde se crea la clave de Garmin,
qué casilla marcar en Strava para incluir tus actividades privadas, etc.

### Paso 3. Mirar antes de descargar

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --since 2026-12-01 --dry-run
```

Enseña qué actividades descargaría desde esa fecha. **No escribe nada**: ni
ficheros, ni base de datos, ni log.

### Paso 4. Una primera descarga pequeña

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --since 2026-12-01 --limit 2 -v
ls -R $DATA/garmin | head -20
```

Descarga solo dos actividades y muestra dónde han quedado. Si el comando
termina sin errores (`echo $?` da `0`), todo está bien conectado.

### Paso 5. Traer todo el histórico

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --full
$PY -m trail_harvest sync --all --data-dir $DATA
```

El primero recorre **todo** tu historial de Garmin (`--full`; sin esa
opción, Garmin solo busca lo nuevo desde la última actividad conocida). El
segundo lanza el resto de fuentes, una detrás de otra, y a partir de ahí es
el único comando que necesitas para ponerte al día.

La primera vez puede tardar horas si tienes años de actividades: va
despacio a propósito para no saturar a las plataformas. Si se corta, vuelve
a lanzar el mismo comando.

Si no usas Garmin, sáltate el primer comando. Si solo usas algunas fuentes,
nómbralas: `sync strava lichess --data-dir $DATA`.

### Paso 6. Ver cómo ha quedado

```bash
$PY -m trail_harvest status --data-dir $DATA
```

Un resumen en menos de un segundo: cuántas actividades y partidas tienes,
cuándo fue la última sincronización y si algo requiere tu atención.

---

## 3. Casos que cubre

### Guardar todas tus actividades de Garmin

```bash
$PY -m trail_harvest.collectors.garmin sync --data-dir $DATA --full
```

Recorre todo tu historial de Garmin Connect y guarda, de cada actividad, el
**fichero original de tu reloj** (FIT) y su resumen. Saca unas 350–400
actividades por hora; mil actividades, unas 3 horas. Si Garmin pide que
vaya más despacio, frena solo.

Resultado: una carpeta por actividad, ordenada por año y mes.

```
~/datos/trail-harvest/garmin/activities/2026/12/<id>/
├── original.fit      # lo que grabó tu reloj
└── summary.json      # distancia, tiempo, tipo de deporte…
```

### Guardar tus actividades de Strava

```bash
$PY -m trail_harvest.collectors.strava sync --data-dir $DATA
```

Lista todo tu historial de Strava y descarga de cada actividad el detalle,
el recorrido GPS (como GPX), las vueltas y las series de pulso, cadencia,
etc. Si una actividad es copia de otra de Garmin que ya tienes, la
**enlaza** en vez de descargarla otra vez (ver el apartado siguiente).

Strava no entrega el fichero original que grabó el dispositivo, solo esos
datos: el GPX se genera a partir de ellos.

Strava limita a unas 330 actividades descargadas al día. Si tienes más, el
comando para solo y se termina en días siguientes.

### Cómo se relacionan Garmin y Strava

trail-harvest está pensado para un caso concreto: **un reloj Garmin y
Garmin Connect con permiso para enviar cada actividad a Strava**. Así, la
misma actividad está en las dos plataformas, y la copia buena es la de
Garmin, porque guarda el fichero original del reloj. Por eso Garmin se
sincroniza primero y las copias de Strava solo se enlazan.

Pero esa relación no tiene por qué existir. Cada combinación funciona:

| Tu caso | Qué hace trail-harvest |
|---|---|
| Garmin envía tus actividades a Strava | Guarda el original de Garmin y enlaza la copia de Strava sin descargarla. Lo que llegó a Strava por otra vía (otro reloj, la app del móvil) se descarga. Sincroniza Garmin antes. |
| Solo usas Strava (sin Garmin, o con otro reloj) | No conectes Garmin. Todo se descarga desde Strava y el orden no importa. |
| Solo usas Garmin | No conectes Strava. |
| Usas las dos, pero sin conexión entre ellas | Cada plataforma guarda sus actividades por separado: no hay copias que enlazar. |

**Un caso a tener en cuenta:** si grabas la misma sesión con dos
dispositivos a la vez (un Garmin y otro reloj que sube a Strava) y
empiezan en el mismo segundo, o casi a la vez y con la misma duración,
trail-harvest las toma por la misma actividad y no descarga la de Strava.
El README explica las reglas exactas (sección *Strava*, «Duplicados de
Garmin»).

### Guardar tus partidas de ajedrez y reunirlas en un solo PGN

```bash
$PY -m trail_harvest sync lichess chesscom fics --data-dir $DATA
$PY -m trail_harvest consolidate --data-dir $DATA
```

El primer comando trae todas tus partidas de cada plataforma. El segundo
crea `consolidate/chess.pgn`: **todas tus partidas juntas en un único
fichero**, ordenadas por fecha, listas para abrir en cualquier programa de
ajedrez. Cada partida indica de qué plataforma viene.

`consolidate` solo lee lo descargado: si borras el PGN, se vuelve a generar
sin pedir nada a las plataformas.

### Mantenerlo todo al día sin acordarte

Con systemd (el sistema de servicios de Linux), trail-harvest se ejecuta
solo **5 minutos después de encender el equipo** y, si sigue encendido,
**cada día a las 13:00**: sincroniza todas las fuentes y regenera el PGN. Se instala una vez:

```bash
mkdir -p ~/.config/systemd/user
cp -i deploy/systemd/trail-harvest* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable trail-harvest.timer
loginctl enable-linger "$USER"
```

Los ficheros del repositorio son ejemplos; los que se usan son tus copias,
en `~/.config/systemd/user/`. Si el repositorio o tus datos no están en
`~/repositorios/trail-harvest` y `~/datos/trail-harvest`, corrige las rutas en
las copias. Empieza a funcionar en el siguiente arranque.

La hora se puede cambiar (ver [más abajo](#4-en-un-pc-o-en-un-servidor)).

### Recibir un aviso cuando haya novedades o fallos

Al terminar cada `sync`, también la automática, trail-harvest puede enviarte
un resumen por Telegram. Se configura una vez:

**1. Crea un bot.** En Telegram, abre **@BotFather** (el de la marca de
verificación), envía `/newbot` y responde a sus dos preguntas:

| Pide | Requisitos | Ejemplo |
|---|---|---|
| Nombre: el que se ve en el chat | Libre; se puede cambiar después | `Trail Harvest` |
| Usuario: el del bot, no el tuyo | Único en Telegram, de 5 a 32 letras sin tilde, números o `_`; termina en `bot`; sin `@` | `mi_trail_harvest_bot` |

Te dará un **token**. Es como una contraseña: quien lo tenga controla el
bot. Si se te escapa, `/revoke` en @BotFather lo anula y crea otro.

**2. Conéctalo.** Pega el token (no se ve al pegarlo), escribe cualquier
mensaje a tu bot cuando se te pida y confirma el chat:

```bash
$PY -m trail_harvest notify telegram
```

Te llega un mensaje de prueba, y solo entonces se guarda la configuración.

**¿Prefieres recibirlo en un grupo o un canal que ya tienes?**

- **Grupo:** agrega el bot como miembro. Cuando el comando te pida escribirle,
  envía `/start` en el grupo y confirma ese chat.
- **Canal:** agrega el bot como administrador, con permiso para publicar, e
  indica el canal tú: `notify telegram --chat-id=@tu_canal`, o su
  identificador si es privado (un número que empieza por `-100`).

**3. Cómo se leen los avisos.** Solo llegan si se descargó algo o si falló
alguna fuente; si no hay nada que contar, no llega nada. Por ejemplo:

```
trail-harvest: 4 descargadas, fallos en garmin-health

✓ garmin: ok · 1 nuevas, 1 descargadas
✗ garmin-health: con fallos (se reintentarán) · 3 días nuevos, 8 días incompletos (falta: food)
```

Un día **incompleto** está guardado, salvo lo que se indica entre paréntesis
(aquí, las comidas), que se vuelve a pedir en la siguiente ejecución.

Si quieres saber también cuánto suman las novedades (kilómetros, victorias y
derrotas…) y cómo quedan tus totales, pon esto en
`~/.config/trail-harvest/config.toml`:

```toml
[notify]
summary = true
```

También puede avisar por correo (`notify email`). Eso, y cómo elegir cuándo
avisa, está en el
[README](../README.md#notificaciones-notify).

### Hacer una copia de seguridad en otro disco

```bash
$PY -m trail_harvest backup --data-dir $DATA --output /media/usb/trail-harvest-backup
```

Copia la base de datos y todos los originales a otro disco (un USB, un
NAS). La primera vez lo copia todo; después, solo lo nuevo. Nunca borra
nada del destino, y te avisa si el destino está en el mismo disco físico
que los datos (eso no protege de una avería del disco).

### Comprobar que todo está bien

```bash
$PY -m trail_harvest status --data-dir $DATA   # resumen rápido
$PY -m trail_harvest verify --data-dir $DATA   # comprobación a fondo
```

`verify` comprueba que cada fichero sigue ahí y no ha cambiado (con su
huella sha256), que la base de datos está sana y que coincide con lo que
hay en disco. Tarda unos segundos. Los dos comandos solo leen: no cambian
nada.

### Recuperar los datos tras un desastre

Si pierdes el disco, la copia de seguridad se restaura en una carpeta nueva
y se comprueba con `verify`. Los pasos exactos están en el README
(sección *Copia de seguridad*). Las claves de las plataformas no van en la
copia: se vuelven a conectar como en el [paso 2](#paso-2-conectar-tus-cuentas-solo-las-que-uses).

---

## 4. En un PC o en un servidor

trail-harvest funciona igual en los dos. Lo que cambia:

| | PC | Servidor (también en la nube) |
|---|---|---|
| Cuándo se ejecuta | Al encender y cada día a las 13:00 (el timer incluido) | Igual; casi siempre será la ejecución diaria |
| Conectar Strava | `auth` abre el navegador | `auth --manual`: te da una dirección para abrir en otro equipo |
| Conectar Garmin | `api-key` la pide por teclado | Igual (o por la entrada estándar, desde un gestor de contraseñas) |
| Copia de seguridad | A un USB o un NAS | A otro volumen, o a otro equipo montado como carpeta |

**Cambiar la hora de la ejecución diaria.** En tu copia,
`~/.config/systemd/user/trail-harvest.timer`, cambia la hora de `OnCalendar`:

```ini
OnCalendar=*-*-* 04:00
```

y aplica el cambio:

```bash
systemctl --user daemon-reload
```

**Privacidad en la nube.** En un servidor ajeno, el proveedor tiene acceso
físico al disco. Si te preocupa, usa un volumen cifrado para la carpeta de
datos.

---

## 5. Dónde quedan tus datos

```
~/datos/trail-harvest/
├── trail-harvest.db     # el índice: qué hay, de dónde viene, qué falta
├── garmin/              # originales de Garmin, una carpeta por actividad
├── strava/              # solo las actividades que no estaban en Garmin
├── chess/               # partidas en bruto, un fichero por mes y plataforma
├── consolidate/         # ficheros derivados, como chess.pgn (se regeneran)
└── logs/                # qué pasó en cada ejecución
```

Las claves y tokens están aparte, en `~/.config/` (permisos solo para ti).

---

## 6. Si algo sale mal

Cada comando termina con un código que dice qué pasó (`echo $?` justo
después). Los más habituales:

| Código | Qué significa | Qué hacer |
|---|---|---|
| 0 | Todo bien | Nada |
| 1 | Terminó, pero algo falló | Relanzar: lo que falló se reintenta |
| 3 | La sesión o la clave ya no valen | Volver a conectar esa cuenta (paso 2) |
| 4 | Ya hay otra ejecución en marcha | Esperar a que termine |
| 75 | La plataforma pide esperar (límite de uso) | Relanzar más tarde: el progreso está guardado |
| 130 | Interrumpido (Ctrl+C) | Relanzar cuando quieras |

El log de cada ejecución, con todo el detalle y sin contraseñas, está en
`~/datos/trail-harvest/logs/`.

---

## 7. Para seguir

- [README](../README.md): cada comando con sus escenarios y opciones, el
  fichero de configuración y el formato de los datos.
- [ROADMAP](../ROADMAP.md): qué hace la aplicación hoy y qué hará.
