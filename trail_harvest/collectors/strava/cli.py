"""CLI: ``python -m trail_harvest.collectors.strava {auth,sync,relink}``."""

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
from .auth import (
    APP_SETTINGS_URL,
    CLIENT_SECRET_ENV_VAR,
    DEFAULT_TOKENS_DIR,
    StravaTokens,
    authorize_url,
    check_scope,
    client_id_from_env_or_file,
    exchange_code,
    new_state,
    open_browser_later,
    parse_redirect,
    save_tokens,
    tokens_from_exchange,
    tokens_path,
    wait_for_redirect,
)
from .client import AuthRequiredError, RateBudget, StravaApiSource, StravaSource, new_session
from .models import DEFAULT_FORMATS, Format, SyncOptions
from .relink import report as report_relink
from .relink import run_relink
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

log = logging.getLogger("trail_harvest.strava")

AUTH_TIMEOUT_S = 300.0


def _date(value: str) -> date:
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
    except ValueError:
        pass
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
        prog="python -m trail_harvest.collectors.strava",
        description="Sincroniza en local tus actividades de Strava (API v3).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--tokens-dir",
        type=Path,
        default=DEFAULT_TOKENS_DIR,
        help="directorio de la autorización (por defecto: %(default)s)",
    )
    common.add_argument("-v", "--verbose", action="store_true", help="log detallado")

    p_auth = sub.add_parser(
        "auth",
        parents=[common],
        help="autoriza el acceso a tus actividades (una sola vez)",
        description=(
            f"Pide el Client Secret de tu app ({APP_SETTINGS_URL}) sin mostrarlo, abre "
            "el navegador para que autorices y guarda los tokens con permisos 600. "
            f"El secreto también puede venir de ${CLIENT_SECRET_ENV_VAR}."
        ),
    )
    p_auth.add_argument("--client-id", help="Client ID de tu app de Strava (no es secreto)")
    p_auth.add_argument(
        "--manual",
        action="store_true",
        help="sin servidor local: pegas la URL a la que redirige Strava (máquinas sin navegador)",
    )
    p_auth.add_argument("--no-browser", action="store_true", help="no abrir el navegador; solo mostrar la URL")
    p_auth.add_argument("--port", type=_non_negative_int, default=0, help="puerto local (0 = cualquiera libre)")

    p_sync = sub.add_parser("sync", parents=[common], help="sincroniza actividades")
    p_sync.add_argument("--data-dir", type=Path, required=True, help="carpeta raíz de datos y BD (la misma que Garmin)")
    p_sync.add_argument("--dry-run", action="store_true", help="solo informa; no descarga ni escribe")
    p_sync.add_argument("--limit", type=_non_negative_int, help="máximo de actividades a descargar (0 = solo listar)")
    p_sync.add_argument("--since", type=_date, help="desde esta fecha local (YYYY-MM-DD)")
    p_sync.add_argument("--until", type=_date, help="hasta esta fecha local, incluida (YYYY-MM-DD)")
    p_sync.add_argument("--full", action="store_true", help="recorrer todo el histórico (backfill)")
    p_sync.add_argument("--min-delay", type=_non_negative_float, default=1.0, help="pausa mínima entre actividades, s (%(default)s)")
    p_sync.add_argument("--max-delay", type=_non_negative_float, default=3.0, help="pausa máxima entre actividades, s (%(default)s)")
    p_sync.add_argument("--batch-size", type=_positive_int, default=50, help="actividades por lote (%(default)s)")
    p_sync.add_argument("--batch-pause-min", type=_non_negative_float, default=30.0, help="pausa mínima tras cada lote, s (%(default)s)")
    p_sync.add_argument("--batch-pause-max", type=_non_negative_float, default=90.0, help="pausa máxima tras cada lote, s (%(default)s)")
    p_sync.add_argument(
        "--max-cooldowns",
        type=_non_negative_int,
        default=1,
        help="si Strava devuelve 429 repetidamente: enfriamientos seguidos (15-30 min) "
        "antes de parar; 0 = parar enseguida (%(default)s)",
    )
    p_sync.add_argument(
        "--formats",
        nargs="+",
        default=[f.value for f in DEFAULT_FORMATS],
        metavar="FMT",
        help=f"datos de las actividades exclusivas: {', '.join(f.value for f in Format)}. "
        "Por defecto: todos",
    )

    p_relink = sub.add_parser(
        "relink",
        help="enlaza con Garmin exclusivas ya descargadas (en local, sin pedir nada a Strava)",
        description=(
            "Repasa las actividades de Strava descargadas como exclusivas y sin enlazar, "
            "con las mismas reglas de duplicado que sync, contra las actividades de Garmin "
            "de la BD. Si encuentra la misma actividad, la enlaza (activity_links) y "
            "conserva sus ficheros. Se puede repetir sin efectos."
        ),
    )
    p_relink.add_argument("--data-dir", type=Path, required=True, help="carpeta raíz de datos y BD (la misma que Garmin)")
    p_relink.add_argument("--dry-run", action="store_true", help="solo informa; no escribe nada")
    p_relink.add_argument("-v", "--verbose", action="store_true", help="log detallado")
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
    )


