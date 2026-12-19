"""버전 기록(A). 협업 문서 §3.1 "버전 변경 알림", §4.2 `item_version`.

트랜잭션은 부르는 쪽(`merge.save_items`)이 연다.
"""

import sqlite3


def record_version(
    conn: sqlite3.Connection,
    item_id: int,
    tag: str,
    *,
    published_at: str | None,
    url: str | None,
    seen_at: str,
) -> bool:
    """버전을 적는다. 이 항목에서 처음 보는 태그이고 지금까지 본 것보다 새것이면 True.

    최신 릴리스가 지워져 더 오래된 릴리스가 '최신'으로 올 수 있다. 처음 보는 태그라도 공개
    시각이 이미 본 것보다 앞서면 적기만 하고 False를 돌려준다.
    """
    known = conn.execute(
        "SELECT 1 FROM item_version WHERE item_id = ? AND tag = ?", (item_id, tag)
    ).fetchone()
    newest = conn.execute(
        "SELECT max(published_at) FROM item_version WHERE item_id = ?", (item_id,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO item_version (item_id, tag, published_at, url, first_seen) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(item_id, tag) DO UPDATE SET "
        "published_at = coalesce(excluded.published_at, published_at), "
        "url = coalesce(excluded.url, url)",
        (item_id, tag, published_at, url, seen_at),
    )
    if known is not None:
        return False
    return newest is None or published_at is None or published_at >= newest
