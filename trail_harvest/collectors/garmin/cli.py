"""CLI: ``python -m trail_harvest.collectors.garmin {login,api-key,sync,extract-originals}``."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import signal
import sys
from datetime import date
from pathlib import Path
from types import FrameType

from ...common import db
from ...common.fsutil import AlreadyRunningError
from ...common.logging_setup import setup_logging
from ...common.pacing import TransientError
from .auth import DEFAULT_TOKENS_DIR, interactive_login, open_session
from .client import AuthRequiredError, GarminConnectSource, GarminSource
from .extract import report as report_extract
from .extract import run_extract
from .models import AuthMode, Format, SyncOptions
from .personal_api import (
    API_KEY_ENV_VAR,
    DEFAULT_API_KEY_FILE,
    KEY_SETTINGS_URL,
    TOKEN_CACHE_FILENAME,
    PersonalTokenProvider,
    find_api_key,
    new_session,
    open_personal_source,
    save_api_key,
)
from .sync import (
    EXIT_AUTH,
    EXIT_INTERRUPTED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    EXIT_USAGE,
    formats_from_strings,
    report_summary,
    run_sync,
)

log = logging.getLogger("trail_harvest.garmin")


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value) if len(value) == 10 else _bad_date(value)
    except ValueError:
        return _bad_date(value)


def _bad_date(value: str) -> date:
    raise argparse.ArgumentTypeError(f"fecha no válida {value!r} (formato YYYY-MM-DD)")


def _non_negative_int(value: str) -> int:
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("debe ser >= 0")
    return n


def _positive_int(value: str) -> int:
    n = int(value)
    if n <= 0:
        raise argparse.ArgumentTypeError("debe ser > 0")
    return n


def _non_negative_float(value: str) -> float:
    x = float(value)
    if x < 0:
        raise argparse.ArgumentTypeError("debe ser >= 0")
    return x


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trail_harvest.collectors.garmin",
        description="Sincroniza en local tus actividades de Garmin Connect.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--tokens-dir",
        type=Path,
        default=DEFAULT_TOKENS_DIR,
        help="directorio de tokens (por defecto: %(default)s)",
    )
    common.add_argument("-v", "--verbose", action="store_true", help="log detallado")

    p_login = sub.add_parser(
        "login",
        parents=[common],
        help="inicia sesión (SSO + MFA) y guarda los tokens",
        description=(
            "Único comando que hace login con email y contraseña. Credenciales "
            "por GARMIN_EMAIL/GARMIN_PASSWORD o prompt interactivo."
        ),
    )
    p_login.add_argument("--force", action="store_true", help="rehacer el login aunque haya tokens válidos")

    key_file = argparse.ArgumentParser(add_help=False)
    key_file.add_argument(
        "--api-key-file",
        type=Path,
        default=None,
        help=f"fichero con la clave de la Personal API (por defecto: ${API_KEY_ENV_VAR} "
        f"o {DEFAULT_API_KEY_FILE})",
    )

    sub.add_parser(
        "api-key",
        parents=[common, key_file],
        help="guarda y valida una clave de la Garmin Connect Personal API",
        description=(
            f"Pide la clave (creada en {KEY_SETTINGS_URL}) sin mostrarla, comprueba "
            "que Garmin la acepta y la guarda con permisos 600. Sin terminal, la lee "
            "de la entrada estándar."
        ),
    )

    p_sync = sub.add_parser("sync", parents=[common, key_file], help="sincroniza actividades")
    p_sync.add_argument(
        "--auth",
        choices=[m.value for m in AuthMode],
        default=AuthMode.AUTO.value,
        help="api-key: clave de la Personal API; login: tokens de `login`; "
        "auto: la clave si existe, si no los tokens (por defecto: %(default)s)",
    )
    p_sync.add_argument("--data-dir", type=Path, required=True, help="carpeta raíz de datos y BD")
    p_sync.add_argument("--dry-run", action="store_true", help="solo informa; no descarga ni escribe")
    p_sync.add_argument("--limit", type=_non_negative_int, help="máximo de actividades a descargar (0 = solo listar)")
    p_sync.add_argument("--since", type=_date, help="desde esta fecha local (YYYY-MM-DD)")
    p_sync.add_argument("--until", type=_date, help="hasta esta fecha local, incluida (YYYY-MM-DD)")
    p_sync.add_argument("--full", action="store_true", help="recorrer todo el histórico (backfill)")
    p_sync.add_argument("--min-delay", type=_non_negative_float, default=2.0, help="pausa mínima entre descargas, s (%(default)s)")
    p_sync.add_argument("--max-delay", type=_non_negative_float, default=6.0, help="pausa máxima entre descargas, s (%(default)s)")
    p_sync.add_argument("--batch-size", type=_positive_int, default=50, help="actividades por lote (%(default)s)")
    p_sync.add_argument("--batch-pause-min", type=_non_negative_float, default=60.0, help="pausa mínima tras cada lote, s (%(default)s)")
    p_sync.add_argument("--batch-pause-max", type=_non_negative_float, default=180.0, help="pausa máxima tras cada lote, s (%(default)s)")
    p_sync.add_argument(
        "--max-cooldowns",
        type=_non_negative_int,
        default=3,
        help="si Garmin bloquea: enfriamientos seguidos (30-60 min) antes de parar; "
        "0 = parar enseguida (%(default)s)",
    )
    p_sync.add_argument(
        "--formats",
        nargs="+",
        default=["original"],
        metavar="FMT",
        help=f"formatos: {', '.join(f.value for f in Format)}. Combinables "
        "(--formats original gpx o --formats original,gpx). Por defecto: original",
    )

    p_extract = sub.add_parser(
        "extract-originals",
        help="extrae en local el original (.fit/.gpx/.tcx) de los zips ya descargados",
        description=(
            "Recorre las actividades de Garmin ya descargadas cuyo original.zip no se "
            "extrajo (p. ej. GPX importados de Runtastic) y guarda original.gpx, "
            "original.tcx u original.fit junto al zip. No pide nada a Garmin. Se puede "
            "repetir sin efectos."
        ),
    )
    p_extract.add_argument("--data-dir", type=Path, required=True, help="carpeta raíz de datos y BD")
    p_extract.add_argument("--dry-run", action="store_true", help="solo informa; no escribe nada")
    p_extract.add_argument("-v", "--verbose", action="store_true", help="log detallado")
    return parser


def options_from_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> SyncOptions:
    if args.min_delay > args.max_delay:
        parser.error("--min-delay no puede ser mayor que --max-delay")
    if args.batch_pause_min > args.batch_pause_max:
        parser.error("--batch-pause-min no puede ser mayor que --batch-pause-max")
    if args.since and args.until and args.since > args.until:
        parser.error("--since no puede ser posterior a --until")
    try:
        formats = formats_from_strings(args.formats)
    except ValueError:
        parser.error(f"--formats: valores válidos {[f.value for f in Format]}")
    return SyncOptions(
        data_dir=args.data_dir.expanduser(),
        dry_run=args.dry_run,
        limit=args.limit,
        since=args.since,
        until=args.until,
        full=args.full,
        min_delay=args.min_delay,
        max_delay=args.max_delay,
        batch_size=args.batch_size,
        batch_pause_min=args.batch_pause_min,
        batch_pause_max=args.batch_pause_max,
        max_cooldowns=args.max_cooldowns,
        formats=formats,
        tokens_dir=args.tokens_dir,
        auth=resolve_auth(AuthMode(args.auth), args.api_key_file),
        api_key_file=args.api_key_file,
    )


def resolve_auth(mode: AuthMode, key_file: Path | None) -> AuthMode:
    """``auto`` → ``api-key`` si hay clave (entorno o fichero), si no ``login``."""
    if mode is not AuthMode.AUTO:
        return mode
    if key_file is not None:
        return AuthMode.API_KEY  # fichero explícito: si falta, que lo diga el error
    try:
        return AuthMode.API_KEY if find_api_key() else AuthMode.LOGIN
    except AuthRequiredError:
        return AuthMode.API_KEY  # hay clave pero mal formada: mostrar ese error


def _source_factory(options: SyncOptions, interactive: bool) -> GarminSource:
    if options.auth is AuthMode.API_KEY:
        log.info("Autenticación: clave de la Personal API")
        return open_personal_source(options.tokens_dir, options.api_key_file)
    log.info("Autenticación: tokens de login")
    return _login_source(options.tokens_dir, interactive)


def _login_source(tokens_dir: Path, interactive: bool) -> GarminSource:
    """Sesión solo con tokens; si no vale y hay terminal, ofrece hacer login."""
    try:
        api = open_session(tokens_dir)
    except AuthRequiredError as e:
        if not interactive:
            raise
        log.warning("No hay sesión válida (%s).", e)
        answer = input("¿Iniciar sesión ahora? [s/N] ").strip().lower()
        if answer not in ("s", "si", "sí", "y", "yes"):
            raise
        api = interactive_login(tokens_dir, force=True)
    return GarminConnectSource(api)


def _sigterm_as_interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def cmd_login(args: argparse.Namespace) -> int:
    setup_logging(verbose=args.verbose, log_dir=None)
    try:
        interactive_login(args.tokens_dir, force=args.force)
    except AuthRequiredError as e:
        log.error("Login fallido: %s", e)
        return EXIT_AUTH
    except TransientError as e:
        log.error("Garmin rechaza el login ahora (%s). Espera unos minutos.", e)
        return EXIT_TEMPFAIL
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    return EXIT_OK


def cmd_api_key(args: argparse.Namespace) -> int:
    """Pide la clave, la valida contra Garmin y solo entonces la guarda."""
    setup_logging(verbose=args.verbose, log_dir=None)
    try:
        if sys.stdin.isatty():
            print(f"Crea la clave en {KEY_SETTINGS_URL} (solo se muestra una vez).")
            key = getpass.getpass("Clave de la Personal API: ")
        else:
            key = sys.stdin.readline()
        provider = PersonalTokenProvider(
            key.strip(),
            args.tokens_dir.expanduser() / TOKEN_CACHE_FILENAME,
            session=new_session(),
        )
        provider.token(force=True)  # valida y deja el token en caché
        path = save_api_key(key, args.api_key_file)
    except AuthRequiredError as e:
        log.error("%s", e)
        return EXIT_AUTH
    except TransientError as e:
        log.error("Garmin no responde ahora (%s); la clave no se ha guardado.", e)
        return EXIT_TEMPFAIL
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    log.info("Clave válida, guardada en %s (permisos 600).", path)
    if args.api_key_file is None and os.environ.get(API_KEY_ENV_VAR):
        log.warning("Ojo: %s está definida y tiene prioridad sobre el fichero.", API_KEY_ENV_VAR)
    return EXIT_OK


def cmd_sync(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    options = options_from_args(args, parser)
    # En dry-run no se escribe nada en data-dir, tampoco el log.
    log_path = setup_logging(
        verbose=args.verbose,
        log_dir=None if options.dry_run else options.data_dir / "logs",
    )
    if log_path:
        log.debug("Log en %s", log_path)
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    interactive = sys.stdin.isatty()
    try:
        result = run_sync(options, lambda: _source_factory(options, interactive))
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except db.SchemaTooNewError as e:
        log.error("%s", e)
        return EXIT_USAGE
    report_summary(result, options)
    return result.exit_code


def cmd_extract_originals(args: argparse.Namespace) -> int:
    data_dir = args.data_dir.expanduser()
    # Sin BD no hay nada que reprocesar: no se crea ni la carpeta de logs.
    writes = not args.dry_run and db.db_path(data_dir).is_file()
    setup_logging(verbose=args.verbose, log_dir=data_dir / "logs" if writes else None)
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    try:
        result = run_extract(data_dir, dry_run=args.dry_run)
    except FileNotFoundError as e:
        log.error("%s", e)
        return EXIT_USAGE
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except db.SchemaTooNewError as e:
        log.error("%s", e)
        return EXIT_USAGE
    except KeyboardInterrupt:
        log.warning("Interrumpido: lo ya extraído queda registrado; relanza para seguir.")
        return EXIT_INTERRUPTED
    report_extract(result, dry_run=args.dry_run)
    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "login":
        return cmd_login(args)
    if args.command == "api-key":
        return cmd_api_key(args)
    if args.command == "extract-originals":
        return cmd_extract_originals(args)
    return cmd_sync(args, parser)


if __name__ == "__main__":
    sys.exit(main())
