"""Cliente HTTP de Strava, tokens OAuth2, presupuesto de peticiones y CLI."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest

from trail_harvest.collectors.strava import cli
from trail_harvest.collectors.strava.auth import (
    StravaTokens,
    authorize_url,
    check_scope,
    parse_redirect,
    save_tokens,
    tokens_from_exchange,
)
from trail_harvest.collectors.strava.client import (
    AuthRequiredError,
    DailyLimitError,
    NotAvailableError,
    RateBudget,
    RateLimitedError,
    StravaApiSource,
)
from trail_harvest.collectors.strava.download import streams_to_gpx
from trail_harvest.collectors.strava.models import RemoteActivity, garmin_ids_from_external, guess_origin
from trail_harvest.common import db
from trail_harvest.common.logging_setup import redact

from .conftest import FakeSleep

# Instante fijo: 2026-12-12 10:07:00 UTC (minuto 7 de un cuarto de hora).
NOW = 1797070020.0


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Resp:
    def __init__(self, status: int, body: Any = None, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("sin cuerpo")
        return self._body


class FakeHttp:
    """Sesión ``requests`` falsa: respuestas en cola por método."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.gets: list[dict[str, Any]] = []
        self.post_responses: list[Resp] = []
        self.get_responses: list[Resp] = []

    def post(self, url: str, data: dict[str, str], timeout: float) -> Resp:
        self.posts.append({"url": url, "data": data})
        return self.post_responses.pop(0)

    def get(self, url: str, headers: dict[str, str], params: dict[str, str] | None, timeout: float) -> Resp:
        self.gets.append({"url": url, "headers": headers, "params": params})
        return self.get_responses.pop(0)


def _token_file(tmp_path: Path, **overrides: Any) -> Path:
    data = {
        "client_id": "106604",
        "client_secret": "s3cr3t",
        "access_token": "old-access",
        "refresh_token": "old-refresh",
        "expires_at": NOW + 5 * 3600,
        "scope": "read,activity:read_all",
        "athlete_id": 33652708,
    }
    data.update(overrides)
    path = tmp_path / "strava" / "trail-harvest.json"
    save_tokens(path, data)
    return path


# --------------------------------------------------------------------------- #
# Tokens
# --------------------------------------------------------------------------- #


def test_fresh_token_is_reused(tmp_path: Path) -> None:
    http = FakeHttp()
    tokens = StravaTokens(_token_file(tmp_path), session=http, clock=Clock())  # type: ignore[arg-type]

    assert tokens.access_token() == "old-access"
    assert not http.posts
    assert tokens.athlete_id == "33652708"


def test_expiring_token_is_refreshed_and_new_refresh_token_saved(tmp_path: Path) -> None:
    path = _token_file(tmp_path, expires_at=NOW + 600)
    http = FakeHttp()
    http.post_responses.append(
        Resp(200, {"access_token": "new-access", "refresh_token": "new-refresh", "expires_at": NOW + 21600})
    )
    tokens = StravaTokens(path, session=http, clock=Clock())  # type: ignore[arg-type]

    assert tokens.access_token() == "new-access"
    assert http.posts[0]["data"]["grant_type"] == "refresh_token"
    assert http.posts[0]["data"]["refresh_token"] == "old-refresh"
    saved = json.loads(path.read_text())
    assert saved["refresh_token"] == "new-refresh"
    assert saved["client_secret"] == "s3cr3t"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_rejected_refresh_requires_auth(tmp_path: Path) -> None:
    http = FakeHttp()
    http.post_responses.append(Resp(400, {"message": "Bad Request"}))
    tokens = StravaTokens(_token_file(tmp_path, expires_at=0), session=http, clock=Clock())  # type: ignore[arg-type]

    with pytest.raises(AuthRequiredError, match="auth"):
        tokens.access_token()


def test_missing_token_file_requires_auth(tmp_path: Path) -> None:
    with pytest.raises(AuthRequiredError, match="strava auth"):
        StravaTokens(tmp_path / "nope.json", session=FakeHttp())  # type: ignore[arg-type]


def test_tokens_repr_has_no_secrets(tmp_path: Path) -> None:
    tokens = StravaTokens(_token_file(tmp_path), session=FakeHttp(), clock=Clock())  # type: ignore[arg-type]
    assert "s3cr3t" not in repr(tokens) and "old-" not in repr(tokens)


# --------------------------------------------------------------------------- #
# Flujo de autorización
# --------------------------------------------------------------------------- #


def test_authorize_url_requests_activity_scope() -> None:
    url = authorize_url("106604", "http://localhost:8765/callback", "xyz")
    assert "client_id=106604" in url
    assert "scope=read%2Cactivity%3Aread_all" in url
    assert "state=xyz" in url


