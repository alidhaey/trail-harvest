# TODO

Lo que queda pendiente: funcionalidades, ideas y bugs abiertos, **por orden
de prioridad**, con su detalle y sus decisiones.

- Qué hace la aplicación y hacia dónde va, de un vistazo:
  [ROADMAP.md](ROADMAP.md).
- Lo ya cerrado, con fecha, rama y commit:
  [docs/HISTORIAL.md](docs/HISTORIAL.md).
- El diseño actual: [docs/DESARROLLO.md](docs/DESARROLLO.md).

## Cómo se usa este fichero

**Identificadores.** `F-NNN` para funcionalidades e ideas y `B-NNN` para
bugs. Se numeran en orden de creación y no se reutilizan.

**Estados**

| Estado | Significado |
|---|---|
| `idea` | Planteada, sin detalle. |
| `refinada` | Con diseño suficiente para implementarla. |
| `en espera` | Refinada, pero aparcada a propósito. |
| `en curso` | Se está implementando (indicar la rama). |
| `implementada` | Cerrada: hecha. Indicar fecha, rama y commit. |
| `dividida` | Cerrada: se refinó en entradas nuevas más concretas (`→ F-…`). |
| `descartada` | Cerrada: no se hará. Indicar el motivo. |

**Reglas**
- Una idea que se refina **no se edita hasta volverse otra cosa**: se cierra
  como `dividida` y se crean entradas nuevas, con `Origen: F-…`.
- Las abiertas van **por orden de prioridad**: la primera es la siguiente.
  El orden lo decide el usuario.
- Al cerrar una entrada se completa con fecha, rama y commit y se mueve, tal
  cual, al final de su sección en [docs/HISTORIAL.md](docs/HISTORIAL.md);
  su estado se actualiza en [ROADMAP.md](ROADMAP.md). No se borra nada.
- Al crear una entrada nueva, se añade también al roadmap.
- Los bugs son concretos: síntoma, cómo reproducirlo, causa (si se conoce)
  y, al cerrarlos, la corrección.
- Ramas: `feature/F-NNN-descripcion-corta` y `fix/B-NNN-descripcion-corta`.
  (Las primeras entradas se hicieron directamente en `main`, antes de
  existir este registro.)

Plantilla:

```markdown
### F-NNN · Título
- Estado: idea · Creada: AAAA-MM-DD · Origen: (F-… / conversación / bug…)
- Cerrada: AAAA-MM-DD · Rama: … · Commit: …      ← solo al cerrar

Descripción, decisiones, tareas (- [ ]).
```

---

## Funcionalidades e ideas

### F-050 · Notificaciones de las sincronizaciones (Telegram y correo)
- Estado: en curso · Creada: 2026-12-26 · Origen: conversación · Rama: `feature/F-050-notificaciones`

Avisar del resultado al terminar `sync`. Decidido (2026-12-26): solo si hay
novedades o fallos (configurable).
- [x] `notify telegram`, `notify email`, `notify test` y sección `[notify]`.
- [x] Probar con un bot real: Telegram, 2026-12-29 (prueba y avisos de `sync`).
- [ ] Probar con una cuenta de correo real.

### F-054 · Avisar también de los fallos que hoy pasan en silencio
- Estado: idea · Creada: 2026-12-31 · Origen: auditoría (R-08)

Hoy solo avisan `sync` y `s3`. Si `consolidate` falla o se niega, o si
`config.toml` no es válido, solo queda en el log. Tampoco se nota si
trail-harvest deja de ejecutarse.
- [ ] Aviso si falla `consolidate`.
- [ ] Aviso si la configuración no es válida: no puede depender de
      `config.toml`.
- [ ] Decidir cómo avisar de que lleva días sin ejecutarse, y si `verify` debe
      lanzarse solo de vez en cuando.

### F-042 · Integración continua (GitHub Actions)
- Estado: idea · Creada: 2026-12-23 · Origen: revisión técnica externa

pytest en la matriz de Python que admite `pyproject.toml`, Ruff (lint y
formato), construcción e instalación de la rueda y prueba básica de la
CLI. Permisos mínimos, sin secretos ni red hacia los proveedores. Antes,
medir la cobertura de partida (sin umbral impuesto). GitHub es un espejo
que se actualiza a mano (`origin` es el servidor propio).

### F-039 · Evidencias y confianza de los enlaces entre fuentes
- Estado: idea · Creada: 2026-12-23 · Origen: revisión técnica externa (B-008, B-009)

Hoy `activity_links` solo guarda `method`. Registrar con cada enlace las
evidencias usadas (diferencia de inicio, duraciones, distancia, tipo,
candidatos en la ventana), el nivel de confianza, la versión del algoritmo
y el motivo de la decisión, para poder auditar y reevaluar los enlaces.
- [ ] Decidir el almacenamiento: columnas nuevas en `activity_links`
      (migración v4, solo `ADD COLUMN`; el `CHECK` de `method` exige
      reconstruir la tabla si se añaden métodos) o tabla aparte.
