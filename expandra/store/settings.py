"""설정(A). 키와 기본값은 협업 문서 §4.3. 비밀값은 저장하지 않는다."""

import logging
import sqlite3

log = logging.getLogger(__name__)

DEFAULTS = {
    "lang": "ko",
    "interval.default": "",
    "llama.server_path": "",
    "model.path": "",
    "model.checked": "",
}


def get_setting(conn: sqlite3.Connection, key: str) -> str:
    """설정 값. 없으면 §4.3 기본값(목록에 없는 키는 빈 값)."""
    default = DEFAULTS.get(key, "")
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
    except sqlite3.Error as exc:
        log.warning("설정을 읽지 못해 기본값을 씁니다: %s (%s)", key, exc)
        return default
    return default if row is None else row[0]


_UPSERT = (
    "INSERT INTO settings (key, value) VALUES (?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
)


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    """설정 값을 저장한다. 실패하면 경고를 남긴다(협업 문서 §4.1의 2번).

    부르는 쪽의 트랜잭션이 열려 있으면 그 안에서 쓰기만 하고, 커밋은 부르는 쪽이 한다.
    열려 있지 않으면 바로 커밋한다.
    """
    if key not in DEFAULTS:
        log.warning("협업 문서 §4.3에 없는 설정 키입니다: %s", key)
    try:
        if conn.in_transaction:
            conn.execute(_UPSERT, (key, value))
        else:
            with conn:
                conn.execute(_UPSERT, (key, value))
    except sqlite3.Error as exc:
        log.warning("설정을 저장하지 못했습니다: %s (%s)", key, exc)
