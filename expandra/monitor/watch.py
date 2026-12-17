"""주기 실행(A).

부트스트랩의 `run_cycle()`은 수집 없이 잠금을 잡고 빈 실행 기록(`sync_run`)만 남긴다.
수집 · 갱신 · 알림은 수집기 작업 때 채운다.
"""

import logging
import sqlite3
from pathlib import Path

from expandra.common.timeutil import now_utc
from expandra.store import lock

log = logging.getLogger(__name__)


def _db_file(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main" and row[2]:
            return Path(row[2])
    return None


def run_cycle(conn: sqlite3.Connection, interval_min: int | None = None) -> int | None:
    """주기가 된 출처를 수집 · 갱신 · 알림하고 sync_run id를 돌려준다.

    interval_min이 None이면 interval.default를 읽고, 값이 있으면 이번 실행에만 쓴다.
    다른 수집이 잠금을 잡고 있으면 None. None은 잠금 경합에만 쓴다.

    DB 오류(`sqlite3.Error`)와 잠금을 쓸 수 없는 오류(`OSError`)는 경고를 남기고 그대로 던진다.
    부르는 쪽은 잠금 경합(None)이면 그 주기만 건너뛰고, 오류면 멈춘다. CLI는 이 오류를
    종료 코드 2로 끝낸다(`cli.run`). 잡은 잠금은 오류가 나도 푼다.
    """
    try:
        return _run_cycle(conn, interval_min)
    except (sqlite3.Error, OSError) as exc:
        log.warning("수집을 실행하지 못했습니다: %s", exc)
        raise


def _run_cycle(conn: sqlite3.Connection, interval_min: int | None) -> int | None:
    path = _db_file(conn)
    held = lock.acquire(path) if path is not None else None
    if path is not None and held is None:
        return None
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO sync_run (started_at, finished_at, status) VALUES (?, ?, 'ok')",
                (now_utc(), now_utc()),
            )
        return cur.lastrowid
    finally:
        if held is not None:
            held.release()
