"""Ventana de solape del listado incremental (B-014)."""

from __future__ import annotations

from trail_harvest.common.overlap import OverlapWindow


def test_no_limit_until_a_known_activity() -> None:
    window = OverlapWindow()
    assert not window.passed("2026-05-01T08:00:00Z", False)
    assert not window.passed("2010-05-01T08:00:00Z", False)


def test_counts_from_the_first_known_activity() -> None:
    window = OverlapWindow()
    assert not window.passed("2026-05-31T08:00:00Z", True)
    assert not window.passed("2026-05-20T08:00:00Z", True)  # no mueve el límite
    assert not window.passed("2026-05-01T08:00:00Z", False)
    assert window.passed("2026-05-01T07:59:59Z", False)
    assert window.passed("2026-05-01T07:59:59Z", True)


def test_activity_without_date_does_not_stop() -> None:
    window = OverlapWindow()
    assert not window.passed(None, True)
    assert not window.passed("2026-05-31T08:00:00Z", True)
    assert not window.passed(None, False)


def test_future_date_does_not_bring_the_window_forward() -> None:
    window = OverlapWindow()
    assert not window.passed("2999-01-01T08:00:00Z", True)
    assert not window.passed("2999-01-01T07:00:00Z", True)
    assert window.passed("2020-01-01T08:00:00Z", True)
