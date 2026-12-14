"""``python -m trail_harvest sync --all`` y el fichero de configuración (F-026)."""

from __future__ import annotations

from pathlib import Path

import pytest

from trail_harvest import cli
from trail_harvest.config import (
    DEFAULT_CONFIG_FILE,
    KNOWN_SOURCES,
    Config,
    ConfigError,
    load_config,
    options_to_argv,
    parse_config,
)


class FakeCollectors:
    """Recolectores falsos: registran sus argumentos y devuelven un código."""

    def __init__(self, codes: dict[str, int | BaseException] | None = None, bad_options: set[str] | None = None):
        self.codes = codes or {}
        self.bad_options = bad_options or set()
        self.calls: list[tuple[str, list[str]]] = []
        self.parsed: list[str] = []

    def mapping(self) -> dict[str, tuple[cli.Main, cli.Parse]]:
        return {s: (self._main(s), self._parse(s)) for s in KNOWN_SOURCES}

    def _main(self, source: str) -> cli.Main:
        def main(argv: list[str]) -> int:
            self.calls.append((source, argv))
            outcome = self.codes.get(source, 0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        return main

    def _parse(self, source: str) -> cli.Parse:
        def parse(argv: list[str]) -> object:
            self.parsed.append(source)
            if source in self.bad_options:
                raise SystemExit(2)
            return argv

        return parse


def _run(argv: list[str], config: Config, fakes: FakeCollectors) -> int:
    args = cli.build_parser().parse_args(argv)
    return cli.run_all(args, config, fakes.mapping())


# ---- fichero de configuración ------------------------------------------------ #


def test_defaults_without_file() -> None:
    c = load_config()  # HOME aislado: no hay fichero
    assert c == Config()
    assert c.sources == ("garmin", "strava", "lichess", "chesscom", "fics")
    assert c.data_dir is None and c.path is None


def test_load_file(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text(
        'data_dir = "~/datos/th"\n'
        'sources = ["lichess", "garmin"]\n'
        "[garmin]\nformats = [\"original\", \"gpx\"]\nmax_cooldowns = 1\nfull = false\n"
        "[lichess]\nbatch_size = 100\n",
        encoding="utf-8",
    )
    c = load_config(f)
    assert c.path == f
    assert c.data_dir == Path("~/datos/th").expanduser()
    assert c.sources == ("lichess", "garmin")
    assert c.argv("garmin") == ["--formats", "original", "gpx", "--max-cooldowns", "1"]
    assert c.argv("lichess") == ["--batch-size", "100"]
    assert c.argv("strava") == []


def test_default_file_location_is_read(isolated_home: Path) -> None:
    f = DEFAULT_CONFIG_FILE.expanduser()
    f.parent.mkdir(parents=True)
    f.write_text('sources = ["chesscom"]\n', encoding="utf-8")
    assert load_config().sources == ("chesscom",)


def test_explicit_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no existe"):
        load_config(tmp_path / "nada.toml")


def test_invalid_toml(tmp_path: Path) -> None:
    f = tmp_path / "config.toml"
    f.write_text("sources = [\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="config.toml"):
        load_config(f)


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({"sources": ["garmin", "chessbase"]}, "fuente desconocida"),
        ({"sources": "garmin"}, "lista"),
        ({"sources": ["garmin", "garmin"]}, "repite"),
        ({"data_dir": 3}, "data_dir"),
        ({"otra": 1}, "clave desconocida"),
        ({"garmin": 1}, "sección"),
        ({"chesscom": {"user": "alguien"}}, "cuentas no van"),
        ({"garmin": {"data_dir": "/x"}}, "arriba"),
        ({"garmin": {"dry_run": True}}, "sync --all"),
        ({"garmin": {"x": {"y": 1}}}, "no admitido"),
    ],
)
def test_invalid_config(data: dict, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config(data)


def test_options_to_argv() -> None:
    assert options_to_argv({"full": True, "dry": False, "min_delay": 1.5, "formats": ["a", "b"], "since": "2026-01-01"}) == [
        "--full",
        "--min-delay",
        "1.5",
        "--formats",
        "a",
        "b",
        "--since",
        "2026-01-01",
    ]


def test_generated_options_are_valid_for_the_real_collectors(tmp_path: Path) -> None:
    c = parse_config(
        {
            "garmin": {"formats": ["original", "gpx"], "max_cooldowns": 0, "min_delay": 1, "max_delay": 2},
            "strava": {"formats": ["detail"], "batch_size": 10},
            "lichess": {"batch_size": 100, "full": True},
            "chesscom": {"full": True},
            "fics": {"full": True, "max_cooldowns": 0},
        }
    )
    real = cli._collectors()
    for source in KNOWN_SOURCES:
        args = real[source][1](["sync", "--data-dir", str(tmp_path), *c.argv(source)])
        assert args.command == "sync"  # type: ignore[attr-defined]


# ---- sync --all ---------------------------------------------------------------- #


def test_all_runs_every_source_in_order(tmp_path: Path) -> None:
    fakes = FakeCollectors()
    config = parse_config({"data_dir": str(tmp_path), "garmin": {"formats": ["original", "gpx"]}})
    assert _run(["sync", "--all"], config, fakes) == 0
    assert [s for s, _ in fakes.calls] == ["garmin", "strava", "lichess", "chesscom", "fics"]
    assert fakes.calls[0][1] == ["sync", "--data-dir", str(tmp_path), "--formats", "original", "gpx"]
    assert fakes.calls[3][1] == ["sync", "--data-dir", str(tmp_path)]
    assert list((tmp_path / "logs").glob("all-*.log"))


def test_own_log_has_every_header_even_if_collectors_reconfigure_logging(tmp_path: Path) -> None:
    from trail_harvest.common.logging_setup import setup_logging

    class Reconfiguring(FakeCollectors):
        def _main(self, source: str) -> cli.Main:
            def main(argv: list[str]) -> int:
                setup_logging(verbose=False, log_dir=tmp_path / "logs", name=source)  # como los reales
                return 0

            return main

    assert _run(["sync", "--all", "--data-dir", str(tmp_path)], Config(), Reconfiguring()) == 0
    (own,) = (tmp_path / "logs").glob("all-*.log")
    text = own.read_text(encoding="utf-8")
    for source in KNOWN_SOURCES:
        assert f"══ {source} ══" in text
    for source in KNOWN_SOURCES[:-1]:
        nxt = KNOWN_SOURCES[KNOWN_SOURCES.index(source) + 1]
        (theirs,) = (tmp_path / "logs").glob(f"{source}-*.log")
        assert f"══ {nxt} ══" not in theirs.read_text(encoding="utf-8")
    assert "chesscom :   0  ok" in text


def test_named_sources_and_overrides(tmp_path: Path) -> None:
    fakes = FakeCollectors()
    config = parse_config({"data_dir": "/no/se/usa", "lichess": {"max_cooldowns": 3}})
    argv = ["sync", "chesscom", "lichess", "--data-dir", str(tmp_path), "--max-cooldowns", "0", "--dry-run", "-v"]
    assert _run(argv, config, fakes) == 0
    assert [s for s, _ in fakes.calls] == ["chesscom", "lichess"]
    assert fakes.calls[1][1] == [
        "sync", "--data-dir", str(tmp_path), "--max-cooldowns", "3", "--max-cooldowns", "0", "--dry-run", "-v",
    ]
    assert not (tmp_path / "logs").exists()  # dry-run: sin log


def test_failure_does_not_stop_the_rest_and_first_code_wins(tmp_path: Path) -> None:
    fakes = FakeCollectors({"strava": 3, "lichess": 75})
    assert _run(["sync", "--all", "--data-dir", str(tmp_path)], Config(), fakes) == 3
    assert [s for s, _ in fakes.calls] == list(KNOWN_SOURCES)


def test_unexpected_error_and_exit_in_a_collector(tmp_path: Path) -> None:
    fakes = FakeCollectors({"garmin": RuntimeError("roto"), "strava": SystemExit(2)})
    assert _run(["sync", "--all", "--data-dir", str(tmp_path)], Config(), fakes) == 1
    assert [s for s, _ in fakes.calls] == list(KNOWN_SOURCES)


def test_interrupt_stops_the_remaining(tmp_path: Path) -> None:
    fakes = FakeCollectors({"strava": KeyboardInterrupt()})
    assert _run(["sync", "--all", "--data-dir", str(tmp_path)], Config(), fakes) == 130
    assert [s for s, _ in fakes.calls] == ["garmin", "strava"]

    fakes = FakeCollectors({"garmin": 130})
    assert _run(["sync", "--all", "--data-dir", str(tmp_path)], Config(), fakes) == 130
    assert [s for s, _ in fakes.calls] == ["garmin"]


def test_bad_options_stop_before_running_anything(tmp_path: Path) -> None:
    fakes = FakeCollectors(bad_options={KNOWN_SOURCES[-1]})  # la última: se validan todas antes
    assert _run(["sync", "--all", "--data-dir", str(tmp_path)], Config(), fakes) == 2
    assert fakes.calls == []
    assert fakes.parsed == list(KNOWN_SOURCES)


def test_missing_data_dir_and_unknown_source(tmp_path: Path) -> None:
    fakes = FakeCollectors()
    assert _run(["sync", "--all"], Config(), fakes) == 2
    assert _run(["sync", "chessbase", "--data-dir", str(tmp_path)], Config(), fakes) == 2
    assert fakes.calls == []


def test_main_usage_errors(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["sync"])
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(["sync", "--all", "garmin"])
    with pytest.raises(SystemExit):
        cli.main(["sync", "--all", "--max-cooldowns", "-1"])
    assert cli.main(["sync", "--all", "--config", str(tmp_path / "nada.toml")]) == 2
