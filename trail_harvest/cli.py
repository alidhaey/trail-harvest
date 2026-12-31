"""CLI: ``python -m trail_harvest sync (--all | FUENTE...)`` (F-026),
``python -m trail_harvest consolidate`` (F-036), ``backup`` (F-041),
``verify`` (F-040), ``status`` (F-043), ``notify`` (F-050) y ``s3`` (F-051).

``sync`` lanza el ``sync`` de cada recolector, uno detrás de otro y en el
mismo proceso, con las opciones del fichero de configuración. Cada uno
conserva su ritmo, su lock y su log; el fallo de uno no impide los demás.
Al terminar, si hay canales configurados, notifica el resumen.

``consolidate`` genera los ficheros derivados (fase 2) a partir de lo ya
descargado, sin modificarlo: ver ``trail_harvest.consolidate``.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sqlite3
import sys
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import NamedTuple

from .common import db, differences
from .common.logging_setup import setup_logging
from .common.runner import (
    EXIT_AUTH,
    EXIT_INTERRUPTED,
    EXIT_ITEMS_FAILED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    EXIT_USAGE,
    counts_text,
)
from .config import DATA_SOURCES, DEFAULT_CONFIG_FILE, KNOWN_SOURCES, Config, ConfigError, load_config
from .notify import (
    ErrorCollector,
    SourceOutcome,
    notify_config_error,
    notify_consolidate,
    notify_s3,
    notify_sync,
    s3_verify_reminder,
    verify_reminder,
)
from .summary import known_ids, summarize

log = logging.getLogger("trail_harvest.all")

Main = Callable[[list[str]], int]
Parse = Callable[[list[str]], object]

EXIT_TEXT = {
    EXIT_OK: "ok",
    EXIT_ITEMS_FAILED: "con fallos (se reintentarán)",
    EXIT_USAGE: "opciones no válidas",
    EXIT_AUTH: "falta autenticarse (ver su README)",
    EXIT_LOCKED: "ya había otra ejecución",
    EXIT_TEMPFAIL: "límite o servicio no disponible",
    EXIT_INTERRUPTED: "interrumpido",
}


def _collectors() -> dict[str, tuple[Main, Parse]]:
    """``main`` y parser de cada recolector (importados aquí, no al cargar)."""
    from .collectors.chesscom import cli as chesscom
    from .collectors.fics import cli as fics
    from .collectors.garmin import cli as garmin
    from .collectors.garmin_health import cli as garmin_health
    from .collectors.lichess import cli as lichess
    from .collectors.strava import cli as strava

    mods = {
        "garmin": garmin,
        "garmin-health": garmin_health,
        "strava": strava,
        "lichess": lichess,
        "chesscom": chesscom,
        "fics": fics,
    }
    return {name: (m.main, m.build_parser().parse_args) for name, m in mods.items()}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trail_harvest",
        description="Sincroniza varios recolectores seguidos y consolida lo descargado.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("sync", help="sincroniza las fuentes configuradas")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="todas las de `sources` del fichero, en su orden")
    which.add_argument("fuentes", nargs="*", default=[], metavar="FUENTE", help=f"solo estas: {', '.join(KNOWN_SOURCES)}")
    p.add_argument("--config", type=Path, help=f"fichero de configuración (por defecto: {DEFAULT_CONFIG_FILE}, si existe)")
    p.add_argument("--data-dir", type=Path, help="carpeta raíz de datos (manda sobre data_dir del fichero)")
    p.add_argument("--dry-run", action="store_true", help="solo informa; ningún recolector escribe nada")
    p.add_argument(
        "--max-cooldowns",
        type=int,
        help="enfriamientos antes de parar, para todas las fuentes (manda sobre el fichero)",
    )
    p.add_argument("-v", "--verbose", action="store_true", help="log detallado")

    c = sub.add_parser(
        "consolidate",
        help="genera los ficheros consolidados (p. ej. el PGN único) sin tocar lo descargado",
    )
    c.add_argument("--config", type=Path, help=f"fichero de configuración (por defecto: {DEFAULT_CONFIG_FILE}, si existe)")
    c.add_argument("--data-dir", type=Path, help="carpeta raíz de datos (manda sobre data_dir del fichero)")
    c.add_argument("--full", action="store_true", help="reescribe todos los ficheros, aunque no hayan cambiado")
    c.add_argument(
        "--allow-shrink",
        action="store_true",
        help="permite sustituir un fichero consolidado por otro con menos partidas (o vacío)",
    )
    c.add_argument("--dry-run", action="store_true", help="solo informa; no escribe nada")
    c.add_argument("-v", "--verbose", action="store_true", help="log detallado")

    b = sub.add_parser(
        "backup",
        help="copia de seguridad: instantánea de la BD y espejo de los originales",
    )
    b.add_argument("--config", type=Path, help=f"fichero de configuración (por defecto: {DEFAULT_CONFIG_FILE}, si existe)")
    b.add_argument("--data-dir", type=Path, help="carpeta raíz de datos (manda sobre data_dir del fichero)")
    b.add_argument(
        "--output",
        type=Path,
        help="destino del backup (manda sobre backup_dir del fichero); mejor en otro disco",
    )
    b.add_argument("--dry-run", action="store_true", help="solo informa; no escribe nada")
    b.add_argument("-v", "--verbose", action="store_true", help="log detallado")

    v = sub.add_parser(
        "verify",
        help="comprueba la integridad de la BD y de lo descargado (solo lee, no repara)",
    )
    v.add_argument("--config", type=Path, help=f"fichero de configuración (por defecto: {DEFAULT_CONFIG_FILE}, si existe)")
    v.add_argument("--data-dir", type=Path, help="carpeta raíz de datos (manda sobre data_dir del fichero)")
    v.add_argument(
        "--source",
        nargs="+",
        choices=DATA_SOURCES,
        metavar="FUENTE",
        help=f"solo estas fuentes ({', '.join(DATA_SOURCES)}); por defecto, todas",
    )
    v.add_argument("--quick", action="store_true", help="no calcula el sha256 de los ficheros (solo existencia y tamaño)")
    v.add_argument("--full", action="store_true", help="integrity_check completo de la BD en vez de quick_check")
    v.add_argument("--strict", action="store_true", help="código 1 también si hay avisos")
    v.add_argument("--json", action="store_true", help="informe en JSON por la salida estándar")
    v.add_argument("--report", type=Path, metavar="FICHERO", help="guarda además el informe JSON en FICHERO (fuera de la carpeta de datos)")
    v.add_argument("-v", "--verbose", action="store_true", help="muestra todos los hallazgos, no solo unos ejemplos")

    st = sub.add_parser("status", help="estado global: fuentes, últimas ejecuciones, consolidación, backup y espacio (solo lee)")
    st.add_argument("--config", type=Path, help=f"fichero de configuración (por defecto: {DEFAULT_CONFIG_FILE}, si existe)")
    st.add_argument("--data-dir", type=Path, help="carpeta raíz de datos (manda sobre data_dir del fichero)")
    st.add_argument(
        "--source",
        nargs="+",
        choices=DATA_SOURCES,
        metavar="FUENTE",
        help=f"solo estas fuentes ({', '.join(DATA_SOURCES)}); por defecto, las que tienen datos",
    )
    st.add_argument("--json", action="store_true", help="el estado en JSON por la salida estándar")
    st.add_argument("-v", "--verbose", action="store_true", help="las últimas ejecuciones de cada fuente, no solo la última")

    n = sub.add_parser("notify", help="configura y prueba las notificaciones de sync (Telegram y correo)")
    nsub = n.add_subparsers(dest="notify_command", required=True)
    nt = nsub.add_parser("telegram", help="guarda el bot y el chat, tras enviar una prueba")
    nt.add_argument("--chat-id", help="chat de destino; por defecto, se busca entre los que han escrito al bot")
    nsub.add_parser("email", help="guarda el servidor SMTP y la cuenta, tras enviar una prueba")
    ntest = nsub.add_parser("test", help="envía una prueba por los canales configurados")
    ntest.add_argument("--config", type=Path, help=f"fichero de configuración (por defecto: {DEFAULT_CONFIG_FILE}, si existe)")

    s3 = sub.add_parser("s3", help="réplica incremental de los datos en el bucket de la sección [s3]")
    s3.add_argument("--config", type=Path, help=f"fichero de configuración (por defecto: {DEFAULT_CONFIG_FILE}, si existe)")
    s3.add_argument("--data-dir", type=Path, help="carpeta raíz de datos (manda sobre data_dir del fichero)")
    s3.add_argument("--if-configured", action="store_true", help="sin sección [s3], no hace nada y sale con 0 (para systemd)")
    s3.add_argument(
        "--allow-shrink",
        action="store_true",
        help="permite sustituir la BD del bucket por otra con menos datos",
    )
    s3_mode = s3.add_mutually_exclusive_group()
    s3_mode.add_argument("--dry-run", action="store_true", help="solo informa; no sube ni escribe nada")
    s3_mode.add_argument(
        "--verify",
        action="store_true",
        help="no sube nada: descarga toda la copia y comprueba que está completa y se puede recuperar",
    )
    s3.add_argument("-v", "--verbose", action="store_true", help="log detallado")
    return parser


def run_notify(args: argparse.Namespace) -> int:
    from . import notify

    setup_logging(verbose=False, log_dir=None, name="notify")
    if args.notify_command == "telegram":
        return notify.run_setup("telegram", args.chat_id)
    if args.notify_command == "email":
        return notify.run_setup("email")
    try:
        config = load_config(args.config)
    except ConfigError as e:
        log.error("%s", e)
        return EXIT_USAGE
    return notify.run_test(config.notify)


def run_s3(args: argparse.Namespace, config: Config) -> int:
    data_dir = args.data_dir.expanduser() if args.data_dir else config.data_dir
    configured = config.s3 is not None and data_dir is not None
    setup_logging(
        verbose=args.verbose,
        log_dir=data_dir / "logs" if configured and data_dir and data_dir.is_dir() and not args.dry_run else None,
        name="s3",
    )
    if args.verify and config.s3 is not None:  # lo lanza alguien delante: lo dice en pantalla, sin avisos
        from .s3 import run_s3_verify

        signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
        return run_s3_verify(config.s3)
    if config.s3 is None or args.dry_run:
        return _replicate(args, config, data_dir)
    with ErrorCollector() as errors:
        try:
            code = _replicate(args, config, data_dir)
        except Exception as e:  # noqa: BLE001 - también se avisa de lo inesperado (F-053)
            log.exception("Error inesperado en la réplica: %s: %s", type(e).__name__, e)
            code = EXIT_ITEMS_FAILED
    notify_s3(config.notify, code, errors.messages)
    return code


def _replicate(args: argparse.Namespace, config: Config, data_dir: Path | None) -> int:
    from .consolidate.run import ConsolidateDirError, resolve_dir
    from .s3 import run_s3 as run

    if config.s3 is None:
        if args.if_configured:
            log.info("Sin sección [s3] en la configuración: no hay réplica que hacer")
            return EXIT_OK
        log.error("falta la sección [s3] (con bucket) en el fichero de configuración")
        return EXIT_USAGE
    if data_dir is None:
        log.error("falta la carpeta de datos: --data-dir o data_dir en el fichero de configuración")
        return EXIT_USAGE
    try:
        consolidate_dir = resolve_dir(data_dir, config.consolidate_dir)
    except ConsolidateDirError as e:
        log.error("%s", e)
        return EXIT_USAGE
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    return run(
        data_dir,
        config.s3,
        consolidate_dir=consolidate_dir,
        dry_run=args.dry_run,
        allow_shrink=args.allow_shrink,
    )


def run_consolidate(args: argparse.Namespace, config: Config) -> int:
    data_dir = args.data_dir.expanduser() if args.data_dir else config.data_dir
    # Antes que ErrorCollector: setup_logging quita los handlers que haya.
    setup_logging(
        verbose=args.verbose,
        log_dir=data_dir / "logs" if data_dir and data_dir.is_dir() and not args.dry_run else None,
        name="consolidate",
    )
    if args.dry_run:
        return _consolidate(args, config, data_dir)
    with ErrorCollector() as errors:
        try:
            code = _consolidate(args, config, data_dir)
        except Exception as e:  # noqa: BLE001 - también se avisa de lo inesperado (F-054)
            log.exception("Error inesperado en la consolidación: %s: %s", type(e).__name__, e)
            code = EXIT_ITEMS_FAILED
    notify_consolidate(config.notify, code, errors.messages)
    return code


def _consolidate(args: argparse.Namespace, config: Config, data_dir: Path | None) -> int:
    from .consolidate.run import ConsolidateDirError, resolve_dir
    from .consolidate.run import run_consolidate as run

    if data_dir is None:
        log.error("falta la carpeta de datos: --data-dir o data_dir en el fichero de configuración")
        return EXIT_USAGE
    try:
        out_dir = resolve_dir(data_dir, config.consolidate_dir)
    except ConsolidateDirError as e:
        log.error("%s", e)
        return EXIT_USAGE
    return run(data_dir, out_dir, full=args.full, dry_run=args.dry_run, allow_shrink=args.allow_shrink)


def run_backup(args: argparse.Namespace, config: Config) -> int:
    from .backup import run_backup as run

    data_dir = args.data_dir.expanduser() if args.data_dir else config.data_dir
    if data_dir is None:
        setup_logging(verbose=args.verbose, log_dir=None, name="backup")
        log.error("falta la carpeta de datos: --data-dir o data_dir en el fichero de configuración")
        return EXIT_USAGE
    setup_logging(
        verbose=args.verbose,
        log_dir=None if args.dry_run or not data_dir.is_dir() else data_dir / "logs",
        name="backup",
    )
    output = args.output if args.output is not None else config.backup_dir
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    return run(data_dir, output, dry_run=args.dry_run)


def run_verify(args: argparse.Namespace, config: Config) -> int:
    from .consolidate.run import ConsolidateDirError, resolve_dir
    from .verify import run_verify as run

    data_dir = args.data_dir.expanduser() if args.data_dir else config.data_dir
    if data_dir is None:
        print("verify: falta la carpeta de datos: --data-dir o data_dir en el fichero de configuración", file=sys.stderr)
        return EXIT_USAGE
    try:
        consolidate_dir: Path | None = resolve_dir(data_dir, config.consolidate_dir)
    except ConsolidateDirError as e:
        print(f"verify: {e}; no se comprueba la consolidación", file=sys.stderr)
        consolidate_dir = None
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    return run(
        data_dir,
        sources=args.source,
        quick=args.quick,
        full=args.full,
        strict=args.strict,
        as_json=args.json,
        report_path=args.report,
        verbose=args.verbose,
        consolidate_dir=consolidate_dir,
    )


def run_status(args: argparse.Namespace, config: Config) -> int:
    from .consolidate.run import ConsolidateDirError, resolve_dir
    from .status import run_status as run

    data_dir = args.data_dir.expanduser() if args.data_dir else config.data_dir
    if data_dir is None:
        print("status: falta la carpeta de datos: --data-dir o data_dir en el fichero de configuración", file=sys.stderr)
        return EXIT_USAGE
    try:
        consolidate_dir: Path | None = resolve_dir(data_dir, config.consolidate_dir)
    except ConsolidateDirError as e:
        print(f"status: {e}; no se informa de la consolidación", file=sys.stderr)
        consolidate_dir = None
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    return run(
        data_dir,
        sources=args.source,
        as_json=args.json,
        verbose=args.verbose,
        consolidate_dir=consolidate_dir,
        backup_dir=config.backup_dir,
    )


def plan(args: argparse.Namespace, config: Config) -> tuple[Path, list[tuple[str, list[str]]]]:
    """Fuentes a lanzar y los argumentos de cada ``sync``. ``ConfigError`` si no se puede."""
    data_dir = args.data_dir.expanduser() if args.data_dir else config.data_dir
    if data_dir is None:
        raise ConfigError("falta la carpeta de datos: --data-dir o data_dir en el fichero de configuración")
    if args.all:
        sources = list(config.sources)
    else:
        unknown = [s for s in args.fuentes if s not in KNOWN_SOURCES]
        if unknown:
            raise ConfigError(f"fuente desconocida: {', '.join(unknown)} (válidas: {', '.join(KNOWN_SOURCES)})")
        sources = list(dict.fromkeys(args.fuentes))
    if not sources:
        raise ConfigError("no hay ninguna fuente que sincronizar")

    runs = []
    for source in sources:
        argv = ["sync", "--data-dir", str(data_dir), *config.argv(source)]
        if args.max_cooldowns is not None:
            argv += ["--max-cooldowns", str(args.max_cooldowns)]  # el último gana en argparse
        if args.dry_run:
            argv.append("--dry-run")
        if args.verbose:
            argv.append("-v")
        runs.append((source, argv))
    return data_dir, runs


def _sigterm_as_interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def _own_logging(args: argparse.Namespace, data_dir: Path) -> None:
    # Cada recolector reconfigura el logging con su fichero: se recupera el propio.
    setup_logging(verbose=args.verbose, log_dir=None if args.dry_run else data_dir / "logs", name="all")


def _notify_bad_config(args: argparse.Namespace, error: str, config: Config | None = None) -> None:
    """Solo en ``sync --all``, lo que se lanza sin nadie delante; los demás comandos ya lo dicen en la terminal (F-054)."""
    if args.all and not args.dry_run:
        notify_config_error(error, config.notify if config else None)


def run_all(
    args: argparse.Namespace,
    config: Config,
    collectors: Mapping[str, tuple[Main, Parse]] | None = None,
) -> int:
    try:
        data_dir, runs = plan(args, config)
    except ConfigError as e:
        setup_logging(verbose=args.verbose, log_dir=None, name="all")
        log.error("%s", e)
        _notify_bad_config(args, str(e), config)
        return EXIT_USAGE
    collectors = collectors if collectors is not None else _collectors()
    _own_logging(args, data_dir)
    log.info(
        "sync %s: %s%s",
        "--all" if args.all else "",
        ", ".join(s for s, _ in runs),
        f" (configuración: {config.path})" if config.path else " (sin fichero de configuración)",
    )

    # Antes de lanzar nada: que las opciones de todas las fuentes sean válidas.
    for source, argv in runs:
        try:
            collectors[source][1](argv)
        except SystemExit:
            log.error("Opciones no válidas para %s (sección [%s] del fichero): %s", source, source, " ".join(argv[3:]))
            _notify_bad_config(args, f"Opciones no válidas en la sección [{source}]: {' '.join(argv[3:])}", config)
            return EXIT_USAGE

    results: list[tuple[str, int, RunCounts | None]] = []
    details: dict[str, tuple[str, ...]] = {}
    with_summary = config.notify.summary and not args.dry_run
    for source, argv in runs:
        _own_logging(args, data_dir)  # el recolector anterior dejó el logging en su fichero
        log.info("")
        log.info("══ %s ══", source)
        last_id = _last_run_id(data_dir, source)
        before = _known_ids(data_dir, source) if with_summary else None
        try:
            code = collectors[source][0](argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else EXIT_ITEMS_FAILED
        except KeyboardInterrupt:
            code = EXIT_INTERRUPTED
        except Exception:  # noqa: BLE001 - un recolector roto no debe parar a los demás
            _own_logging(args, data_dir)
            log.exception("Error inesperado en %s", source)
            code = EXIT_ITEMS_FAILED
        results.append((source, code, _run_counts(data_dir, source, last_id)))
        details[source] = _summary(data_dir, source, before)
        if code == EXIT_INTERRUPTED:
            break

    _own_logging(args, data_dir)
    code = report(results, [s for s, _ in runs])
    if not args.dry_run:
        different = {s: _differences(data_dir, s) for s, _, _ in results}
        outcomes = [
            replace(_outcome(s, c, n, details[s]), differences=tuple(different[s].values())) for s, c, n in results
        ]
        if notify_sync(config.notify, outcomes, _reminder(config, data_dir)):
            _mark_notified(data_dir, different)
    return code


class RunCounts(NamedTuple):
    """Novedades de una ejecución, tal como el recolector las dejó en ``sync_runs``."""

    found: int
    downloaded: int
    failed: int
    failed_types: str = ""  # qué ha fallado, si la fuente lo distingue


def _last_run_id(data_dir: Path, source: str) -> int | None:
    """Id de la última fila de ``sync_runs`` de la fuente (0 si no hay); ``None`` si no se puede leer."""
    path = db.db_path(data_dir)
    if not path.is_file():
        return 0  # aún no hay BD: cualquier fila que cree el recolector es suya
    try:
        conn = db.connect(path, readonly=True)
        try:
            row = conn.execute("SELECT MAX(id) FROM sync_runs WHERE source = ?", (source,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return int(row[0] or 0)


def _run_counts(data_dir: Path, source: str, after_id: int | None) -> RunCounts | None:
    """Recuento de la ejecución que acaba de hacer la fuente (la fila de ``sync_runs`` posterior a ``after_id``).

    ``None`` si no la hay (el recolector paró antes de registrarla, p. ej. por
    el lock o la autenticación) o si la BD no se puede leer: el resumen solo
    muestra entonces el código de salida.
    """
    path = db.db_path(data_dir)
    if after_id is None or not path.is_file():
        return None
    try:
        conn = db.connect(path, readonly=True)
        try:
            row = conn.execute(
                "SELECT found, downloaded, failed FROM sync_runs WHERE source = ? AND id > ? ORDER BY id DESC LIMIT 1",
                (source, after_id),
            ).fetchone()
            types = db.get_state(conn, source, db.STATE_FAILED_TYPES) or ""
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return RunCounts(int(row[0]), int(row[1]), int(row[2]), types) if row else None


def _reminder(config: Config, data_dir: Path) -> str:
    from .verify import last_verified

    reminders = [verify_reminder(config.notify, last_verified(data_dir))]
    if config.s3 is not None:
        reminders.append(s3_verify_reminder(config.notify, last_verified(config.s3.url)))
    return "\n".join(r for r in reminders if r)


def _differences(data_dir: Path, source: str) -> dict[str, str]:
    """Lo guardado que no coincide con la web y aún no se ha avisado (F-058)."""
    path = db.db_path(data_dir)
    if not path.is_file():
        return {}
    try:
        conn = db.connect(path, readonly=True)
        try:
            return differences.pending(conn, source)
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


def _mark_notified(data_dir: Path, different: dict[str, dict[str, str]]) -> None:
    if not any(different.values()):
        return
    try:
        conn = db.connect(db.db_path(data_dir))
        try:
            with conn:
                for source, found in different.items():
                    differences.mark_notified(conn, source, found)
        finally:
            conn.close()
    except sqlite3.Error as e:  # se repetirá el aviso: mejor dos veces que ninguna
        log.warning("No se ha podido anotar lo ya avisado: %s", e)


def _known_ids(data_dir: Path, source: str) -> frozenset[str] | None:
    try:
        return known_ids(data_dir, source)
    except Exception as e:  # noqa: BLE001 - el resumen es un extra: nunca debe impedir la sync
        log.warning("Sin resumen de %s para la notificación (%s)", source, type(e).__name__)
        return None


def _summary(data_dir: Path, source: str, before: frozenset[str] | None) -> tuple[str, ...]:
    if before is None:
        return ()
    try:
        return summarize(data_dir, source, before)
    except Exception as e:  # noqa: BLE001 - ídem: la notificación sale sin él
        log.warning("Sin resumen de %s para la notificación (%s)", source, type(e).__name__)
        return ()


def _outcome(source: str, code: int, counts: RunCounts | None, detail: tuple[str, ...]) -> SourceOutcome:
    text = EXIT_TEXT.get(code, "error")
    # Con resumen, «3 nuevas, 3 descargadas» sobra, salvo que algo se haya quedado sin descargar.
    if not detail or counts is None or counts.failed or counts.found != counts.downloaded:
        text += _counts_text(source, counts)
    return SourceOutcome(source, code, counts.downloaded if counts else 0, text, detail)


def _counts_text(source: str, counts: RunCounts | None) -> str:
    return "" if counts is None else f" · {counts_text(source, *counts)}"


def report(results: list[tuple[str, int, RunCounts | None]], planned: list[str]) -> int:
    """Resumen por fuente: código de salida y novedades. Devuelve 0 si todas fueron bien; si no, el primer código distinto de 0."""
    log.info("")
    log.info("── Resumen (sync de %d fuentes) ─────────────", len(planned))
    for source, code, counts in results:
        log.info("%-9s: %3d  %s%s", source, code, EXIT_TEXT.get(code, "error"), _counts_text(source, counts))
    for source in planned[len(results) :]:
        log.info("%-9s:      no se lanzó", source)
    return next((code for _, code, _ in results if code != EXIT_OK), EXIT_OK)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in ("verify", "status"):
        try:
            config = load_config(args.config)
        except ConfigError as e:
            print(f"{args.command}: {e}", file=sys.stderr)
            return EXIT_USAGE
        return run_verify(args, config) if args.command == "verify" else run_status(args, config)
    if args.command == "notify":
        return run_notify(args)
    if args.command in ("consolidate", "backup", "s3"):
        try:
            config = load_config(args.config)
        except ConfigError as e:
            setup_logging(verbose=args.verbose, log_dir=None, name=args.command)
            log.error("%s", e)
            return EXIT_USAGE
        return {"consolidate": run_consolidate, "backup": run_backup, "s3": run_s3}[args.command](args, config)
    if not args.all and not args.fuentes:
        parser.error("indica --all o alguna FUENTE")
    if args.max_cooldowns is not None and args.max_cooldowns < 0:
        parser.error("--max-cooldowns debe ser >= 0")
    try:
        config = load_config(args.config)
    except ConfigError as e:
        setup_logging(verbose=args.verbose, log_dir=None, name="all")
        log.error("%s", e)
        _notify_bad_config(args, str(e))
        return EXIT_USAGE
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    try:
        return run_all(args, config)
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