- [x] Auditoría de los enlaces existentes en solo lectura, sin modificarlos:
      `verify` (F-040) los recalcula con las reglas actuales
      (`link.rule_changed`).
- Datos a 2026-12-23: 868 enlaces (546 `external_id`, 322 `start_time`),
  todos con la actividad de Garmin `done`; 6 dependen de la ventana de
  ±15 min (natación en piscina, mismo tipo y distancia).

### F-022 · Aprovechar la exportación ZIP de la cuenta de Strava
- Estado: idea · Creada: 2026-12-12 · Origen: conversación (F-013)

Existe una exportación reciente de la cuenta (`export_<athlete_id>.zip`,
2026-12-12, ~81 MB), guardada fuera del repo. F-013 sigue siendo **solo
API** para la sincronización; el ZIP se usará más adelante como
complemento.
- [ ] Decidir el uso: ¿importación única de los ficheros originales (lo que la
      API no da: FIT/GPX/TCX tal como se subieron, sobre todo los de Polar y
      los grabados en Strava)? ¿verificación del listado de la API?
- [ ] Revisar el contenido (`activities.csv`, carpeta `activities/` con
      ficheros `.gz`…) antes de diseñar nada.
- El número del nombre del fichero es el ID de atleta: sirve para comprobar
  que `strava auth` autoriza la cuenta correcta.

### F-033 · Recorrido de las actividades de Garmin desde el FIT (GPX/GeoJSON)
- Estado: idea · Creada: 2026-12-14 · Origen: F-018 · Fase: 2 · Depende de: F-036

Primera pieza de la fase 2 (ficheros derivados de lo ya descargado).
Comprobado que los FIT contienen el recorrido (mensajes `record` con
`position_lat`/`position_long`). Generar el recorrido en local, sin pedir
nada a Garmin, para que todas las actividades tengan uno en el mismo
formato: Strava ya genera `activity.gpx` desde los streams y en Garmin solo
las importadas traen `original.gpx`.

Según F-036, el recorrido se escribe en el directorio de consolidación (no
en la carpeta de la actividad) y **no se registra en la BD**.
- [ ] Decidir el formato (GPX como `activity.gpx` de Strava, GeoJSON o
      ambos).

### F-034 · Actividades unificadas (Garmin + Strava): un fichero por actividad
- Estado: idea · Creada: 2026-12-14 · Origen: F-018 · Fase: 2 · Depende de: F-033, F-036

**Un fichero consolidado por actividad real** (decidido 2026-12-14; a
diferencia del ajedrez, F-035, que es un único fichero), sin duplicados
entre fuentes: una actividad que está en Garmin y en Strava (los enlaces de
F-014/F-025 ya las identifican) da un solo fichero, con sus datos y su
recorrido normalizado.

Según F-036: un **proceso aparte** de la sincronización, que solo lee lo
descargado (ficheros y BD) y escribe en el directorio de consolidación, sin
modificar nada de lo que deja `sync`. Con un fichero por actividad, la
regeneración por defecto de F-036 (solo lo cambiado) es directa: se
reescriben solo las actividades nuevas o cambiadas.
- [x] Fuente que manda (2026-12-14): **siempre la de origen**, en datos y
      recorrido; la otra solo completa lo que a la de origen le falte. En la
      práctica, la que `activity_links` marca como original
      (`linked_source`, hoy siempre `garmin`). Datos a 2026-12-14: 866
      enlazadas, todas Strava → Garmin (865 con `origin = garmin`, 1 sin
      origen conocido); 334 exclusivas de Strava (332 `polar`, 2
      `runtastic`), donde Strava es la única fuente.
- [ ] Decidir el formato del fichero (p. ej. GeoJSON con el recorrido y los
      datos como propiedades, o GPX + JSON).
- [ ] Nombre y organización de los ficheros (por fecha, por ID…) y qué ID
      usar cuando la actividad está en las dos fuentes.
- [ ] Relación con F-033: ¿el recorrido de F-033 es un fichero aparte o
      forma parte de este fichero por actividad?

### F-044 · Rendimiento de `backup` en destinos lentos
- Estado: idea · Creada: 2026-12-23 · Origen: primer backup real (F-041)

Primer backup real (2026-12-23) a un USB de prueba (exFAT; el normal será
ext4): 4.305 originales en 17 min 49 s (~1 fichero/s: un `fsync` por
fichero y por directorio). Después, incremental: 4 min 55 s con caché fría y
17 s con caché caliente; casi todo es releer el espejo del USB (335 MB) para
recalcular sus sha256.
- [ ] Comparar con el destino por tamaño y por el sha256 de
      `files/SHA256SUMS` (lo escribe el propio backup), sin releer el espejo;
      la verificación completa del soporte, como opción explícita
      (`--verify-mirror`) o con `sha256sum -c`.
