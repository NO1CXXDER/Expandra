"""주기 실행(A).

부트스트랩의 `run_cycle()`은 수집 없이 잠금을 잡고 빈 실행 기록(`sync_run`)만 남긴다.
수집 · 갱신 · 알림은 수집기 작업 때 채운다.
"""

import sqlite3
from pathlib import Path

from expandra.common.timeutil import now_utc
from expandra.store import lock


def _db_file(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main" and row[2]:
            return Path(row[2])
    return None


def run_cycle(conn: sqlite3.Connection, interval_min: int | None = None) -> int | None:
    """주기가 된 출처를 수집 · 갱신 · 알림하고 sync_run id를 돌려준다.

    interval_min이 None이면 interval.default를 읽고, 값이 있으면 이번 실행에만 쓴다.
    다른 수집이 잠금을 잡고 있으면 None.
    """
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
