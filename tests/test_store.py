import re
import sqlite3
from pathlib import Path

import pytest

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
        set_setting(conn, "interval.default", "120")
        set_setting(conn, "interval.default", "30")
        assert get_setting(conn, "interval.default") == "30"
    finally:
        conn.close()


def test_set_setting_inside_caller_transaction_follows_caller():
    conn = connect()
    try:
        conn.execute("INSERT INTO settings (key, value) VALUES ('lang', 'en')")
        assert conn.in_transaction
        set_setting(conn, "interval.default", "30")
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