- [ ] Agrupar los `fsync` (p. ej. un `syncfs` antes de publicar la
      instantánea) sin perder la garantía de no dejar ficheros a medias.
- [ ] Estimar el espacio con el tamaño de bloque del destino (en exFAT, con
      clústeres de 128 KB, 335 MB ocuparon ~560 MB).
- Medir de nuevo cuando el USB esté en ext4.

### F-047 · Nueva URL base de la API de Strava
- Estado: en espera · Creada: 2026-12-24 · Origen: correo de Strava API Team

**Bloqueada: no se puede hacer hasta que Strava avise** de que la URL nueva
está disponible. Será `https://v3.api.strava.com`, a principios de 2027, sin
fecha confirmada (ya no el 2027-01-04). La anunciada en junio,
`https://api-v3.strava.com`, queda anulada: no usarla. Hasta el aviso se
sigue con la actual, `https://www.strava.com/api/v3`.
- [ ] Esperar el correo de Strava con la fecha de disponibilidad.
- [ ] Confirmar lo que el correo no aclara: la ruta exacta (si conserva
      `/api/v3`), hasta cuándo funcionará la URL actual y si cambian las de
      OAuth (`www.strava.com/oauth/…`, en `auth.py`).
- [ ] Probar una petición contra la URL nueva y cambiar `BASE_URL` en
      `trail_harvest/collectors/strava/client.py`.

### F-049 · Detalle de salud antiguo desde la exportación de Garmin
- Estado: idea · Creada: 2026-12-24 · Origen: F-048

La API no da las muestras de pulso de hace más de unos 5 meses, y recargarlas
en el móvil va día a día y con un límite. La exportación completa de la
cuenta de Garmin (ZIP) podría traerlas todas.
- [ ] Pedir la exportación y comprobar si trae el pulso diario y en qué formato.
- [ ] Decidir cómo guardarlo junto a `garmin/health/` sin mezclarlo con las
      respuestas de la API.

### F-055 · Carpeta de datos legible solo por su usuario
- Estado: idea · Creada: 2026-12-31 · Origen: auditoría (R-11)

Salud ya usa `0600`, pero los recorridos, la BD y los logs dependen de la
`umask`: con la habitual (022), otros usuarios del equipo pueden leerlos.
- [ ] Crear la carpeta de datos con `0700`.
- [ ] Que `verify` lo compruebe, y decidir qué hacer con las carpetas que ya
      existen.

### F-056 · Comprobar el contenido de la réplica en S3
- Estado: idea · Creada: 2026-12-31 · Origen: auditoría (R-14)

La réplica se fía de `index.json` y del tamaño: no ve un objeto cambiado desde
fuera con el mismo tamaño.
- [ ] Un `s3 --verify` opcional que compare los sha256 que guarda S3.

### F-057 · Instalación reproducible y versiones publicadas
- Estado: idea · Creada: 2026-12-31 · Origen: auditoría (R-15)

Las dependencias solo tienen versión mínima y no hay etiquetas ni versiones
publicadas. La parte de CI está en F-042.
- [ ] Un fichero con las versiones probadas de las dependencias.
- [ ] Una etiqueta por versión.
- [ ] Un script local con pruebas, linter y tipos, sirva o no después para
      F-042.

## Bugs

### B-014 · El listado incremental no ve actividades antiguas subidas tarde
- Estado: en curso · Creada: 2026-12-31 · Origen: auditoría (R-04) · Rama: `fix/B-014-actividades-subidas-tarde`

- Síntoma: una actividad anterior a la última conocida no se descarga, y nada
  lo avisa.
- Cómo reproducirlo: sincronizar; subir después a Garmin o a Strava una
  actividad más antigua (un reloj que sincroniza tarde, una importación) →
  `sync` encuentra 0 nuevas. `sync --full` sí la trae.
- Causa: sin `--full`, el listado de Garmin y el de Strava paran en la primera
  actividad conocida.
- [x] Volver a listar siempre los 30 días anteriores a la última conocida
      (decidido 2026-12-31).
- [ ] Decidir si además conviene un `--full` periódico para lo más antiguo.
- [x] Explicarlo en el README.
- [ ] Integrar en `main`.

### B-015 · La BD copiada puede citar ficheros que no están en la copia
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-02)

- Síntoma: `backup` y `s3` salen con código 0, pero su BD registra un fichero
  que no se copió. La copia siguiente lo corrige.
- Cómo reproducirlo: que `sync` registre un fichero entre el plan y la
  instantánea de la BD.
