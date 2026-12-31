"""``python -m trail_harvest s3`` (F-051): réplica en un bucket, con un almacén falso."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from trail_harvest import cli, s3
from trail_harvest.common import db
from trail_harvest.common.fsutil import RunLock
from trail_harvest.config import ConfigError, S3Config, parse_config

CONFIG = S3Config("cubo", "th")
FIT = "garmin/activities/2026/12/1/original.fit"


class FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []
        self.fail_on: dict[str, BaseException] = {}
        self.versioning: bool | None = True

    def list(self) -> dict[str, int]:
        return {k: len(v) for k, v in self.objects.items()}

    def get(self, key: str) -> bytes:
        return self.objects[key]

    def put(self, key: str, data: bytes, sha256: str) -> None:
        if key in self.fail_on:
            raise self.fail_on[key]
        assert hashlib.sha256(data).hexdigest() == sha256
        self.puts.append(key)
        self.objects[key] = data

    def versioned(self) -> bool | None:
        return self.versioning


@pytest.fixture
def data(data_dir: Path) -> Path:
    for rel, content in {
        FIT: b"fit",
        "chess/lichess/2026-12.pgn": b"pgn",
        "logs/all-2026-12-26.log": b"log",
        "consolidate/chess.pgn": b"todo",
        "trail-harvest.db.bak-x": b"no",
        "garmin/.x.tmp": b"no",
    }.items():
        path = data_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    conn = sqlite3.connect(db.db_path(data_dir))
    conn.execute("CREATE TABLE files (rel_path TEXT, sha256 TEXT, status TEXT)")
    conn.execute("INSERT INTO files VALUES (?, ?, 'done')", (FIT, hashlib.sha256(b"fit").hexdigest()))
    conn.commit()
    conn.close()
    return data_dir


def run(data: Path, store: FakeStore, **kw: Any) -> int:
    store.puts.clear()
    return s3.run_s3(data, CONFIG, consolidate_dir=data / "consolidate", store=store, **kw)


def test_first_run_uploads_everything(data: Path) -> None:
    store = FakeStore()
    assert run(data, store) == 0
    assert set(store.objects) == {
        f"files/{FIT}",
        "files/chess/lichess/2026-12.pgn",
        "files/logs/all-2026-12-26.log",
        "files/consolidate/chess.pgn",
        "trail-harvest.db",
        "index.json",
    }
    assert store.puts[-2:] == ["trail-harvest.db", "index.json"]
    assert store.objects["trail-harvest.db"].startswith(b"SQLite format 3")


def test_data_dir_is_only_read(data: Path) -> None:
    before = {p: p.stat().st_mtime_ns for p in [data, *data.rglob("*")]}
    assert run(data, FakeStore()) == 0
    assert before == {p: p.stat().st_mtime_ns for p in [data, *data.rglob("*")]}


def test_second_run_uploads_nothing(data: Path) -> None:
    store = FakeStore()
    run(data, store)
    assert run(data, store) == 0
    assert store.puts == []


def test_only_changes_and_never_deletes(data: Path) -> None:
    store = FakeStore()
    run(data, store)
    (data / "chess/lichess/2026-12.pgn").write_bytes(b"PGN")  # mismo tamaño
    (data / "consolidate/chess.pgn").unlink()
    assert run(data, store) == 0
    assert store.puts == ["files/chess/lichess/2026-12.pgn", "index.json"]
    assert store.objects["files/consolidate/chess.pgn"] == b"todo"


def test_missing_or_truncated_object_is_uploaded_again(data: Path) -> None:
    store = FakeStore()
    run(data, store)
    del store.objects[f"files/{FIT}"]
    store.objects["files/logs/all-2026-12-26.log"] = b""
    assert run(data, store) == 0
    assert set(store.puts) == {f"files/{FIT}", "files/logs/all-2026-12-26.log", "index.json"}


def test_corrupt_original_never_replaces_the_good_copy(data: Path) -> None:
    store = FakeStore()
    run(data, store)
    (data / FIT).write_bytes(b"xxx")
    assert run(data, store) == 1
    assert store.objects[f"files/{FIT}"] == b"fit"


@pytest.mark.parametrize(("error", "code"), [(s3.S3Error("caído"), 1), (KeyboardInterrupt(), 130)])
def test_cut_keeps_database_and_resumes(data: Path, error: BaseException, code: int) -> None:
    store = FakeStore()
    store.fail_on = {"trail-harvest.db": error}
    assert run(data, store) == code
    assert "trail-harvest.db" not in store.objects and "index.json" in store.objects
    store.fail_on = {}
    assert run(data, store) == 0
    assert store.puts == ["trail-harvest.db", "index.json"]


def test_failed_file_upload_leaves_database_untouched(data: Path) -> None:
    store = FakeStore()
    store.fail_on = {f"files/{FIT}": s3.S3Error("sin permiso")}
    assert run(data, store) == 1
    assert "trail-harvest.db" not in store.objects


def test_broken_database_uploads_nothing(data: Path) -> None:
    db.db_path(data).write_bytes(b"no es una BD" * 1000)
    store = FakeStore()
    assert run(data, store) == 1
    assert store.objects == {}


@pytest.mark.parametrize("index", [b"{", b"[]", b'{"files": {"x": 1}}'])
def test_unreadable_index_uploads_again(data: Path, index: bytes) -> None:
    store = FakeStore()
    run(data, store)
    store.objects["index.json"] = index
    store.objects["x"] = b"1"
    assert run(data, store) == 0
    assert len(store.puts) == 6


# ---- lo que cita la BD (B-015, B-016) ------------------------------------------- #


def test_missing_cited_file_is_reported(data: Path, caplog: pytest.LogCaptureFixture) -> None:
    store = FakeStore()
    assert run(data, store) == 0
    (data / FIT).unlink()
    assert run(data, store, dry_run=True) == 1
    assert run(data, store) == 1
    assert f"{FIT}: la BD lo da por guardado" in caplog.text and "recupéralo de ella" in caplog.text
    assert store.objects[f"files/{FIT}"] == b"fit"

    caplog.clear()
    empty = FakeStore()
    assert run(data, empty) == 1
    assert "tampoco está en la copia" in caplog.text
    assert "trail-harvest.db" in empty.objects  # lo demás se copia igual


def test_unreadable_file_does_not_stop_the_rest(data: Path, caplog: pytest.LogCaptureFixture) -> None:
    """B-019: la BD y lo demás se suben, y se dice si el bucket tiene el fichero."""
    store = FakeStore()
    (data / FIT).chmod(0)
    assert run(data, store, dry_run=True) == 1
    assert run(data, store) == 1
    assert f"{FIT}: no se puede leer" in caplog.text and "tampoco está en la copia" in caplog.text
    assert "la BD lo da por guardado" not in caplog.text  # no cuenta dos veces
    assert "trail-harvest.db" in store.objects and f"files/{FIT}" not in store.objects

    (data / FIT).chmod(0o600)
    assert run(data, store) == 0
    assert store.objects[f"files/{FIT}"] == b"fit"


def test_read_error_while_uploading_does_not_stop_the_rest(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = s3._upload

    def upload(store: s3.Store, item: s3.Item) -> tuple[int, str]:
        if item.key == f"files/{FIT}":
            raise OSError(5, "Input/output error")
        return real(store, item)

    monkeypatch.setattr(s3, "_upload", upload)
    store = FakeStore()
    assert run(data, store) == 1
    assert "trail-harvest.db" in store.objects and f"files/{FIT}" not in store.objects


def test_many_missing_files_are_summarised(caplog: pytest.LogCaptureFixture) -> None:
    s3.report_missing([f"garmin/{n}.fit" for n in range(10)], lambda rel: rel != "garmin/9.fit")
    assert len(caplog.records) == 4
    assert "Faltan 10 ficheros en total (1 tampoco" in caplog.text


def test_file_added_during_the_replica_is_not_cited(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = s3.snapshot_db

    def sync_writes(rel: str) -> None:
        (data / rel).write_bytes(b"gpx")
        conn = sqlite3.connect(db.db_path(data))
        with conn:
            conn.execute("INSERT INTO files VALUES (?, ?, 'done')", (rel, hashlib.sha256(b"gpx").hexdigest()))
        conn.close()

    def snapshot(source: Path, target: Path) -> None:
        sync_writes("garmin/antes.gpx")
        real(source, target)
        sync_writes("garmin/despues.gpx")

    monkeypatch.setattr(s3, "snapshot_db", snapshot)
    store = FakeStore()
    assert run(data, store) == 0
    conn = sqlite3.connect(":memory:")
    conn.deserialize(store.objects["trail-harvest.db"])
    cited = {r[0] for r in conn.execute("SELECT rel_path FROM files")}
    conn.close()
    assert cited == {FIT, "garmin/antes.gpx"}
    assert all(f"files/{rel}" in store.objects for rel in cited)


# ---- una BD con menos datos (B-013) --------------------------------------------- #


def fill(data: Path, **rows: int) -> None:
    """Deja en la BD ``rows`` partidas por fuente (y una fila de estado de sync)."""
    conn = sqlite3.connect(db.db_path(data))
    with conn:
        for table in ("chess_games", "sync_state"):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.execute(f"CREATE TABLE {table} (source TEXT)")
        for source, n in rows.items():
            conn.executemany("INSERT INTO chess_games VALUES (?)", [(source,)] * n)
    conn.close()


def forget_counts(store: FakeStore) -> None:
    """El índice, como lo dejaban las versiones anteriores a B-013."""
    index = json.loads(store.objects["index.json"])
    del index["db_counts"]
    store.objects["index.json"] = json.dumps(index).encode()


@pytest.mark.parametrize("old_index", [False, True])
def test_smaller_database_replaces_nothing(data: Path, caplog: pytest.LogCaptureFixture, old_index: bool) -> None:
    store = FakeStore()
    fill(data, lichess=5, fics=3)
    assert run(data, store) == 0
    if old_index:
        forget_counts(store)
    good = dict(store.objects)

    fill(data, lichess=9, fics=1)  # el total sube, pero una fuente baja
    (data / "chess/lichess/2026-12.pgn").write_bytes(b"corto")
    (data / "chess/lichess/2027-01.pgn").write_bytes(b"nuevo")
    assert run(data, store) == 1
    assert "chess_games (fics): 3 → 1" in caplog.text and "lichess)" not in caplog.text
    assert store.puts == ["files/chess/lichess/2027-01.pgn", "index.json"]
    assert all(store.objects[k] == v for k, v in good.items() if k != "index.json")

    assert run(data, store) == 1  # sigue protegida, no solo la primera vez
    assert store.puts == []

    fill(data, lichess=9, fics=3)  # la BD buena vuelve
    assert run(data, store) == 0
    assert store.puts[-2:] == ["trail-harvest.db", "index.json"]


def test_allow_shrink_accepts_the_new_counts(data: Path) -> None:
    store = FakeStore()
    fill(data, lichess=5)
    run(data, store)
    fill(data, lichess=2)
    assert run(data, store, allow_shrink=True) == 0
    assert "trail-harvest.db" in store.puts
    fill(data, lichess=3)
    assert run(data, store) == 0  # se compara con la última aceptada


def test_dry_run_detects_a_smaller_database(data: Path) -> None:
    store = FakeStore()
    fill(data, lichess=5)
    run(data, store)
    fill(data)
    before = dict(store.objects)
    assert run(data, store, dry_run=True) == 1
    assert run(data, store, dry_run=True, allow_shrink=True) == 0
    assert store.objects == before


def test_tables_that_may_shrink_do_not_block(data: Path) -> None:
    store = FakeStore()
    run(data, store)
    conn = sqlite3.connect(db.db_path(data))
    with conn:
        conn.execute("DELETE FROM files")
    conn.close()
    assert run(data, store) == 0
    assert "trail-harvest.db" in store.puts


def test_index_without_counts_gets_them_once(data: Path) -> None:
    store = FakeStore()
    fill(data, lichess=5)
    run(data, store)
    forget_counts(store)
    assert run(data, store) == 0
    assert store.puts == ["index.json"]
    assert json.loads(store.objects["index.json"])["db_counts"]["chess_games"] == {"lichess": 5}
    assert run(data, store) == 0
    assert store.puts == []


def test_unreadable_remote_database_is_replaced(data: Path, caplog: pytest.LogCaptureFixture) -> None:
    store = FakeStore()
    fill(data, lichess=5)
    run(data, store)
    forget_counts(store)
    store.objects["trail-harvest.db"] = b"no es una BD" * 1000
    assert run(data, store) == 0
    assert "no es legible" in caplog.text and "trail-harvest.db" in store.puts


def test_cut_before_the_database_keeps_the_old_counts(data: Path) -> None:
    store = FakeStore()
    fill(data, lichess=5)
    run(data, store)
    fill(data, lichess=8)
    (data / "chess/lichess/2027-01.pgn").write_bytes(b"nuevo")
    store.fail_on = {"trail-harvest.db": s3.S3Error("caído")}
    assert run(data, store) == 1
    assert json.loads(store.objects["index.json"])["db_counts"]["chess_games"] == {"lichess": 5}


def test_cli_smaller_database_is_notified(data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore()
    errors: list[str] = []
    monkeypatch.setattr(s3, "BotoStore", lambda config: store)
    monkeypatch.setattr(cli, "notify_s3", lambda config, code, messages: errors.extend(messages))
    config = tmp_path / "config.toml"
    config.write_text(f'data_dir = "{data}"\n[s3]\nbucket = "cubo"\n')
    fill(data, lichess=5)
    assert cli.main(["s3", "--config", str(config)]) == 0
    fill(data)
    assert cli.main(["s3", "--config", str(config)]) == 1
    assert errors[0] == "La BD tiene menos datos que la del bucket: chess_games (lichess): 5 → 0"
    assert cli.main(["s3", "--config", str(config), "--allow-shrink"]) == 0


def test_dry_run_writes_nothing(data: Path) -> None:
    store = FakeStore()
    assert run(data, store, dry_run=True) == 0
    assert store.objects == {}


def test_lock_and_missing_database(data: Path, tmp_path: Path) -> None:
    with RunLock(s3.LOCK_FILE.expanduser()):
        assert run(data, FakeStore()) == 4
    assert s3.run_s3(tmp_path / "nada", CONFIG, store=FakeStore()) == 2


@pytest.mark.parametrize(("versioning", "warns"), [(True, False), (None, False), (False, True)])
def test_versioning_warning(data: Path, caplog: pytest.LogCaptureFixture, versioning: bool | None, warns: bool) -> None:
    store = FakeStore()
    store.versioning = versioning
    run(data, store)
    assert ("versionado" in caplog.text) is warns


def test_cli_without_section(data: Path) -> None:
    assert cli.main(["s3", "--data-dir", str(data)]) == 2
    assert cli.main(["s3", "--if-configured", "--data-dir", str(data)]) == 0
    assert not list((data / "logs").glob("s3-*"))


def test_cli_with_section(data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore()
    monkeypatch.setattr(s3, "BotoStore", lambda config: store)
    config = tmp_path / "config.toml"
    config.write_text(f'data_dir = "{data}"\n[s3]\nbucket = "cubo"\nprefix = "/th/"\n')
    assert cli.main(["s3", "--config", str(config)]) == 0
    assert "files/consolidate/chess.pgn" in json.loads(store.objects["index.json"])["files"]


def test_config() -> None:
    assert parse_config({}).s3 is None
    c = parse_config({"s3": {"bucket": "b", "prefix": "/a/b/", "profile": "p", "region": "eu-west-1"}})
    assert c.s3 == S3Config("b", "a/b", "p", "eu-west-1") and c.options == {}


@pytest.mark.parametrize("section", ["x", {}, {"bucket": ""}, {"bucket": "s3://b"}, {"bucket": "b", "secret_key": "x"}])
def test_bad_config(section: Any) -> None:
    with pytest.raises(ConfigError, match="s3"):
        parse_config({"s3": section})


# ---- boto3 --------------------------------------------------------------------- #


def test_boto_store_requests_and_errors() -> None:
    boto3 = pytest.importorskip("boto3")
    from botocore.stub import Stubber

    client = boto3.client("s3", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="x")
    store = s3.BotoStore(CONFIG, client)
    with Stubber(client) as stub:
        stub.add_response("list_objects_v2", {"Contents": [{"Key": "th/a/b", "Size": 3}]}, {"Bucket": "cubo", "Prefix": "th/"})
        assert store.list() == {"a/b": 3}
        stub.add_response(
            "put_object",
            {},
            {"Bucket": "cubo", "Key": "th/a", "Body": b"", "ChecksumSHA256": "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="},
        )
        store.put("a", b"", hashlib.sha256(b"").hexdigest())
        stub.add_client_error("put_object", "AccessDenied")
        with pytest.raises(s3.S3Error, match="AccessDenied"):
            store.put("a", b"", hashlib.sha256(b"").hexdigest())
        stub.add_client_error("get_bucket_versioning", "AccessDenied")
        assert store.versioned() is None


def test_boto_store_unknown_profile() -> None:
    pytest.importorskip("boto3")
    with pytest.raises(s3.S3Error, match="no-existe"):
        s3.BotoStore(S3Config("b", profile="no-existe"))