def open_source(tokens_dir: Path) -> StravaSource:
    session = new_session()
    tokens = StravaTokens(tokens_path(tokens_dir), session=session)
    log.info("Autenticación: Strava OAuth2 (atleta %s)", tokens.athlete_id or "?")
    return StravaApiSource(tokens, session=session, budget=RateBudget())


def _sigterm_as_interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def cmd_auth(args: argparse.Namespace) -> int:
    setup_logging(verbose=args.verbose, log_dir=None, name="strava")
    path = tokens_path(args.tokens_dir)
    try:
        client_id = (args.client_id or client_id_from_env_or_file(path) or "").strip()
        if not client_id:
            client_id = input(f"Client ID de tu app ({APP_SETTINGS_URL}): ").strip()
        if not client_id.isdecimal():
            log.error("El Client ID debe ser un número.")
            return EXIT_USAGE
        secret = os.environ.get(CLIENT_SECRET_ENV_VAR) or getpass.getpass("Client Secret: ")
        secret = secret.strip()
        if not secret:
            log.error("Client Secret vacío.")
            return EXIT_USAGE

        state = new_state()

        def show(redirect_uri: str) -> None:
            url = authorize_url(client_id, redirect_uri, state)
            print("\nAbre esta URL, acepta y marca «Ver datos sobre tus actividades privadas»:\n")
            print(f"  {url}\n")
            if not args.no_browser and not args.manual:
                open_browser_later(url)

        if args.manual:
            show(f"http://localhost:{args.port or 8765}/callback")
            print("El navegador mostrará un error de conexión: es normal.")
            redirect = input("Pega aquí la URL completa de la barra de direcciones: ")
        else:
            print(f"Esperando la autorización (máximo {int(AUTH_TIMEOUT_S // 60)} min)...")
            redirect = wait_for_redirect(args.port, AUTH_TIMEOUT_S, show)

        code, scope = parse_redirect(redirect, state)
        check_scope(scope)
        body = exchange_code(new_session(), client_id, secret, code)
        data = tokens_from_exchange(client_id, secret, scope, body)
        save_tokens(path, data)
    except AuthRequiredError as e:
        log.error("%s", e)
        return EXIT_AUTH
    except TransientError as e:
        log.error("Strava no responde ahora (%s); no se ha guardado nada.", e)
        return EXIT_TEMPFAIL
    except (KeyboardInterrupt, EOFError):
        return EXIT_INTERRUPTED
    log.info("Autorizado (atleta %s, permisos: %s).", data.get("athlete_id") or "?", scope)
    log.info("Tokens guardados en %s (permisos 600).", path)
    return EXIT_OK


def cmd_sync(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    options = options_from_args(args, parser)
    log_path = setup_logging(
        verbose=args.verbose,
        log_dir=None if options.dry_run else options.data_dir / "logs",
        name="strava",
    )
    if log_path:
        log.debug("Log en %s", log_path)
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    try:
        result = run_sync(options, lambda: open_source(options.tokens_dir))
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except db.SchemaTooNewError as e:
        log.error("%s", e)
        return EXIT_USAGE
    report_summary(result, options)
    return result.exit_code


def cmd_relink(args: argparse.Namespace) -> int:
    data_dir = args.data_dir.expanduser()
    # Sin BD no hay nada que enlazar: no se crea ni la carpeta de logs.
    writes = not args.dry_run and db.db_path(data_dir).is_file()
    setup_logging(verbose=args.verbose, log_dir=data_dir / "logs" if writes else None, name="strava")
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    try:
        result = run_relink(data_dir, dry_run=args.dry_run)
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
        log.warning("Interrumpido: los enlaces ya creados se conservan; relanza para seguir.")
        return EXIT_INTERRUPTED
    report_relink(result, dry_run=args.dry_run)
    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "auth":
        return cmd_auth(args)
    if args.command == "relink":
        return cmd_relink(args)
    return cmd_sync(args, parser)


if __name__ == "__main__":
    sys.exit(main())
