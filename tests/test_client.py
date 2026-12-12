"""Traducción de excepciones de garminconnect y adaptador (sin red)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import garminconnect as gc
import requests

from trail_harvest.collectors.garmin.client import (
    AuthRequiredError,
    GarminConnectSource,
    NotAvailableError,
    RateLimitedError,
    ServerError,
    SourceError,
    translate_exception,
)
from trail_harvest.collectors.garmin.models import Format


def _with_response(exc: Exception, status: int, headers: dict[str, str] | None = None) -> Exception:
    exc.response = SimpleNamespace(status_code=status, headers=headers or {})  # type: ignore[attr-defined]
    return exc


def test_429_from_library_keeps_retry_after() -> None:
    inner = _with_response(gc.GarminConnectConnectionError("API Error 429"), 429, {"Retry-After": "120"})
    try:
        raise gc.GarminConnectTooManyRequestsError("Rate limit exceeded") from inner
    except gc.GarminConnectTooManyRequestsError as e:
        out = translate_exception(e)
    assert isinstance(out, RateLimitedError)
    assert out.retry_after == 120.0


def test_status_mapping() -> None:
    assert isinstance(translate_exception(gc.GarminConnectAuthenticationError("x")), AuthRequiredError)
    assert isinstance(translate_exception(gc.GarminConnectNotFoundError("API Error 404")), NotAvailableError)
    assert isinstance(
        translate_exception(_with_response(gc.GarminConnectConnectionError("x"), 503)), ServerError
    )
    assert isinstance(translate_exception(gc.GarminConnectConnectionError("API Error 502")), ServerError)
    assert isinstance(translate_exception(gc.GarminConnectConnectionError("API Error 400")), SourceError)
    # 427: código no estándar con el que el SSO de Garmin bloquea
    assert isinstance(translate_exception(gc.GarminConnectConnectionError("API Error 427")), RateLimitedError)


def test_network_errors_are_transient() -> None:
    try:
        raise gc.GarminConnectConnectionError("Connection error") from requests.ConnectionError("reset")
    except gc.GarminConnectConnectionError as e:
        assert isinstance(translate_exception(e), ServerError)


class _FakeGarmin:
    garmin_connect_activities = "/activitylist-service/activities/search/activities"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def connectapi(self, path: str, **kwargs: Any) -> Any:
        self.calls.append((path, kwargs))
        return [{"activityId": 1}]

    def download_activity(self, activity_id: str, dl_fmt: Any) -> bytes:
        self.calls.append(("download", (activity_id, dl_fmt)))
        return b"data"

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        raise gc.GarminConnectTooManyRequestsError("Rate limit exceeded")


def test_adapter_list_uses_server_side_date_filter() -> None:
    api = _FakeGarmin()
    src = GarminConnectSource(api)  # type: ignore[arg-type]
    assert src.list_activities(50, 25, date(2026, 1, 1), date(2026, 2, 1)) == [{"activityId": 1}]
    path, kwargs = api.calls[0]
    assert path == api.garmin_connect_activities
    assert kwargs["params"] == {
        "start": "50",
        "limit": "25",
        "startDate": "2026-01-01",
        "endDate": "2026-02-01",
    }


def test_adapter_download_maps_formats_and_translates_errors() -> None:
    api = _FakeGarmin()
    src = GarminConnectSource(api)  # type: ignore[arg-type]
    assert src.download("7", Format.ORIGINAL) == b"data"
    assert api.calls[-1][1] == ("7", gc.Garmin.ActivityDownloadFormat.ORIGINAL)
    try:
        src.get_activity("7")
    except RateLimitedError:
        pass
    else:  # pragma: no cover
        raise AssertionError("se esperaba RateLimitedError")