- Causa: el plan de ficheros se hace antes que la instantánea, y `sync` no
  comparte lock con las copias.
- [ ] Tomar primero la instantánea, leer de ella los sha256 y hacer después el
      plan.

### B-016 · `backup` y `s3` no avisan si falta un original registrado
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-03)

- Síntoma: falta en disco un fichero que la BD da por descargado y la copia
  sale con código 0. `verify` sí lo detecta, pero no se ejecuta solo.
- Cómo reproducirlo: borrar un original registrado → `backup` o `s3`.
- Causa: el plan recorre el disco y no lo compara con la lista de ficheros
  registrados.
- [ ] Nombrar los que faltan y salir con código 1, diciendo si la copia ya los
      tiene.

### B-017 · Una respuesta mala de Chess.com sustituye el fichero mensual bueno
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-06)

- Síntoma: el fichero en bruto del mes queda ilegible o vacío. Las partidas
  siguen en la BD. Si el mes llega vacío, el código es 0.
- Cómo reproducirlo: un mes ya descargado que responda HTTP 200 con HTML, o
  con `{"games":[]}`.
- Causa: `_store` escribe la respuesta sin comprobar que se lee y que no
  pierde partidas.
- [ ] No sustituir el fichero si la respuesta es ilegible o le faltan partidas
      que ya tenía; código 1.

### B-018 · Strava se da por duplicada de Garmin sin comparar el deporte
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-05)

- Síntoma: dos actividades distintas que empiezan a la vez se enlazan, y la de
  Strava no se descarga. No se conoce ningún caso real.
- Cómo reproducirlo: una carrera en Garmin y una salida en bici en Strava, con
  menos de 2 s entre los inicios, o de 60 s si la duración es parecida o
  desconocida.
- Causa: solo la ventana de ±15 min exige el mismo deporte (B-008).
- [ ] No enlazar por hora si se conocen los dos deportes y son de familias
      distintas.
- [ ] Revisar antes los 322 enlaces por hora existentes. Relacionada con
      F-039.

### B-019 · `s3` sube la BD aunque un fichero local no se haya podido leer
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-09)

- Síntoma: la BD del bucket cita un fichero que no está. El código es 1 y se
  avisa.
- Cómo reproducirlo: un error de lectura en un original que aún no está en el
  bucket.
- Causa: un `OSError` local no para la réplica, a diferencia de un error de
  S3; contradice la garantía escrita en `s3.py`.
- [ ] No subir la BD si cita algo que no está en el bucket.

### B-020 · Un disco lleno puede dejar el espejo de `backup` sin un fichero
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-07)

- Síntoma: falta un fichero en `files/` y `sha256sum -c` falla. La versión
  anterior está en `versions/` y la siguiente copia lo corrige.
- Cómo reproducirlo: que el disco se llene al sustituir un fichero que ha
  cambiado.
- Causa: la versión anterior se mueve antes de escribir la nueva; el README
  dice que un disco lleno no deja nada a medias.
- [ ] Escribir antes el fichero nuevo, o devolver el anterior si falla.

### B-021 · Un día de salud antiguo sin respuesta no se vuelve a pedir
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-10)

- Síntoma: un dato queda como `no_data` o `unavailable` aunque Garmin lo
  tenga. `--recheck` lo resuelve; lo ya guardado está protegido.
- Cómo reproducirlo: que Garmin responda vacío o 403 al pedir un día antiguo,
  y que después responda bien.
- Causa: los días ya cerrados no se repasan, sea cual sea el motivo por el que
  falta el dato.
- [ ] Volver a pedir los `unavailable`; decidir cada cuánto repasar los
      `no_data`.

### B-022 · FICS: el fichero y la BD pueden tener jugadas distintas
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-12)

- Síntoma: el PGN mensual tiene la versión nueva de una partida y la BD, la
  anterior. `verify` no lo ve.
- Cómo reproducirlo: que ficsgames.org devuelva la misma partida con otras
  jugadas.
- Causa: `merge_pgn` sustituye por identificador y la BD ignora las conocidas;
  `verify` solo compara identificadores.
- [ ] Decidir qué versión manda.
- [ ] Que `verify` compare también el contenido.

### B-023 · Dos recolectores a la vez no pueden crear o migrar la BD
- Estado: refinada · Creada: 2026-12-31 · Origen: auditoría (R-13)

- Síntoma: uno falla con «table activities already exists». No se dañan datos,
  y `sync --all` no lo sufre porque va en orden.
- Cómo reproducirlo: lanzar a mano dos recolectores sobre una BD nueva o de un
  esquema anterior.
- Causa: cada recolector tiene su lock, y `migrate` lee la versión antes de
  abrir la transacción.
- [ ] Abrir con `BEGIN IMMEDIATE` y volver a leer la versión dentro.
