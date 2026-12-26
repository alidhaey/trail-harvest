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
