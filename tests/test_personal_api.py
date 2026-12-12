"""Garmin Connect Personal API: clave, token y fuente (con HTTP falso)."""

from __future__ import annotations

import base64
import json
import random
import stat
from pathlib import Path
from typing import Any

import pytest
import requests

from trail_harvest.collectors.garmin import cli
from trail_harvest.collectors.garmin.client import (
    AuthRequiredError,
    NotAvailableError,
    RateLimitedError,
    ServerError,
)
from trail_harvest.collectors.garmin.models import AuthMode, Format, SyncOptions
from trail_harvest.collectors.garmin.personal_api import (
    DEFAULT_API_KEY_FILE,
    LIST_PATH,
    TOKEN_PATH,
    PersonalApiSource,
    PersonalTokenProvider,
    find_api_key,
    save_api_key,
)
from trail_harvest.collectors.garmin.sync import EXIT_AUTH, EXIT_OK, run_sync
from trail_harvest.common.logging_setup import redact

from .conftest import FakeSleep, make_activity, zip_with_fit

NOW = 1_800_000_000.0


def jwt(exp: float, n: int = 0) -> str:
    def b64(obj: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'RS256'})}.{b64({'exp': exp, 'n': n})}.firma"


class Resp:
    def __init__(self, status: int = 200, body: bytes | str = b"", headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self.content = body.encode() if isinstance(body, str) else body
        self.headers = headers or {}

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    @property
    def text(self) -> str:
        return self.content.decode()

    def json(self) -> Any:
        return json.loads(self.content)


class FakeHTTP:
    """Sesión ``requests`` falsa. ``routes[path]`` = lista de respuestas (la última se repite)."""

    def __init__(self) -> None:
        self.routes: dict[str, list[Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.tokens_issued = 0
        self.token_status = 200

    def post(self, url: str, headers: dict[str, str], timeout: float) -> Resp:
        self.requests.append({"method": "POST", "url": url, "headers": headers})
        if self.token_status != 200:
            return Resp(self.token_status)
        self.tokens_issued += 1
        return Resp(200, jwt(NOW + 86400, self.tokens_issued))

    def get(self, url: str, headers: dict[str, str], params: Any, timeout: float) -> Resp:
        path = url.removeprefix("https://personal.connectapi.garmin.com")
        self.requests.append({"method": "GET", "path": path, "headers": headers, "params": params})
        queue = self.routes.get(path)
        if not queue:
            return Resp(404)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, BaseException):
            raise item
        return item

    def gets(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["method"] == "GET"]

    def posts(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["method"] == "POST"]


@pytest.fixture
def http() -> FakeHTTP:
    return FakeHTTP()


@pytest.fixture
def cache_file(tmp_path: Path) -> Path:
    return tmp_path / "tokens" / "personal_api_token.json"


def provider(http: FakeHTTP, cache_file: Path, key: str = "clave-secreta", now: float = NOW) -> PersonalTokenProvider:
    return PersonalTokenProvider(key, cache_file, session=http, clock=lambda: now)  # type: ignore[arg-type]


def source(http: FakeHTTP, cache_file: Path) -> PersonalApiSource:
    return PersonalApiSource(provider(http, cache_file), session=http)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Clave
# --------------------------------------------------------------------------- #


def test_find_api_key_sources(isolated_home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert find_api_key() is None
    path = save_api_key("  desde-fichero \n")
    assert path == DEFAULT_API_KEY_FILE.expanduser()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert find_api_key() == "desde-fichero"

    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "desde-entorno")
    assert find_api_key() == "desde-entorno"  # el entorno gana al fichero por defecto

    other = tmp_path / "otra"
    other.write_text("explicita")
    assert find_api_key(other) == "explicita"  # un fichero explícito gana a todo
    with pytest.raises(AuthRequiredError):
        find_api_key(tmp_path / "no-existe")


# --------------------------------------------------------------------------- #
# Token
# --------------------------------------------------------------------------- #


def test_token_exchange_and_cache(http: FakeHTTP, cache_file: Path) -> None:
    token = provider(http, cache_file).token()

    post = http.posts()[0]
    assert post["url"].endswith(TOKEN_PATH)
    assert post["headers"]["Authorization"] == "ApiKey clave-secreta"
    assert stat.S_IMODE(cache_file.stat().st_mode) == 0o600
    assert "clave-secreta" not in cache_file.read_text()  # solo se guarda un hash

    # Otra ejecución (otro proveedor) reutiliza el token de la caché.
    assert provider(http, cache_file).token() == token
    assert http.tokens_issued == 1


def test_token_renewed_when_close_to_expiry_or_key_changes(http: FakeHTTP, cache_file: Path) -> None:
    provider(http, cache_file).token()
    provider(http, cache_file, now=NOW + 86400 - 1800).token()  # le queda 30 min
    assert http.tokens_issued == 2
    provider(http, cache_file, key="otra-clave", now=NOW).token()
    assert http.tokens_issued == 3


def test_rejected_key_gives_clear_error(http: FakeHTTP, cache_file: Path) -> None:
    http.token_status = 401
    with pytest.raises(AuthRequiredError, match="api-key"):
        provider(http, cache_file).token()
    assert not cache_file.exists()


# --------------------------------------------------------------------------- #
# Fuente
# --------------------------------------------------------------------------- #


def test_list_uses_bearer_and_same_params(http: FakeHTTP, cache_file: Path) -> None:
    http.routes[LIST_PATH] = [Resp(200, json.dumps([{"activityId": 1}]))]
    from datetime import date

    assert source(http, cache_file).list_activities(0, 50, date(2026, 1, 1), None) == [{"activityId": 1}]
    get = http.gets()[0]
    assert get["headers"]["Authorization"].startswith("Bearer eyJ")
    assert get["params"] == {"start": "0", "limit": "50", "startDate": "2026-01-01"}


def test_401_renews_token_once(http: FakeHTTP, cache_file: Path) -> None:
    http.routes[LIST_PATH] = [Resp(401), Resp(200, "[]")]
    assert source(http, cache_file).list_activities(0, 50, None, None) == []
    assert http.tokens_issued == 2
    tokens_used = [g["headers"]["Authorization"] for g in http.gets()]
    assert tokens_used[0] != tokens_used[1]


def test_401_twice_is_auth_required(http: FakeHTTP, cache_file: Path) -> None:
    http.routes[LIST_PATH] = [Resp(401)]
    with pytest.raises(AuthRequiredError):
        source(http, cache_file).list_activities(0, 50, None, None)


def test_error_mapping(http: FakeHTTP, cache_file: Path) -> None:
    src = source(http, cache_file)
    http.routes[LIST_PATH] = [Resp(429, headers={"Retry-After": "90"})]
    with pytest.raises(RateLimitedError) as exc:
        src.list_activities(0, 50, None, None)
    assert exc.value.retry_after == 90.0

    http.routes[LIST_PATH] = [Resp(503)]
    with pytest.raises(ServerError):
        src.list_activities(0, 50, None, None)

    http.routes[LIST_PATH] = [requests.ConnectionError("reset")]
    with pytest.raises(ServerError):
        src.list_activities(0, 50, None, None)

    with pytest.raises(NotAvailableError):  # ruta sin respuesta → 404
        src.download("5", Format.ORIGINAL)


def test_gpx_forbidden_is_unavailable_and_not_retried(http: FakeHTTP, cache_file: Path) -> None:
    http.routes["/download-service/export/gpx/activity/5"] = [Resp(403)]
    src = source(http, cache_file)
    with pytest.raises(NotAvailableError):
        src.download("5", Format.GPX)
    with pytest.raises(NotAvailableError):
        src.download("6", Format.GPX)
    assert len([g for g in http.gets() if "gpx" in g["path"]]) == 1


def test_full_sync_with_personal_api(http: FakeHTTP, cache_file: Path, tmp_path: Path) -> None:
    acts = [make_activity(2, "2026-06-02"), make_activity(1, "2026-06-01")]
    http.routes[LIST_PATH] = [Resp(200, json.dumps(acts))]
    for a in (1, 2):
        http.routes[f"/download-service/files/activity/{a}"] = [Resp(200, zip_with_fit(str(a)))]
    http.routes["/download-service/export/gpx/activity/2"] = [Resp(403)]

    options = SyncOptions(
        data_dir=tmp_path / "data", formats=(Format.ORIGINAL, Format.GPX), auth=AuthMode.API_KEY
    )
    result = run_sync(options, lambda: source(http, cache_file), sleep=FakeSleep(), rng=random.Random(0))

    assert result.exit_code == EXIT_OK
    assert result.downloaded == 2 and result.failed == 0
    assert (tmp_path / "data/garmin/activities/2026/06/2/original.fit").exists()
    assert http.tokens_issued == 1


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def test_auto_auth_prefers_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli.resolve_auth(AuthMode.AUTO, None) is AuthMode.LOGIN
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "k")
    assert cli.resolve_auth(AuthMode.AUTO, None) is AuthMode.API_KEY
    assert cli.resolve_auth(AuthMode.LOGIN, None) is AuthMode.LOGIN


def test_sync_with_api_key_mode_and_no_key_exits_3(tmp_path: Path) -> None:
    code = cli.main(["sync", "--data-dir", str(tmp_path / "d"), "--auth", "api-key", "--dry-run"])
    assert code == EXIT_AUTH


def test_api_key_command_validates_before_saving(
    http: FakeHTTP, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import io

    monkeypatch.setattr(cli, "new_session", lambda: http)
    key_file = tmp_path / "k"
    tokens = ["--tokens-dir", str(tmp_path / "t"), "--api-key-file", str(key_file)]

    http.token_status = 401
    monkeypatch.setattr("sys.stdin", io.StringIO("mala\n"))
    assert cli.main(["api-key", *tokens]) == EXIT_AUTH
    assert not key_file.exists()

    http.token_status = 200
    monkeypatch.setattr("sys.stdin", io.StringIO("buena\n"))
    assert cli.main(["api-key", *tokens]) == EXIT_OK
    assert key_file.read_text() == "buena\n"
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_api_key_never_in_logs() -> None:
    assert "s3cr3t" not in redact("Authorization: ApiKey s3cr3t")
    assert "s3cr3t" not in redact("headers={'Authorization': 'ApiKey s3cr3t'}")
    assert "s3cr3t" not in redact("api_key=s3cr3t")
