"""CLI: ``python -m trail_harvest.collectors.garmin_health sync``."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from ...common import db
from ...common.fsutil import AlreadyRunningError
from ...common.logging_setup import setup_logging
from ...common.runner import EXIT_LOCKED, EXIT_USAGE
from ..garmin.auth import DEFAULT_TOKENS_DIR
from ..garmin.cli import _date, _non_negative_int, _sigterm_as_interrupt, _source_factory, resolve_auth
from ..garmin.models import AuthMode
from ..garmin.personal_api import API_KEY_ENV_VAR, DEFAULT_API_KEY_FILE
from .sync import DEFAULT_LIMIT, SyncOptions, report_summary, run_sync

log = logging.getLogger("trail_harvest.garmin_health")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m trail_harvest.collectors.garmin_health",
        description="Sincroniza en local tus datos diarios de salud de Garmin (pasos, pulsaciones, sueño…).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("sync", help="sincroniza los días que faltan, del más reciente al más antiguo")
    p.add_argument("--data-dir", type=Path, required=True, help="carpeta raíz de datos y BD (la misma que Garmin)")
    p.add_argument("--dry-run", action="store_true", help="solo informa; no pide ni escribe nada")
    p.add_argument("--limit", type=_non_negative_int, default=DEFAULT_LIMIT, help="máximo de días por ejecución (%(default)s)")
    p.add_argument("--since", type=_date, help="desde este día (por defecto, el de tu primera actividad de Garmin)")
    p.add_argument("--until", type=_date, help="hasta este día, incluido (por defecto, ayer)")
    p.add_argument(
        "--recheck",
        action="store_true",
        help="vuelve a pedir los días indicados con --since aunque ya estén (p. ej. tras «Recargar gráfico» en el móvil)",
    )
    p.add_argument(
        "--refresh-days",
        type=_non_negative_int,
        default=5,
        help="se vuelve a pedir un día hasta que pasan estos, por si el reloj sincroniza tarde (%(default)s)",
    )
    p.add_argument(
        "--max-cooldowns",
        type=_non_negative_int,
        default=1,
        help="si Garmin bloquea: enfriamientos seguidos (30-60 min) antes de parar (%(default)s)",
    )
    p.add_argument("--auth", choices=[m.value for m in AuthMode], default=AuthMode.AUTO.value, help="como en Garmin (%(default)s)")
    p.add_argument("--tokens-dir", type=Path, default=DEFAULT_TOKENS_DIR, help="directorio de tokens (%(default)s)")
    p.add_argument(
        "--api-key-file", type=Path, help=f"fichero con la clave (por defecto: ${API_KEY_ENV_VAR} o {DEFAULT_API_KEY_FILE})"
    )
    p.add_argument("-v", "--verbose", action="store_true", help="log detallado")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.since and args.until and args.since > args.until:
        parser.error("--since no puede ser posterior a --until")
    if args.recheck and not args.since:
        parser.error("--recheck necesita --since (y, si quieres, --until)")
    options = SyncOptions(
        data_dir=args.data_dir.expanduser(),
        dry_run=args.dry_run,
        limit=args.limit,
        since=args.since,
        until=args.until,
        recheck=args.recheck,
        refresh_days=args.refresh_days,
        max_cooldowns=args.max_cooldowns,
        tokens_dir=args.tokens_dir,
        auth=resolve_auth(AuthMode(args.auth), args.api_key_file),
        api_key_file=args.api_key_file,
    )
    setup_logging(
        verbose=args.verbose, log_dir=None if options.dry_run else options.data_dir / "logs", name="garmin-health"
    )
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    try:
        result = run_sync(options, lambda: _source_factory(options, sys.stdin.isatty()))  # type: ignore[arg-type, return-value]
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except db.SchemaTooNewError as e:
        log.error("%s", e)
        return EXIT_USAGE
    report_summary(result, options)
    return result.exit_code
