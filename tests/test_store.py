import re
import sqlite3
from pathlib import Path

import pytest

from expandra.store import db
from expandra.store.db import (
    SCHEMA_VERSION,
    SchemaVersionError,
    _schema_sql,
    _statements,
    connect,
    db_path,
)
from expandra.store.settings import DEFAULTS, get_setting, set_setting

ROOT = Path(__file__).resolve().parents[1]

TABLES = {
    "tech", "tech_alias", "item", "document", "metric_snapshot", "item_version",
    "sync_run", "source_state", "alert", "profile", "summary", "settings",
}  # fmt: skip


def test_new_db_gets_schema_and_pragmas(tmp_path):
    conn = connect()
    try:
        names = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert TABLES <= names
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.row_factory is sqlite3.Row
    finally:
        conn.close()
    assert db_path() == tmp_path / "expandra.db"


def test_reopen_existing_db(tmp_path):
    connect().close()
    conn = connect(tmp_path / "expandra.db")
    conn.close()


def test_creates_missing_folder(tmp_path):
    conn = connect(tmp_path / "a" / "b" / "x.db")
    conn.close()
    assert (tmp_path / "a" / "b" / "x.db").exists()


def test_wrong_version_raises(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 7")
    raw.close()
    with pytest.raises(SchemaVersionError):
        connect(path)


def test_unversioned_db_with_tables_raises(tmp_path):
    path = tmp_path / "foreign.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE something (x)")
    raw.close()
    with pytest.raises(SchemaVersionError):
        connect(path)


def test_foreign_keys_enforced():
    conn = connect()
    try:
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute(
                "INSERT INTO item (tech_id, source, external_id, url, title, first_seen, last_seen)"
                " VALUES (999, 'github', 'a/b', 'https://github.com/a/b', 'b', 't', 't')"
            )
    finally:
        conn.close()


def test_settings_defaults_and_roundtrip():
    conn = connect()
    try:
        for key, value in DEFAULTS.items():
            assert get_setting(conn, key) == value
        assert get_setting(conn, "unknown.key") == ""
        assert set_setting(conn, "interval.default", "120") is True
        assert set_setting(conn, "interval.default", "30") is True
        assert get_setting(conn, "interval.default") == "30"
    finally:
        conn.close()


def test_set_setting_inside_caller_transaction_follows_caller():
    conn = connect()
    try:
        conn.execute("INSERT INTO settings (key, value) VALUES ('lang', 'en')")
        assert conn.in_transaction
        assert set_setting(conn, "interval.default", "30") is True
        assert conn.in_transaction  # 커밋은 부르는 쪽이 한다
        conn.rollback()
        assert get_setting(conn, "lang") == "ko"
        assert get_setting(conn, "interval.default") == ""

        conn.execute("INSERT INTO settings (key, value) VALUES ('lang', 'en')")
        set_setting(conn, "interval.default", "30")
        conn.commit()
        assert get_setting(conn, "lang") == "en"
        assert get_setting(conn, "interval.default") == "30"
    finally:
        conn.close()


def test_set_setting_unknown_key_is_not_stored(caplog):
    # PR #2 리뷰 4번(§4.3, §5.1): 목록에 없는 키는 경고만 남기고 저장하지 않는다.
    conn = connect()
    try:
        with caplog.at_level("WARNING"):
            assert set_setting(conn, "github.token", "x") is False
        assert caplog.records
        count = conn.execute(
            "SELECT count(*) FROM settings WHERE key = 'github.token'"
        ).fetchone()[0]
        assert count == 0
        assert not conn.in_transaction
    finally:
        conn.close()


def test_set_setting_rolls_back_with_caller_begin():
    # 여러 값을 함께 저장하는 쪽(init)은 BEGIN으로 먼저 열면 설정도 함께 되돌릴 수 있다.
    conn = connect()
    try:
        conn.execute("BEGIN")
        set_setting(conn, "lang", "en")
        set_setting(conn, "interval.default", "30")
        conn.rollback()
        assert get_setting(conn, "lang") == "ko"
        assert get_setting(conn, "interval.default") == ""
    finally:
        conn.close()


@pytest.mark.parametrize("begin", [False, True])
def test_set_setting_write_failure_returns_false(caplog, begin):
    conn = connect()
    try:
        conn.execute("PRAGMA query_only = ON")  # 읽기 전용 DB와 같은 쓰기 실패
        if begin:
            conn.execute("BEGIN")
        with caplog.at_level("WARNING"):
            assert set_setting(conn, "lang", "en") is False
        assert caplog.records
        assert conn.in_transaction is begin  # 부르는 쪽 트랜잭션은 그대로 둔다
    finally:
        conn.close()


