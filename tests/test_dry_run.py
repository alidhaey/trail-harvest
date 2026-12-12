"""--dry-run no escribe nada y solo hace llamadas de listado."""

from __future__ import annotations

import hashlib
from pathlib import Path

from trail_harvest.common import db

from .conftest import FakeSource, ten_activities


def _tree(path: Path) -> dict[str, str]:
    """Contenido (hash) de todos los ficheros bajo ``path``."""
    if not path.exists():
        return {}
    return {
        str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(path.rglob("*"))
        if p.is_file()
    }


def test_dry_run_on_empty_data_dir_creates_nothing(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities())

    result = sync(source, dry_run=True)

    assert not data_dir.exists()
    assert result.mode == "dry-run"
    assert result.found == 10
    assert [a.activity_id for a in result.would_sync][:2] == ["110", "109"]
    assert source.download_calls() == []
    # 10 actividades en páginas de 3: 4 páginas (la última incompleta)
    assert len(source.list_calls()) == 4


def test_dry_run_with_existing_db_does_not_modify_anything(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[5:])  # 105..101
    sync(source, limit=2)  # deja 2 descargadas y 3 pendientes
    before = _tree(data_dir)

    source.activities = ten_activities()  # ahora hay 5 nuevas (110..106)
    source.calls.clear()
    result = sync(source, dry_run=True, limit=4)

    assert _tree(data_dir) == before
    assert source.download_calls() == []
    # Incremental: para en la primera conocida (105), en la 2.ª página
    assert len(source.list_calls()) == 2
    assert result.found == 5
    assert result.pending == 5 + 3  # nuevas + cola de ejecuciones anteriores

    conn = db.connect(db.db_path(data_dir), readonly=True)
    runs = conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0]
    assert runs == 1  # el dry-run no registra ejecución
    conn.close()


def test_dry_run_reports_activities(sync, caplog) -> None:  # type: ignore[no-untyped-def]
    caplog.set_level("INFO")
    sync(FakeSource(ten_activities()[:2]), dry_run=True)

    text = caplog.text
    assert "110  2026-05-10 08:00  running" in text
    assert "Actividad 109" in text
    assert "Se sincronizarían 2 actividades" in text