def test_parse_redirect() -> None:
    code, scope = parse_redirect(
        "http://localhost:8765/callback?state=xyz&code=abc&scope=read,activity:read_all", "xyz"
    )
    assert (code, scope) == ("abc", "read,activity:read_all")
    with pytest.raises(AuthRequiredError, match="state"):
        parse_redirect("http://localhost/callback?state=otro&code=abc", "xyz")
    with pytest.raises(AuthRequiredError, match="access_denied"):
        parse_redirect("http://localhost/callback?state=xyz&error=access_denied", "xyz")


def test_check_scope() -> None:
    check_scope("read,activity:read_all")
    check_scope("read,activity:read")  # solo avisa
    with pytest.raises(AuthRequiredError):
        check_scope("read")


def test_tokens_from_exchange_keeps_athlete_id() -> None:
    data = tokens_from_exchange(
        "1", "s", "read", {"access_token": "a", "refresh_token": "r", "expires_at": 5, "athlete": {"id": 42}}
    )
    assert data["athlete_id"] == 42 and data["client_secret"] == "s"


# --------------------------------------------------------------------------- #
# Cliente HTTP
# --------------------------------------------------------------------------- #


class StaticTokens:
    def __init__(self) -> None:
        self.forced = 0

    def access_token(self, *, force: bool = False) -> str:
        self.forced += force
        return "tok-forced" if force else "tok"


def _source(http: FakeHttp, clock: Clock | None = None) -> tuple[StravaApiSource, StaticTokens, FakeSleep]:
    sleep = FakeSleep()
    tokens = StaticTokens()
    budget = RateBudget(sleep=sleep, wall_clock=clock or Clock())
    return StravaApiSource(tokens, session=http, budget=budget), tokens, sleep  # type: ignore[arg-type]


def test_list_uses_before_cursor() -> None:
    http = FakeHttp()
    http.get_responses.append(Resp(200, []))
    source, _, _ = _source(http)

    source.list_activities(1500000000, 200)

    assert http.gets[0]["url"].endswith("/athlete/activities")
    assert http.gets[0]["params"] == {"per_page": "200", "page": "1", "before": "1500000000"}
    assert http.gets[0]["headers"]["Authorization"] == "Bearer tok"


def test_401_renews_token_once() -> None:
    http = FakeHttp()
    http.get_responses += [Resp(401), Resp(200, {"id": 1})]
    source, tokens, _ = _source(http)

    assert source.get_activity("1") == {"id": 1}
    assert tokens.forced == 1
    assert http.gets[1]["headers"]["Authorization"] == "Bearer tok-forced"


def test_streams_404_is_not_available() -> None:
    http = FakeHttp()
    http.get_responses.append(Resp(404, {}))
    source, _, _ = _source(http)

    with pytest.raises(NotAvailableError):
        source.get_streams("5")


def test_rejects_non_numeric_ids() -> None:
    source, _, _ = _source(FakeHttp())
    with pytest.raises(Exception, match="no válido"):
        source.get_activity("../athlete")


# --------------------------------------------------------------------------- #
# Presupuesto
# --------------------------------------------------------------------------- #


def _headers(usage_15: int, usage_day: int) -> dict[str, str]:
    return {
        "X-ReadRateLimit-Limit": "100,1000",
        "X-ReadRateLimit-Usage": f"{usage_15},{usage_day}",
        "X-RateLimit-Limit": "200,2000",
        "X-RateLimit-Usage": f"{usage_15},{usage_day}",
    }


def test_budget_waits_for_next_window_when_15min_exhausted() -> None:
    http = FakeHttp()
    http.get_responses += [Resp(200, {"id": 1}, _headers(97, 300)), Resp(200, {"id": 2}, _headers(1, 301))]
    source, _, sleep = _source(http)

    source.get_activity("1")
    source.get_activity("2")

    # 10:07:00 → siguiente ventana 10:15:00 = 480 s (+5 s de margen)
    assert sleep.calls == [485.0]


def test_budget_does_not_wait_below_threshold() -> None:
    http = FakeHttp()
    http.get_responses += [Resp(200, {"id": 1}, _headers(50, 300)), Resp(200, {"id": 2}, _headers(51, 301))]
    source, _, sleep = _source(http)

    source.get_activity("1")
    source.get_activity("2")

    assert sleep.calls == []


def test_budget_stops_when_daily_exhausted() -> None:
    http = FakeHttp()
    http.get_responses.append(Resp(200, {"id": 1}, _headers(10, 998)))
    source, _, _ = _source(http)
    source.get_activity("1")

    with pytest.raises(DailyLimitError) as info:
        source.get_activity("2")
    # 10:07 UTC → medianoche UTC: 13 h 53 min
    assert info.value.retry_after == pytest.approx(13 * 3600 + 53 * 60)