@pytest.mark.parametrize("version", [2, 0])
def test_rejected_db_keeps_its_journal_mode(tmp_path, version):
    # PR #2 권고(기존 DB 보호): 버전이 맞지 않아 거절한 DB의 저널 모드를 바꾸지 않는다.
    path = tmp_path / "other.db"
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {version}")
    raw.execute("CREATE TABLE something (x)")
    raw.commit()
    raw.close()
    with pytest.raises(SchemaVersionError):
        connect(path)
    raw = sqlite3.connect(path)
    try:
        assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        raw.close()


def _save_together(conn, values) -> bool:
    """set_setting() 설명에 적은 일괄 저장 방법."""
    conn.execute("BEGIN")
    for key, value in values.items():
        if not set_setting(conn, key, value):
            conn.rollback()
            return False
    conn.commit()
    return True


@pytest.mark.parametrize(
    ("action", "interval"),
    # 마지막은 실패한 쓰기의 새 값이 이전 값과 같은 경우다. 값을 다시 읽는 것으로는 알 수 없다.
    [("ABORT", "120"), ("ROLLBACK", "120"), ("ROLLBACK", "60")],
)
def test_settings_saved_together_or_not_at_all(action, interval):
    # 두 번째 쓰기가 실패하면 앞뒤 설정이 모두 이전 값으로 남는다. ROLLBACK은 SQLite가 트랜잭션을
    # 스스로 되돌리는 경우(디스크 부족 등)를 흉내 낸다.
    before = {"lang": "ko", "interval.default": "60", "model.path": "old.gguf"}
    after = {"lang": "en", "interval.default": interval, "model.path": "new.gguf"}
    conn = connect()
    try:
        assert _save_together(conn, before)
        conn.execute(
            "CREATE TEMP TRIGGER fail_interval BEFORE INSERT ON main.settings "
            "WHEN NEW.key = 'interval.default' "
            f"BEGIN SELECT RAISE({action}, 'boom'); END"
        )
        assert not _save_together(conn, after)
    finally:
        conn.close()
    conn = connect()
    try:
        assert {key: get_setting(conn, key) for key in before} == before
        assert _save_together(conn, after)
        assert {key: get_setting(conn, key) for key in after} == after
    finally:
        conn.close()


def test_enable_wal_retries_when_locked(monkeypatch):
    # 여러 프로세스가 새 DB를 동시에 열 때 잠깐 나는 'database is locked'는 다시 시도한다.
    class FakeConn:
        def __init__(self, failures, code=sqlite3.SQLITE_BUSY):
            self.failures = failures
            self.code = code
            self.calls = 0

        def execute(self, sql):
            self.calls += 1
            if self.calls <= self.failures:
                exc = sqlite3.OperationalError("database is locked")
                exc.sqlite_errorcode = self.code
                raise exc

    monkeypatch.setattr(db.time, "sleep", lambda sec: None)
    attempts = len(db._WAL_RETRY_SEC) + 1

    conn = FakeConn(failures=2)
    db._enable_wal(conn)
    assert conn.calls == 3

    conn = FakeConn(failures=attempts)
    with pytest.raises(sqlite3.OperationalError):
        db._enable_wal(conn)
    assert conn.calls == attempts

    # 잠금이 아닌 오류는 다시 시도해도 같으므로 바로 던진다.
    conn = FakeConn(failures=1, code=sqlite3.SQLITE_READONLY)
    with pytest.raises(sqlite3.OperationalError):
        db._enable_wal(conn)
    assert conn.calls == 1

    # busy_timeout만큼 이미 기다렸으면 다시 기다리지 않는다.
    monkeypatch.setattr(db, "_WAL_GIVE_UP_SEC", -1.0)
    conn = FakeConn(failures=1)
    with pytest.raises(sqlite3.OperationalError):
        db._enable_wal(conn)
    assert conn.calls == 1


def test_schema_sql_matches_collaboration_doc():
    doc = (ROOT / "docs" / "COLLABORATION.md").read_text(encoding="utf-8")
    block = re.search(r"### 4\.2 .*?```sql\n(.*?)```", doc, re.S).group(1)
    schema = (ROOT / "expandra" / "store" / "schema.sql").read_text(encoding="utf-8")

    def norm(text: str) -> list[str]:
        return [
            line.rstrip() for line in text.replace("\r\n", "\n").strip().split("\n")
        ]

    assert norm(schema) == norm(block)


def test_schema_statements_split():
    statements = list(_statements(_schema_sql()))
    assert sum(s.lstrip().startswith("CREATE TABLE") for s in statements) == len(TABLES)
    assert all(sqlite3.complete_statement(s) for s in statements)


def test_get_setting_failure_returns_default():
    conn = connect()
    conn.close()
    assert get_setting(conn, "lang") == "ko"
