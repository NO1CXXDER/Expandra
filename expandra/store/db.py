"""DB 연결(A). 협업 문서 §4.1의 4 · 7번, §4.4."""

import os
import sqlite3
import time
from importlib.resources import files
from pathlib import Path

from expandra.store.lock import reject_reserved_path

SCHEMA_VERSION = 1

# WAL로 바꾸다 잠금에 걸렸을 때 다시 시도하는 간격과, 다시 시도를 그만두는 시간(초)
_WAL_RETRY_SEC = (0.05, 0.1, 0.2, 0.4)
_WAL_GIVE_UP_SEC = 2.0


class SchemaVersionError(RuntimeError):
    """DB의 스키마 버전이 코드와 다르다. 사용자에게 알리고 멈춘다."""


def db_path() -> Path:
    """환경 변수 EXPANDRA_DB, 없으면 ~/.expandra/expandra.db."""
    env = os.environ.get("EXPANDRA_DB")
    if env:
        return Path(env)
    return Path.home() / ".expandra" / "expandra.db"


def _schema_sql() -> str:
    return (
        files("expandra")
        .joinpath("store")
        .joinpath("schema.sql")
        .read_text(encoding="utf-8")
    )


def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _statements(script: str):
    """SQL 스크립트를 문장 단위로 나눈다."""
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer.strip()
            buffer = ""


def _create_schema(conn: sqlite3.Connection, target: Path) -> int:
    """새 DB에 스키마를 한 트랜잭션으로 만든다.

    쓰기 잠금을 잡은 뒤 다시 확인하므로, 두 프로세스가 동시에 새 DB를 열어도
    한쪽만 만들고 중간에 실패하면 아무것도 남지 않는다.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _user_version(conn)
        if version == 0:
            tables = conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE type = 'table'"
            ).fetchone()[0]
            if tables:
                raise SchemaVersionError(f"{target}: 스키마 버전이 없는 DB입니다.")
            for statement in _statements(_schema_sql()):
                conn.execute(statement)
            version = _user_version(conn)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return version


def _enable_wal(conn: sqlite3.Connection) -> None:
    """WAL 모드로 바꾼다.

    여러 프로세스가 새 DB를 동시에 처음 열면 busy_timeout과 관계없이 바로 'database is locked'가
    날 수 있다. 이때만 짧게 몇 번 다시 시도한다. busy_timeout만큼 이미 기다렸거나 잠금이 아닌
    오류(읽기 전용 등)면 바로 던진다.
    """
    give_up_at = time.monotonic() + _WAL_GIVE_UP_SEC
    for delay in (*_WAL_RETRY_SEC, None):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            busy = code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            if delay is None or not busy or time.monotonic() > give_up_at:
                raise
            time.sleep(delay)


def connect(path: Path | None = None) -> sqlite3.Connection:
    """path가 없으면 환경 변수 EXPANDRA_DB, 그것도 없으면 ~/.expandra/expandra.db(폴더가 없으면 만든다).

    WAL, busy_timeout=5000, foreign_keys=ON, row_factory=sqlite3.Row로 설정한다.
    새 DB면 schema.sql로 만든다. 스키마 버전이 다르거나 열지 못하면 예외를 던진다.
    수집 잠금이 쓰는 파일 이름이면 아무것도 만들지 않고 ReservedPathError를 던진다.
    """
    target = Path(path) if path is not None else db_path()
    reject_reserved_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        version = _user_version(conn)
        if version == 0:
            version = _create_schema(conn, target)
        if version != SCHEMA_VERSION:
            raise SchemaVersionError(
                f"{target}: DB 스키마 버전 {version}, 필요한 버전 {SCHEMA_VERSION}"
            )
        # 저널 모드는 파일에 남는 설정이다. 버전이 맞는 것을 확인한 뒤에만 바꾼다.
        _enable_wal(conn)
    except BaseException:
        conn.close()
        raise
    return conn
