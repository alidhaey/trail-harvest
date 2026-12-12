"""Backoff ante 429/5xx y parada limpia si persiste."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from trail_harvest.collectors.garmin.client import RateLimitedError, ServerError
from trail_harvest.collectors.garmin.models import Format
from trail_harvest.collectors.garmin.sync import EXIT_OK, EXIT_TEMPFAIL
from trail_harvest.common import db
from trail_harvest.common.pacing import (
    DEFAULT_RATE_LIMIT_POLICY,
    Pacer,
    RetriesExhaustedError,
    RetryingCaller,
    RetryPolicy,
)

from .conftest import FakeSleep, FakeSource, ten_activities


def test_429_is_retried_with_exponential_backoff(sync, data_dir: Path, fake_sleep: FakeSleep) -> None:
    source = FakeSource(ten_activities()[:1])
    source.download_errors[("110", Format.ORIGINAL)].extend(
        [RateLimitedError("429"), RateLimitedError("429")]
    )

    result = sync(source)

    assert result.exit_code == EXIT_OK
    assert result.downloaded == 1
    backoffs = [s for s in fake_sleep.calls if s >= 30]
    assert len(backoffs) == 2
    # base 60 s con jitter 50-100 %: 1.º en [30, 60], 2.º en [60, 120]
    assert 30 <= backoffs[0] <= 60
    assert 60 <= backoffs[1] <= 120


def test_persistent_429_saves_progress_and_stops_cleanly(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[:3])
    source.download_errors[("109", Format.ORIGINAL)].extend(RateLimitedError("429") for _ in range(20))

    result = sync(source, max_cooldowns=0)  # sin enfriamientos: parar enseguida

    assert result.exit_code == EXIT_TEMPFAIL
    assert result.stopped_reason == "rate_limited"
    assert result.downloaded == 1
    # 1 intento + 4 reintentos y ninguna petición más después
    attempts = [c for c in source.calls if c == ("download", "109", Format.ORIGINAL)]
    assert len(attempts) == 1 + DEFAULT_RATE_LIMIT_POLICY.max_retries
    assert ("download", "108", Format.ORIGINAL) not in source.calls

    conn = db.connect(db.db_path(data_dir), readonly=True)
    status = dict(conn.execute("SELECT activity_id, status FROM activities").fetchall())
    run = conn.execute("SELECT * FROM sync_runs").fetchone()
    conn.close()
    assert status == {"110": "done", "109": "pending", "108": "pending"}
    assert run["stopped_reason"] == "rate_limited"
    assert run["exit_code"] == EXIT_TEMPFAIL
    assert run["pending_remaining"] == 2


def test_429_during_listing_stops_without_inserting(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities())
    source.list_errors.extend(RateLimitedError("429") for _ in range(20))

    result = sync(source, max_cooldowns=0)

    assert result.exit_code == EXIT_TEMPFAIL
    assert result.found == 0
    conn = db.connect(db.db_path(data_dir), readonly=True)
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 0
    conn.close()


def test_retry_after_header_is_honoured() -> None:
    sleep = FakeSleep()
    caller = RetryingCaller(Pacer(sleep=sleep, rng=random.Random(0)))
    errors = [RateLimitedError("429", retry_after=200.0)]

    def fn() -> str:
        if errors:
            raise errors.pop()
        return "ok"

    assert caller(fn) == "ok"
    assert sleep.calls == [200.0] or max(sleep.calls) == 200.0


def test_huge_retry_after_stops_immediately() -> None:
    sleep = FakeSleep()
    caller = RetryingCaller(Pacer(sleep=sleep, rng=random.Random(0)))

    def fn() -> str:
        raise RateLimitedError("429", retry_after=86400.0)

    with pytest.raises(RetriesExhaustedError) as exc:
        caller(fn)
    assert exc.value.category == "rate_limited"
    assert sleep.calls == []


def test_server_errors_use_their_own_policy() -> None:
    sleep = FakeSleep()
    policy = RetryPolicy(max_retries=2, base_delay=10, max_delay=300)
    caller = RetryingCaller(
        Pacer(sleep=sleep, rng=random.Random(0)),
        policies={"server_error": policy, "rate_limited": DEFAULT_RATE_LIMIT_POLICY},
    )
    count = {"n": 0}

    def fn() -> None:
        count["n"] += 1
        raise ServerError("503")

    with pytest.raises(RetriesExhaustedError) as exc:
        caller(fn)
    assert exc.value.category == "server_error"
    assert count["n"] == 3
    assert len(sleep.calls) == 2 + 2  # 2 backoffs + 2 pausas previas a petición


def test_every_request_is_preceded_by_jitter(sync, fake_sleep: FakeSleep) -> None:
    source = FakeSource(ten_activities()[:2])
    sync(source, formats=(Format.ORIGINAL, Format.GPX), min_delay=8, max_delay=25)

    # 1 listado + 2x2 descargas = 5 peticiones → 4 pausas cortas (1-3 s)
    short = [s for s in fake_sleep.calls if 1 <= s <= 3]
    between = [s for s in fake_sleep.calls if 8 <= s <= 25]
    assert len(short) == 4
    assert len(between) == 1


def test_batch_pause_after_each_batch(sync, fake_sleep: FakeSleep) -> None:
    source = FakeSource(ten_activities()[:5])
    sync(source, batch_size=2, batch_pause_min=300, batch_pause_max=900)

    long_pauses = [s for s in fake_sleep.calls if s >= 300]
    assert len(long_pauses) == 2  # tras la 2.ª y la 4.ª
