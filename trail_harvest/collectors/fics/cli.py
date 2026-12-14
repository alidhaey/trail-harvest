"""CLI: ``python -m trail_harvest.collectors.fics {user,sync}``."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from dataclasses import replace
from pathlib import Path
from types import FrameType

from ...common import db
from ...common.fsutil import AlreadyRunningError
from ...common.logging_setup import setup_logging
from ...common.pacing import TransientError
from . import client
from .client import (
    DEFAULT_USER_FILE,
    USER_ENV_VAR,
    FicsLiveSource,
    FicsSource,
    FicsWebClient,
    SourceError,
    UserNotFoundError,
    check_username,
    find_user,
    new_session,
    save_user,
)
from .models import SyncOptions
from .sync import (
    EXIT_AUTH,
    EXIT_INTERRUPTED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    EXIT_USAGE,
    report_summary,
    run_sync,
)

log = logging.getLogger("trail_harvest.fics")


def _non_negative_int(value: str) -> int:
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("debe ser >= 0")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trail_harvest.collectors.fics",
        description="Sincroniza en local tus partidas de ajedrez de FICS (desde ficsgames.org).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--user-file",
        type=Path,
        help=f"fichero del usuario (por defecto: ${USER_ENV_VAR} o {DEFAULT_USER_FILE})",
    )
    common.add_argument("-v", "--verbose", action="store_true", help="log detallado")

    p_user = sub.add_parser(
        "user",
        parents=[common],
        help="guarda tu usuario de FICS (una vez)",
        description="Comprueba con `finger` en el servidor de FICS que el usuario existe y lo guarda con permisos 600.",
    )
    p_user.add_argument("username", help="tu nombre de usuario en FICS (no es secreto)")

    p_sync = sub.add_parser("sync", parents=[common], help="sincroniza partidas")
    p_sync.add_argument("--data-dir", type=Path, required=True, help="carpeta raíz de datos y BD (la misma que Garmin)")
    p_sync.add_argument("--user", help="usuario de FICS (por defecto, el guardado con `user`)")
    p_sync.add_argument("--dry-run", action="store_true", help="solo informa; no escribe nada")
    p_sync.add_argument("--full", action="store_true", help="volver a pedir todos los años, desde 1999")
    p_sync.add_argument(
        "--max-cooldowns",
        type=_non_negative_int,
        default=1,
        help="si ficsgames.org sigue limitando: enfriamientos (20-40 min) antes de parar (%(default)s)",
    )
    return parser


def _sigterm_as_interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def cmd_user(args: argparse.Namespace) -> int:
    """Comprueba con ``finger`` que el usuario existe y solo entonces lo guarda."""
    setup_logging(verbose=args.verbose, log_dir=None, name="fics")
    try:
        username = check_username(args.username)
        canonical = client.finger(username).name
        path = save_user(canonical, args.user_file)
    except UserNotFoundError as e:
        log.error("%s; no se ha guardado nada.", e)
        return EXIT_AUTH
    except SourceError as e:
        log.error("%s", e)
        return EXIT_USAGE
    except TransientError as e:
        log.error("El servidor de FICS no responde ahora (%s); no se ha guardado nada.", e)
        return EXIT_TEMPFAIL
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    log.info("Usuario %s comprobado, guardado en %s (permisos 600).", canonical, path)
    if args.user_file is None and os.environ.get(USER_ENV_VAR):
        log.warning("Ojo: %s está definida y tiene prioridad sobre el fichero.", USER_ENV_VAR)
    return EXIT_OK


def open_source() -> FicsSource:
    log.info("FICS: ficsgames.org (partidas) y freechess.org (finger), sin autenticación")
    return FicsLiveSource(FicsWebClient(session=new_session()))


def cmd_sync(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    options = SyncOptions(
        data_dir=args.data_dir.expanduser(),
        user=args.user,
        dry_run=args.dry_run,
        full=args.full,
        max_cooldowns=args.max_cooldowns,
        user_file=args.user_file,
    )
    log_path = setup_logging(
        verbose=args.verbose,
        log_dir=None if options.dry_run else options.data_dir / "logs",
        name="fics",
    )
    if log_path:
        log.debug("Log en %s", log_path)
    try:
        user = check_username(options.user) if options.user else find_user(options.user_file)
    except SourceError as e:
        log.error("%s", e)
        return EXIT_USAGE
    if not user:
        parser.error(f"falta el usuario: guárdalo con `user NOMBRE`, usa --user o define ${USER_ENV_VAR}")
    options = replace(options, user=user)
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    try:
        result = run_sync(options, open_source)
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except db.SchemaTooNewError as e:
        log.error("%s", e)
        return EXIT_USAGE
    report_summary(result, options)
    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "user":
        return cmd_user(args)
    return cmd_sync(args, parser)


if __name__ == "__main__":
    sys.exit(main())