def test_budget_window_rolls_over() -> None:
    clock = Clock()
    budget = RateBudget(sleep=FakeSleep(), wall_clock=clock)
    budget.update(_headers(99, 998))
    clock.now += 86400  # al día siguiente ya no está agotado
    assert not budget.day_exhausted()
    budget.before_request()


def test_429_waits_until_next_window() -> None:
    http = FakeHttp()
    http.get_responses.append(Resp(429, {}, _headers(60, 300)))
    source, _, _ = _source(http)

    with pytest.raises(RateLimitedError) as info:
        source.get_activity("1")
    assert info.value.retry_after == pytest.approx(485.0)


# --------------------------------------------------------------------------- #
# Modelos, GPX, BD y CLI
# --------------------------------------------------------------------------- #


def test_remote_activity_strips_fake_local_z() -> None:
    a = RemoteActivity.from_api(
        {"id": 7, "start_date": "2016-03-01T08:00:00Z", "start_date_local": "2016-03-01T09:00:00Z", "elapsed_time": 60}
    )
    assert a.start_time_utc == "2016-03-01T08:00:00Z"
    assert a.start_time_local == "2016-03-01T09:00:00"
    assert a.start_epoch == 1456819200


def test_origin_and_garmin_external_id() -> None:
    assert garmin_ids_from_external("garmin_push_12345678901") == ["12345678901"]
    assert garmin_ids_from_external("garmin_ping_99") == ["99"]
    assert garmin_ids_from_external("garmin_push_3866640603-3866640619-3866640556") == [
        "3866640603",
        "3866640619",
        "3866640556",
    ]
    assert garmin_ids_from_external("12345.fit") == []
    assert guess_origin({"external_id": "garmin_push_1"}) == "garmin"
    assert guess_origin({"device_name": "Polar V800"}) == "polar"
    assert guess_origin({"device_name": "Strava iPhone App"}) == "strava"
    assert guess_origin({"manual": True}) == "manual"
    assert guess_origin({}) is None


def test_gpx_without_gps_is_none() -> None:
    assert streams_to_gpx({"start_date": "2016-03-01T08:00:00Z"}, {"time": {"data": [0, 1]}}) is None


def test_gpx_escapes_name() -> None:
    gpx = streams_to_gpx(
        {"start_date": "2016-03-01T08:00:00Z", "name": "Ruta <A&B>"},
        {"latlng": {"data": [[1.0, 2.0]]}},
    )
    assert gpx is not None and b"Ruta &lt;A&amp;B&gt;" in gpx


def test_migration_v1_to_v2_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "trail-harvest.db"
    conn = db.connect(path)
    conn.executescript(f"BEGIN;\n{db.MIGRATIONS[0]}\nPRAGMA user_version = 1;\nCOMMIT;")
    conn.execute(
        "INSERT INTO activities (source, activity_id, summary_json, first_seen_at) "
        "VALUES ('garmin', '1', '{}', '2026-01-01T00:00:00Z')"
    )
    conn.commit()

    assert db.migrate(conn) == db.SCHEMA_VERSION
    row = conn.execute("SELECT activity_id, origin FROM activities").fetchone()
    assert tuple(row) == ("1", None)
    assert conn.execute("SELECT COUNT(*) FROM activity_links").fetchone()[0] == 0
    conn.close()


def test_redacts_client_secret() -> None:
    assert "s3cr3t" not in redact('{"client_secret": "s3cr3t"}')
    assert "s3cr3t" not in redact("client_secret=s3cr3t&code=1")


def test_cli_never_accepts_secret_as_argument() -> None:
    parser = cli.build_parser()
    options = {s for a in parser._subparsers._group_actions[0].choices["auth"]._actions for s in a.option_strings}  # type: ignore[union-attr]
    assert "--client-id" in options
    assert not any("secret" in o or "token" in o.replace("tokens-dir", "") for o in options)


def test_cli_sync_without_auth_exits_3(data_dir: Path, isolated_home: Path) -> None:
    code = cli.main(["sync", "--data-dir", str(data_dir), "--tokens-dir", str(isolated_home / "none")])
    assert code == 3


def test_local_callback_server_receives_redirect() -> None:
    import threading
    import urllib.request

    from trail_harvest.collectors.strava.auth import wait_for_redirect

    def on_ready(redirect_uri: str) -> None:
        def hit() -> None:
            url = redirect_uri.replace("localhost", "127.0.0.1") + "?state=xyz&code=abc&scope=read"
            with urllib.request.urlopen(url, timeout=5) as resp:
                assert b"Autorizaci" in resp.read()

        threading.Thread(target=hit, daemon=True).start()

    url = wait_for_redirect(0, 10.0, on_ready)

    assert url.startswith("http://localhost:") and url.endswith("/callback?state=xyz&code=abc&scope=read")
    assert parse_redirect(url, "xyz") == ("abc", "read")
