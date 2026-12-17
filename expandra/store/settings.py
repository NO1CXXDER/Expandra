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


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> bool:
    """설정 값을 저장하고 True. 저장하지 못하면 경고를 남기고 False(협업 문서 §4.1의 2번, §4.4).

    - §4.3에 없는 키는 저장하지 않고 False다.
    - 부르는 쪽의 트랜잭션이 열려 있으면 그 안에서 쓰기만 하고, 커밋은 부르는 쪽이 한다.
      열려 있지 않으면 바로 커밋한다.
    - 여러 값을 함께 저장하거나 함께 되돌리려면 부르는 쪽이 `conn.execute("BEGIN")`으로
      트랜잭션을 먼저 연다. `with conn:`만으로는 첫 쓰기 전까지 트랜잭션이 열리지 않아,
      첫 쓰기가 이 함수이면 여기서 바로 커밋된다.
    - 여러 값을 함께 저장하는 쪽은 쓸 때마다 결과를 보고, False면 거기서 멈추고 전체를 되돌린다.
      끝까지 쓴 뒤 한꺼번에 보면 안 된다. 디스크가 차는 등의 오류로 SQLite가 트랜잭션을 스스로
      되돌리면, 그다음 쓰기는 바로 커밋되기 때문이다.
    """
    if key not in DEFAULTS:
        log.warning("협업 문서 §4.3에 없는 설정 키라 저장하지 않습니다: %s", key)
        return False
    try:
        if conn.in_transaction:
            conn.execute(_UPSERT, (key, value))
        else:
            with conn:
                conn.execute(_UPSERT, (key, value))
    except sqlite3.Error as exc:
        log.warning("설정을 저장하지 못했습니다: %s (%s)", key, exc)
        return False
    return True
