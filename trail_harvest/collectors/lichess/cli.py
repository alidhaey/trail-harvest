"""CLI: ``python -m trail_harvest.collectors.lichess {token,sync}``."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import signal
import sys
from pathlib import Path
from types import FrameType

from ...common import db
from ...common.fsutil import AlreadyRunningError
from ...common.logging_setup import setup_logging
from ...common.pacing import TransientError
from .client import (
    DEFAULT_TOKEN_FILE,
    TOKEN_ENV_VAR,
    TOKEN_SETTINGS_URL,
    AuthRequiredError,
    LichessApiSource,
    LichessSource,
    clean_token,
    find_token,
    new_session,
    save_token,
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

log = logging.getLogger("trail_harvest.lichess")


def _non_negative_int(value: str) -> int:
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("debe ser >= 0")
    return n


def _batch(value: str) -> int:
    n = int(value)
    if not 1 <= n <= 1000:
        raise argparse.ArgumentTypeError("entre 1 y 1000")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trail_harvest.collectors.lichess",
        description="Sincroniza en local tus partidas de ajedrez de Lichess.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--token-file",
        type=Path,
        help=f"fichero del token (por defecto: ${TOKEN_ENV_VAR} o {DEFAULT_TOKEN_FILE})",
    )
    common.add_argument("-v", "--verbose", action="store_true", help="log detallado")

    sub.add_parser(
        "token",
        parents=[common],
        help="guarda el token personal de Lichess (opcional, una vez)",
        description=(
            f"Crea un token SIN scopes en {TOKEN_SETTINGS_URL}. Este comando lo pide sin "
            "mostrarlo (o lo lee de la entrada estándar), comprueba que Lichess lo acepta "
            "y lo guarda con permisos 600."
        ),
    )

    p_sync = sub.add_parser("sync", parents=[common], help="sincroniza partidas")
    p_sync.add_argument("--data-dir", type=Path, required=True, help="carpeta raíz de datos y BD (la misma que Garmin)")
    p_sync.add_argument("--user", help="usuario de Lichess (por defecto, el dueño del token)")
    p_sync.add_argument("--dry-run", action="store_true", help="solo informa; no escribe nada")
    p_sync.add_argument("--limit", type=_non_negative_int, help="máximo de partidas nuevas a guardar")
    p_sync.add_argument("--full", action="store_true", help="repasar todo el histórico (ignora el cursor)")
    p_sync.add_argument("--batch-size", type=_batch, default=300, help="partidas por petición (%(default)s)")
    p_sync.add_argument(
        "--max-cooldowns",
        type=_non_negative_int,
        default=1,
        help="si Lichess sigue limitando: enfriamientos (10-20 min) antes de parar (%(default)s)",
    )
    return parser


def _sigterm_as_interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def cmd_token(args: argparse.Namespace) -> int:
    """Pide el token, lo valida contra Lichess y solo entonces lo guarda."""
    setup_logging(verbose=args.verbose, log_dir=None, name="lichess")
    try:
        if sys.stdin.isatty():
            print(f"Crea el token en {TOKEN_SETTINGS_URL} sin marcar ningún permiso (scope).")
            raw = getpass.getpass("Token de Lichess: ")
        else:
            raw = sys.stdin.readline()
        token = clean_token(raw, "la entrada")
        profile = LichessApiSource(token, session=new_session()).account()
        path = save_token(token, args.token_file)
    except AuthRequiredError as e:
        log.error("%s", e)
        return EXIT_AUTH
    except TransientError as e:
        log.error("Lichess no responde ahora (%s); el token no se ha guardado.", e)
        return EXIT_TEMPFAIL
    except (KeyboardInterrupt, EOFError):
        return EXIT_INTERRUPTED
    log.info("Token válido (cuenta %s), guardado en %s (permisos 600).", profile.get("username", "?"), path)
    if args.token_file is None and os.environ.get(TOKEN_ENV_VAR):
        log.warning("Ojo: %s está definida y tiene prioridad sobre el fichero.", TOKEN_ENV_VAR)
    return EXIT_OK


def open_source(token_file: Path | None) -> LichessSource:
    token = find_token(token_file)
    log.info("Autenticación: %s", "token personal" if token else "anónima (sin token)")
    return LichessApiSource(token, session=new_session())


def cmd_sync(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    options = SyncOptions(
        data_dir=args.data_dir.expanduser(),
        user=args.user,
        dry_run=args.dry_run,
        limit=args.limit,
        full=args.full,
        batch_size=args.batch_size,
        max_cooldowns=args.max_cooldowns,
        token_file=args.token_file,
    )
    log_path = setup_logging(
        verbose=args.verbose,
        log_dir=None if options.dry_run else options.data_dir / "logs",
        name="lichess",
    )
    if log_path:
        log.debug("Log en %s", log_path)
    try:
        has_token = find_token(options.token_file) is not None
    except AuthRequiredError as e:
        log.error("%s", e)
        return EXIT_AUTH
    if not has_token and not options.user:
        parser.error(f"sin token hay que indicar --user (o guarda uno con `token`, o define ${TOKEN_ENV_VAR})")
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    try:
        result = run_sync(options, lambda: open_source(options.token_file))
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
    if args.command == "token":
        return cmd_token(args)
    return cmd_sync(args, parser)


if __name__ == "__main__":
    sys.exit(main())
