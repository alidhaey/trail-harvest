"""Datos diarios de salud de Garmin (F-048), con la API falsa. Los valores son inventados."""

from __future__ import annotations

import json
import random
import sqlite3
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from trail_harvest import status
from trail_harvest.backup import registered_hashes
from trail_harvest.collectors.garmin.client import AuthRequiredError, NotAvailableError, SourceError
from trail_harvest.collectors.garmin_health import cli
from trail_harvest.collectors.garmin_health.metrics import (
    METRICS,
    UnsplittableError,
    has_data,
    loses_data,
    split_by_day,
)
from trail_harvest.collectors.garmin_health.sync import SyncOptions, SyncResult, run_sync
from trail_harvest.common import db
from trail_harvest.common.pacing import TransientError
from trail_harvest.verify import verify

TODAY = date(2026, 12, 24)
NAMES = {m.name for m in METRICS}


def hr(day: str, samples: int) -> dict[str, Any]:
    values = [[1_700_000_000_000 + i, 60] for i in range(samples)] or None
    return {"calendarDate": day, "restingHeartRate": 50, "heartRateValues": values}


class FakeHealth:
    """``override[tipo]``: función (inicio, fin) → respuesta, o excepción a lanzar."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.override: dict[str, Any] = {}
        self._by_prefix = sorted(((m.path.split("{")[0], m) for m in METRICS), key=lambda x: -len(x[0]))

    def get_json(self, path: str, params: dict[str, str]) -> Any:
        metric = next(m for prefix, m in self._by_prefix if path.startswith(prefix))
        dates = [p for p in (*path.split("/"), *params.values()) if p[:2] == "20" and p.count("-") == 2]
        start, end = (dates[0], dates[-1]) if dates else ("", "")
        self.calls.append((metric.name, start, end))
        answer = self.override.get(metric.name)
        if isinstance(answer, BaseException):
            raise answer
        if answer is not None:
            return answer(start, end)
        if metric.name == "steps":
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
            return [
                {"calendarDate": (date.fromisoformat(start) + timedelta(days=i)).isoformat(), "totalSteps": 1000 + i}
                for i in range(days)
            ]
        if metric.name == "heart_rate":
            return hr(start, 3)
        return None

    def of(self, name: str) -> list[tuple[str, str]]:
        return [(a, b) for n, a, b in self.calls if n == name]


def sync(tmp_path: Path, source: FakeHealth, *, today: date = TODAY, hour: int = 10, **opts: Any) -> SyncResult:
    opts.setdefault("since", date(2026, 12, 22))
    now = datetime(today.year, today.month, today.day, hour, tzinfo=UTC)
    return run_sync(
        SyncOptions(data_dir=tmp_path, **opts), lambda: source, sleep=lambda s: None, rng=random.Random(1), now=lambda: now, today=lambda: today
    )


def day_file(tmp_path: Path, day: str) -> Path:
    return tmp_path / "garmin/health" / day[:4] / day[5:7] / f"{day}.json"


def metrics_of(tmp_path: Path, day: str) -> dict[str, Any]:
    return json.loads(day_file(tmp_path, day).read_text())["metrics"]


def rows(tmp_path: Path, sql: str) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(tmp_path / db.DB_FILENAME)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


# ---- interpretar respuestas ---------------------------------------------------- #


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"calendarDate": "2016-03-10", "userProfilePK": 7, "restingHeartRate": None, "heartRateValues": None},
        [{"date": "2026-12-22", "charged": None, "bodyBatteryValuesArray": [[1_700_000_000_000, None]]}],
        {"data": [{"stress": {"restProportion": 0}, "wellnessChronology": {"totalDurationInMillis": 86400000}}]},
        [{"calendarDate": "2026-12-22", "totalSteps": None, "stepGoal": 8000}],
        {"sleepWindowConfirmed": True, "overallStressLevel": -1, "lastSevenDaysAvgRestingHeartRate": 50},
    ],
)
def test_has_data_ignores_what_garmin_fills_in_without_measurements(payload: Any) -> None:
    assert not has_data(payload)


def test_has_data_does_not_need_to_know_the_field() -> None:
    assert has_data({"algoQueAunNoExiste": {"nivel": 3}})
    assert has_data({"heartRateValues": [[1_700_000_000_000, None], [1_700_000_120_000, 61]]})


def test_loses_data() -> None:
    assert loses_data(hr("d", 700), hr("d", 0))  # Garmin borró el detalle: queda el resumen
    assert loses_data(hr("d", 700), None)
    assert not loses_data(hr("d", 300), hr("d", 700))
    assert not loses_data(None, hr("d", 1))
    assert not loses_data({"a": 5}, {"a": 0, "nuevo": 1})  # una corrección no es una pérdida


def test_split_by_day_keeps_the_shape_of_a_single_day() -> None:
    assert split_by_day([{"calendarDate": "2026-12-01", "x": 1}]) == {"2026-12-01": [{"calendarDate": "2026-12-01", "x": 1}]}
    nested = [{"generic": {"calendarDate": "2026-12-01"}, "cycling": None}]
    assert split_by_day(nested) == {"2026-12-01": nested}
    weight = {"dailyWeightSummaries": [{"summaryDate": "2026-12-01"}], "totalAverage": {"weight": 1}}
    assert split_by_day(weight) == {"2026-12-01": {"dailyWeightSummaries": [{"summaryDate": "2026-12-01"}]}}
    with pytest.raises(UnsplittableError):
        split_by_day([{"sin": "fecha"}])


# ---- sync ------------------------------------------------------------------------ #


def test_sync_writes_one_private_file_per_day(tmp_path: Path) -> None:
    source = FakeHealth()
    result = sync(tmp_path, source)
    assert (result.exit_code, result.found, result.downloaded, result.failed, result.remaining) == (0, 2, 2, 0, 0)
    assert not day_file(tmp_path, "2026-12-24").exists()  # hoy está a medias
    metrics = metrics_of(tmp_path, "2026-12-23")
    assert metrics["heart_rate"]["response"] == hr("2026-12-23", 3)
    assert metrics["steps"]["response"][0]["calendarDate"] == "2026-12-23"
    assert "hrv" not in metrics  # sin respuesta: solo consta en el índice

    path = day_file(tmp_path, "2026-12-23")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for folder in list(path.parents)[:3]:
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert source.of("steps") == [("2026-12-22", "2026-12-23")]  # una petición para todo el rango
    assert source.of("heart_rate") == [("2026-12-23",) * 2, ("2026-12-22",) * 2]
    assert len(source.of("heart_rate_zones")) == 1  # valor actual: solo una vez

    index = dict(rows(tmp_path, "SELECT metric, status FROM health_metrics WHERE day = '2026-12-23'"))
    assert set(index) == NAMES
    assert {n for n, s in index.items() if s == "data"} == {"steps", "heart_rate"}
    assert rows(tmp_path, "SELECT source, exit_code FROM sync_runs") == [("garmin-health", 0)]


def test_long_history_is_split_in_ranges_newest_first_and_resumes(tmp_path: Path) -> None:
    source = FakeHealth()
    since = date(2026, 10, 15)  # 70 días
    source.override["daily_summary"] = lambda a, b: {
        "data": [
            {"calendarDate": (date.fromisoformat(a) + timedelta(days=i)).isoformat(), "steps": 9}
            for i in range((date.fromisoformat(b) - date.fromisoformat(a)).days + 1)
        ]
    }
    first = sync(tmp_path, source, since=since, limit=40)
    assert (first.found, first.remaining) == (40, 30)
    assert source.of("steps") == [("2026-11-26", "2026-12-23"), ("2026-11-14", "2026-11-25")]
    source.calls.clear()
    second = sync(tmp_path, source, since=since, limit=40, hour=11)
    assert (second.found, second.remaining) == (30, 0)
    assert max(d for d, _ in source.of("heart_rate")) == "2026-11-13"


def test_recent_days_are_asked_again_until_settled(tmp_path: Path) -> None:
    source = FakeHealth()
    source.override["heart_rate"] = lambda a, b: hr(a, 1)
    since = date(2026, 12, 23)
    sync(tmp_path, source, since=since)
    source.calls.clear()
    assert sync(tmp_path, source, since=since, hour=12).downloaded == 0  # recién pedido
    assert source.calls == []
    source.override["heart_rate"] = lambda a, b: hr(a, 700)  # el reloj sincronizó tarde
    until = {"since": since, "until": since}
    sync(tmp_path, source, today=date(2026, 12, 26), **until)
    assert len(metrics_of(tmp_path, "2026-12-23")["heart_rate"]["response"]["heartRateValues"]) == 700
    sync(tmp_path, source, today=date(2027, 1, 5), **until)  # la última vez
    source.calls.clear()
    sync(tmp_path, source, today=date(2027, 1, 9), **until)
    assert source.calls == []


def test_poorer_or_empty_answer_never_replaces_stored_data(tmp_path: Path) -> None:
    source = FakeHealth()
    since = date(2026, 12, 23)
    sync(tmp_path, source, since=since)
    before = day_file(tmp_path, "2026-12-23").read_bytes()
    source.override |= {"heart_rate": lambda a, b: hr(a, 0), "steps": lambda a, b: []}
    result = sync(tmp_path, source, today=date(2027, 6, 1), since=since, until=since)
    assert (result.exit_code, result.downloaded, result.remaining) == (0, 0, 0)
    assert day_file(tmp_path, "2026-12-23").read_bytes() == before
    assert ("heart_rate", "data") in rows(tmp_path, "SELECT metric, status FROM health_metrics")


def test_new_watch_starts_filling_a_type_that_was_empty(tmp_path: Path) -> None:
    source = FakeHealth()
    sync(tmp_path, source)
    source.override["hrv"] = lambda a, b: {"hrvSummary": {"calendarDate": a, "lastNightAvg": 40}}
    sync(tmp_path, source, today=date(2026, 12, 25), since=date(2026, 12, 24))
    assert metrics_of(tmp_path, "2026-12-24")["hrv"]["response"]["hrvSummary"]["lastNightAvg"] == 40


def test_old_days_skip_requests_when_the_summary_is_empty(tmp_path: Path) -> None:
    source = FakeHealth()
    old = {"since": date(2024, 6, 10), "until": date(2024, 6, 11)}
    source.override["sleep_summary"] = lambda a, b: [{"calendarDate": "2024-06-11", "sleepTimeSeconds": 100}]
    source.override["daily_summary"] = lambda a, b: {"data": [{"calendarDate": "2024-06-11", "movement": {"steps": {"value": 9}}}]}
    sync(tmp_path, source, **old)
    assert source.of("hrv") == []
    for name in ("sleep", "heart_rate", "spo2", "fitness_age"):
        assert source.of(name) == [("2024-06-11", "2024-06-11")]


def test_recheck_brings_a_chart_reloaded_in_the_phone(tmp_path: Path) -> None:
    source = FakeHealth()
    old = {"since": date(2026, 7, 27), "until": date(2026, 7, 28)}
    source.override["heart_rate"] = lambda a, b: hr(a, 0)
    source.override["daily_summary"] = lambda a, b: {"data": [{"calendarDate": a, "steps": 9}, {"calendarDate": b, "steps": 9}]}
    sync(tmp_path, source, **old)
    source.calls.clear()
    assert sync(tmp_path, source, hour=20, **old).downloaded == 0
    assert source.calls == []
    source.override["heart_rate"] = lambda a, b: hr(a, 720 if a == "2026-07-27" else 0)
    result = sync(tmp_path, source, hour=21, recheck=True, **old)
    assert (result.downloaded, result.remaining) == (1, 0)
    assert len(metrics_of(tmp_path, "2026-07-27")["heart_rate"]["response"]["heartRateValues"]) == 720


# ---- errores ----------------------------------------------------------------------- #


def test_range_that_garmin_rejects_falls_back_to_single_days(tmp_path: Path) -> None:
    source = FakeHealth()

    def only_one_day(a: str, b: str) -> Any:
        if a != b:
            raise SourceError("HTTP 400")
        return [{"calendarDate": a, "overallStressLevel": 20}]

    source.override["stress"] = only_one_day
    assert sync(tmp_path, source).exit_code == 0
    assert "stress" in metrics_of(tmp_path, "2026-12-22")


def test_failed_type_is_retried_next_time_and_the_rest_is_saved(tmp_path: Path) -> None:
    source = FakeHealth()
    source.override["spo2"] = SourceError("HTTP 400")
    result = sync(tmp_path, source)
    assert (result.exit_code, result.failed, result.remaining) == (1, 2, 2)
    assert "heart_rate" in metrics_of(tmp_path, "2026-12-23")
    source.override.clear()
    source.calls.clear()
    assert sync(tmp_path, source, hour=11).remaining == 0
    assert {n for n, _, _ in source.calls} == {"spo2"}


def test_forbidden_type_does_not_stop_the_rest_but_all_forbidden_does(tmp_path: Path) -> None:
    source = FakeHealth()
    source.override["food"] = AuthRequiredError("nutrition-service: HTTP 403")
    result = sync(tmp_path, source)
    assert (result.exit_code, result.unavailable) == (0, {"food"})
    assert len(source.of("food")) == 1
    assert ("food", "unavailable") in rows(tmp_path, "SELECT metric, status FROM health_metrics")

    source.override = {n: AuthRequiredError("x: HTTP 403") for n in NAMES}
    assert sync(tmp_path / "otro", source).exit_code == 3


def test_denied_type_is_asked_again_when_garmin_gives_access(tmp_path: Path) -> None:
    """B-021: lo denegado se recupera solo; lo que vino vacío, no se vuelve a pedir."""

    def stress(start: str, end: str) -> list[dict[str, Any]]:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
        return [{"calendarDate": d, "avgStressLevel": 30} for d in days]

    def run(day: int, **opts: Any) -> SyncResult:
        source.calls.clear()
        return sync(tmp_path, source, since=date(2026, 9, 1), today=date(2026, 9, day), **opts)

    def count(status: str) -> int:
        return rows(tmp_path, f"SELECT COUNT(*) FROM health_metrics WHERE metric = 'stress' AND status = '{status}'")[0][0]

    source = FakeHealth()
    source.override["stress"] = AuthRequiredError("HTTP 403")
    run(20)
    assert count("unavailable") == 19

    # Sigue denegado: una sola petición, y los días antiguos no cuentan como pendientes.
    result = run(21)
    assert (result.exit_code, result.remaining, len(source.of("stress"))) == (0, 0, 1)
    assert count("unavailable") == 20

    # Ya da acceso: primero los días por pedir (16 a 21) y después los denegados, hasta --limit.
    source.override["stress"] = stress
    run(22, limit=10)
    assert source.of("stress") == [("2026-09-16", "2026-09-21"), ("2026-09-12", "2026-09-15")]
    assert (count("data"), count("unavailable")) == (10, 11)
    run(23)
    assert (count("data"), count("unavailable")) == (22, 0)
    assert "2026-09-01" not in [a for a, _ in source.of("food")]  # vacío: definitivo


def test_auth_and_rate_limit_stop_keeping_what_was_saved(tmp_path: Path) -> None:
    source = FakeHealth()

    def fail_second(a: str, b: str) -> Any:
        if a == "2026-12-22":
            raise AuthRequiredError("HTTP 401")
        return hr(a, 3)

    source.override["heart_rate"] = fail_second
    assert sync(tmp_path, source).exit_code == 3
    assert day_file(tmp_path, "2026-12-23").exists()
    assert not day_file(tmp_path, "2026-12-22").exists()

    class Limited(TransientError):
        category = "rate_limited"

    source.override["heart_rate"] = Limited("429")
    result = sync(tmp_path, source, hour=23, max_cooldowns=0)
    assert (result.exit_code, result.stopped_reason) == (75, "rate_limited")


class ServerDown(TransientError):
    category = "server_error"


def test_type_with_server_errors_does_not_stop_the_rest(tmp_path: Path) -> None:
    """B-011: el 500 de un tipo (comidas) dejaba sin guardar todos los demás."""
    source = FakeHealth()
    source.override["food"] = ServerDown("nutrition-service: HTTP 500")
    result = sync(tmp_path, source)
    assert (result.exit_code, result.stopped_reason, result.failed) == (1, None, 2)
    assert result.failed_types == {"food"}
    assert {"steps", "heart_rate"} <= set(metrics_of(tmp_path, "2026-12-22"))
    assert len(source.of("food")) == 5  # un solo día, con sus reintentos: después no se vuelve a pedir
    saved = rows(tmp_path, "SELECT day, metric FROM health_metrics")
    assert ("2026-12-22", "sleep") in saved
    assert not [d for d, m in saved if m == "food"]
    assert rows(tmp_path, "SELECT value FROM sync_state WHERE key = 'failed_types'") == [("food",)]

    source.override.clear()
    source.calls.clear()
    assert sync(tmp_path, source, hour=11).exit_code == 0
    assert {n for n, _, _ in source.calls} == {"food"}
    assert not rows(tmp_path, "SELECT value FROM sync_state WHERE key = 'failed_types'")


def test_range_type_with_server_errors_does_not_stop_the_rest(tmp_path: Path) -> None:
    source = FakeHealth()
    source.override["steps"] = ServerDown("usersummary-service: HTTP 500")
    result = sync(tmp_path, source, since=date(2026, 10, 1), limit=60)  # varios tramos
    assert (result.exit_code, result.failed_types) == (1, {"steps"})
    assert len(source.of("steps")) == 5
    saved = rows(tmp_path, "SELECT metric FROM health_metrics WHERE day = '2026-11-01'")
    assert ("sleep",) in saved and ("steps",) not in saved


def test_several_types_down_in_a_row_stop_the_run(tmp_path: Path) -> None:
    source = FakeHealth()
    source.override = {n: ServerDown("HTTP 503") for n in NAMES}
    result = sync(tmp_path, source)
    assert (result.exit_code, result.stopped_reason) == (75, "server_error")
    assert len({n for n, _, _ in source.calls}) == 3

    # Los mismos tipos caídos, pero con respuestas entre medias: no es Garmin entero.
    source = FakeHealth()
    source.override = {n: ServerDown("HTTP 500") for n in ("steps", "body_battery", "heart_rate", "food")}
    result = sync(tmp_path / "otro", source)
    assert (result.exit_code, result.failed_types) == (1, set(source.override))


def test_garmin_going_down_midway_stops_keeping_what_was_saved(tmp_path: Path) -> None:
    source = FakeHealth()

    def down_on_second_day(a: str, b: str) -> Any:
        if a == b == "2026-12-22":
            raise ServerDown("HTTP 503")
        return None

    source.override = {m.name: down_on_second_day for m in METRICS if m.kind == "daily"}
    result = sync(tmp_path, source)
    assert (result.exit_code, result.stopped_reason) == (75, "server_error")
    assert day_file(tmp_path, "2026-12-23").exists()
    assert not day_file(tmp_path, "2026-12-22").exists()


def test_not_found_is_no_data(tmp_path: Path) -> None:
    source = FakeHealth()
    source.override |= {"hrv": NotAvailableError("404"), "hrv_summary": NotAvailableError("404")}
    assert sync(tmp_path, source).exit_code == 0
    assert ("hrv", "no_data") in rows(tmp_path, "SELECT metric, status FROM health_metrics")


def test_unreadable_day_file_is_not_overwritten(tmp_path: Path) -> None:
    path = day_file(tmp_path, "2026-12-23")
    path.parent.mkdir(parents=True)
    path.write_text("{a medias")
    assert sync(tmp_path, FakeHealth()).failed == 1
    assert path.read_text() == "{a medias"


def test_crash_between_file_and_index_is_repaired(tmp_path: Path) -> None:
    source = FakeHealth()
    sync(tmp_path, source)
    conn = sqlite3.connect(tmp_path / db.DB_FILENAME)
    with conn:
        conn.execute("UPDATE health_files SET sha256 = 'antiguo'")
    conn.close()
    sync(tmp_path, source, today=date(2026, 12, 25), until=date(2026, 12, 23))
    assert [f for f in verify(tmp_path).findings if f.level in ("error", "warning")] == []


def test_dry_run_neither_asks_nor_writes(tmp_path: Path) -> None:
    source = FakeHealth()
    data_dir = tmp_path / "datos"
    result = sync(data_dir, source, dry_run=True)
    assert (result.exit_code, result.remaining, source.calls) == (0, 2, [])
    assert not data_dir.exists()


def test_history_starts_at_the_first_garmin_activity(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / db.DB_FILENAME)
    db.migrate(conn)
    with conn:
        conn.execute(
            "INSERT INTO activities (source, activity_id, start_time_local, summary_json, first_seen_at) "
            "VALUES ('garmin', '1', '2026-12-20T08:00:00', '{}', 'x')"
        )
    conn.close()
    assert sync(tmp_path, FakeHealth(), since=None).found == 4


# ---- verify, backup y status --------------------------------------------------------- #


def test_verify_backup_and_status_know_the_files(tmp_path: Path) -> None:
    sync(tmp_path, FakeHealth())
    assert [f for f in verify(tmp_path).findings if f.level in ("error", "warning")] == []
    conn = sqlite3.connect(tmp_path / db.DB_FILENAME)
    assert len(registered_hashes(conn)) == 2
    conn.close()
    info = status.collect(tmp_path)["sources"]["garmin-health"]
    assert info["health"] == {"days_with_data": 2, "first_day": "2026-12-22", "last_day": "2026-12-23"}
    assert info["runs"]["last"]["state"] == "ok"

    day_file(tmp_path, "2026-12-22").unlink()
    path = day_file(tmp_path, "2026-12-23")
    path.write_bytes(path.read_bytes().replace(b"60", b"61"))
    path.chmod(0o644)
    checks = {f.check for f in verify(tmp_path).findings}
    assert {"health.missing", "health.sha256", "health.permissions"} <= checks


def test_status_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sync(tmp_path, FakeHealth())
    assert status.run_status(tmp_path) == 0
    assert "Salud (Garmin): 2 días con datos, del 2026-12-22 al 2026-12-23" in capsys.readouterr().out


def test_cli_recheck_needs_since(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        cli.main(["sync", "--data-dir", str(tmp_path), "--recheck"])


def test_cli_rejects_reversed_dates(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        cli.main(["sync", "--data-dir", str(tmp_path), "--since", "2026-12-02", "--until", "2026-12-01"])
