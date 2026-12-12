"""Parseo y validación de la CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from trail_harvest.collectors.garmin.cli import build_parser, options_from_args
from trail_harvest.collectors.garmin.models import Format


def _opts(*argv: str):  # type: ignore[no-untyped-def]
    parser = build_parser()
    return options_from_args(parser.parse_args(["sync", *argv]), parser)


def test_defaults(tmp_path: Path) -> None:
    o = _opts("--data-dir", str(tmp_path))
    assert o.formats == (Format.ORIGINAL,)
    assert (o.min_delay, o.max_delay) == (2.0, 6.0)
    assert (o.batch_size, o.batch_pause_min, o.batch_pause_max) == (50, 60.0, 180.0)
    assert o.max_cooldowns == 3
    assert o.limit is None and not o.full and not o.dry_run
    assert str(o.tokens_dir) == "~/.garminconnect"


def test_formats_are_combinable(tmp_path: Path) -> None:
    o = _opts("--data-dir", str(tmp_path), "--formats", "original,gpx", "json", "gpx")
    assert o.formats == (Format.ORIGINAL, Format.GPX, Format.JSON)


@pytest.mark.parametrize(
    "argv",
    [
        ["--formats", "kml"],
        ["--min-delay", "30", "--max-delay", "10"],
        ["--batch-pause-min", "900", "--batch-pause-max", "300"],
        ["--since", "2026-05-01", "--until", "2026-04-01"],
        ["--since", "01/05/2026"],
        ["--limit", "-1"],
    ],
)
def test_invalid_arguments(tmp_path: Path, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        _opts("--data-dir", str(tmp_path), *argv)
    assert exc.value.code == 2


def test_data_dir_is_required() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["sync"])


def test_no_credential_arguments_exist() -> None:
    """Las credenciales nunca se pasan por argumento de CLI."""
    parser = build_parser()
    subparsers = next(a for a in parser._actions if a.dest == "command")
    for sub in subparsers.choices.values():  # type: ignore[union-attr]
        options = {opt for action in sub._actions for opt in action.option_strings}
        assert not {o for o in options if "pass" in o or "email" in o or "user" in o}
