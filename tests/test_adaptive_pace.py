"""Ritmo adaptativo: rápido por defecto, frena ante bloqueos y lo recuerda."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from trail_harvest.collectors.garmin.client import RateLimitedError
from trail_harvest.collectors.garmin.models import Format
from trail_harvest.collectors.garmin.sync import (
    EXIT_OK,
    EXIT_TEMPFAIL,
    STATE_PACE_FACTOR,
    STATE_PACE_STREAK,
)
from trail_harvest.common import db
from trail_harvest.common.pacing import Pacer, RetriesExhaustedError, RetryingCaller

from .conftest import FakeSleep, FakeSource, ten_activities


def _state(data_dir: Path, key: str) -> str | None:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    value = db.get_state(conn, "garmin", key)
    conn.close()
    return value


def _preset_factor(data_dir: Path, factor: float, streak: int = 0) -> None:
    conn = db.connect(db.db_path(data_dir))
    db.migrate(conn)
    with conn:
        db.set_state(conn, "garmin", STATE_PACE_FACTOR, str(factor))
        db.set_state(conn, "garmin", STATE_PACE_STREAK, str(streak))
    conn.close()


def _cooldowns(sleep: FakeSleep) -> list[float]:
    return [s for s in sleep.calls if s >= 1800]


def test_429_slows_down_the_rest_of_the_run(sync, data_dir: Path, fake_sleep: FakeSleep) -> None:
    source = FakeSource(ten_activities()[:3])
    source.download_errors[("110", Format.ORIGINAL)].append(RateLimitedError("429"))

    result = sync(source, min_delay=2, max_delay=6)

    assert result.exit_code == EXIT_OK and result.downloaded == 3
    assert result.rate_limits == 1
    assert result.pace_factor == 2
    # Las pausas entre actividades posteriores van al doble: 4-12 s
    between = [s for s in fake_sleep.calls if 4 <= s <= 12]
    assert len(between) >= 2
    assert _state(data_dir, STATE_PACE_FACTOR) == "2"


def test_retries_of_the_same_block_slow_down_only_once(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[:1])
    source.download_errors[("110", Format.ORIGINAL)].extend(RateLimitedError("429") for _ in range(3))

    result = sync(source)

    assert result.downloaded == 1
    assert result.pace_factor == 2  # 3 reintentos de una misma llamada = un bloqueo


def test_next_run_starts_at_the_remembered_pace(sync, data_dir: Path, fake_sleep: FakeSleep) -> None:
    _preset_factor(data_dir, 4)

    result = sync(FakeSource(ten_activities()[:2]), min_delay=2, max_delay=6)

    assert result.pace_factor == 4
    assert [s for s in fake_sleep.calls if 8 <= s <= 24]  # entre actividades ×4
    assert not [s for s in fake_sleep.calls if 2 <= s < 4]  # nada al ritmo base


def test_pace_recovers_after_a_streak_without_blocks(sync, data_dir: Path) -> None:
    _preset_factor(data_dir, 4, streak=1)

    result = sync(FakeSource(ten_activities()[:5]), speedup_after=3)

    # racha previa 1 + 2 descargas = 3 → ×2; 3 descargas más (solo quedan 3) → ×1
    assert result.pace_factor == 1
    assert _state(data_dir, STATE_PACE_FACTOR) == "1"


def test_streak_is_carried_over_between_runs(sync, data_dir: Path) -> None:
    _preset_factor(data_dir, 2)
    source = FakeSource(ten_activities())

    sync(source, limit=2, speedup_after=3)
    assert _state(data_dir, STATE_PACE_STREAK) == "2"
    assert _state(data_dir, STATE_PACE_FACTOR) == "2"

    result = sync(source, limit=2, speedup_after=3)
    assert result.pace_factor == 1  # la 3.ª descarga, en otra ejecución, completa la racha


def test_cooldown_then_continues_slower(sync, data_dir: Path, fake_sleep: FakeSleep) -> None:
    source = FakeSource(ten_activities()[:3])
    # 5 intentos fallidos (1 + 4 reintentos) agotan el backoff → enfriamiento
    source.download_errors[("109", Format.ORIGINAL)].extend(RateLimitedError("429") for _ in range(5))

    result = sync(source, max_cooldowns=1)

    assert result.exit_code == EXIT_OK
    assert result.downloaded == 3
    assert result.cooldowns == 1
    assert result.rate_limits == 1  # el enfriamiento no cuenta como bloqueo nuevo
    assert len(_cooldowns(fake_sleep)) == 1
    assert 1800 <= _cooldowns(fake_sleep)[0] <= 3600
    assert result.pace_factor == 4  # ×2 al primer 429 y ×2 en el enfriamiento


def test_persistent_block_stops_after_max_cooldowns(sync, data_dir: Path, fake_sleep: FakeSleep) -> None:
    source = FakeSource(ten_activities()[:3])
    source.download_errors[("109", Format.ORIGINAL)].extend(RateLimitedError("429") for _ in range(100))

    result = sync(source, max_cooldowns=2)

    assert result.exit_code == EXIT_TEMPFAIL
    assert result.stopped_reason == "rate_limited"
    assert result.downloaded == 1
    assert len(_cooldowns(fake_sleep)) == 2
    assert _state(data_dir, STATE_PACE_FACTOR) == "8"  # se recuerda para la próxima


def test_pace_factor_is_capped(sync, data_dir: Path) -> None:
    _preset_factor(data_dir, 16)
    source = FakeSource(ten_activities()[:1])
    source.download_errors[("110", Format.ORIGINAL)].append(RateLimitedError("429"))

    result = sync(source, max_pace_factor=16)

    assert result.pace_factor == 16


def test_dry_run_uses_remembered_pace_but_writes_nothing(sync, data_dir: Path) -> None:
    _preset_factor(data_dir, 4)
    before = (data_dir / "trail-harvest.db").read_bytes()

    result = sync(FakeSource(ten_activities()[:2]), dry_run=True)

    assert result.pace_factor == 4
    assert (data_dir / "trail-harvest.db").read_bytes() == before


# --------------------------------------------------------------------------- #
# Unidades
# --------------------------------------------------------------------------- #


def test_cooldown_counter_resets_after_progress() -> None:
    sleep = FakeSleep()
    caller = RetryingCaller(Pacer(sleep=sleep, rng=random.Random(0)), max_cooldowns=1)

    def blocked_then_ok(failures: int):  # type: ignore[no-untyped-def]
        left = {"n": failures}

        def fn() -> str:
            if left["n"]:
                left["n"] -= 1
                raise RateLimitedError("429")
            return "ok"

        return fn

    # Dos bloqueos largos separados por progreso: cada uno tiene su enfriamiento.
    assert caller(blocked_then_ok(5)) == "ok"
    assert caller(blocked_then_ok(5)) == "ok"
    assert caller.cooldowns_total == 2

    # Pero dos enfriamientos seguidos sin avanzar superan max_cooldowns=1.
    with pytest.raises(RetriesExhaustedError):
        caller(blocked_then_ok(100))


def test_long_retry_after_becomes_a_cooldown() -> None:
    sleep = FakeSleep()
    caller = RetryingCaller(Pacer(sleep=sleep, rng=random.Random(0)), max_cooldowns=1)
    errors = [RateLimitedError("429", retry_after=2400.0)]

    def fn() -> str:
        if errors:
            raise errors.pop()
        return "ok"

    assert caller(fn) == "ok"
    assert max(sleep.calls) >= 2400.0
    assert caller.cooldowns_total == 1


def test_default_caller_has_no_cooldowns() -> None:
    caller = RetryingCaller(Pacer(sleep=FakeSleep(), rng=random.Random(0)))

    def fn() -> str:
        raise RateLimitedError("429", retry_after=2400.0)

    with pytest.raises(RetriesExhaustedError):
        caller(fn)
