"""수집 잠금(A). DB 파일 옆 `sync.lock`으로 수집이 동시에 두 개 돌지 않게 한다(협업 문서 §3.1).

잠금 파일에는 PID와 시작 시각을 적는다. PID가 다른 프로세스에 다시 쓰인 경우를 가려내려고
프로세스 생성 시각(`proc_created`)도 함께 적는다.
"""

import json
import logging
import os
import time
from pathlib import Path

import psutil

from expandra.common.timeutil import now_utc

log = logging.getLogger(__name__)

LOCK_NAME = "sync.lock"

# 내용을 아직 못 읽는 잠금 파일은 막 만들어진 것일 수 있으므로 이 시간 동안은 살아 있다고 본다.
_FRESH_SEC = 5.0
# 프로세스 생성 시각 비교의 허용 오차(초)
_CREATE_TIME_TOLERANCE = 1.0


def _own_create_time() -> float | None:
    try:
        return psutil.Process().create_time()
    except psutil.Error:
        return None


class SyncLock:
    """잡은 잠금. `release()`로 풀고, `with` 문으로도 쓴다."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def release(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and data.get("pid") == os.getpid():
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("수집 잠금 파일을 지우지 못했습니다: %s", exc)

    def __enter__(self) -> "SyncLock":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


def lock_path(db_file: Path) -> Path:
    return Path(db_file).parent / LOCK_NAME


def _is_stale(path: Path) -> bool:
    """잠금 파일을 남긴 프로세스가 더는 없으면 True."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = int(data["pid"])
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        try:
            return time.time() - path.stat().st_mtime > _FRESH_SEC
        except OSError:
            return False
    if pid <= 0 or not psutil.pid_exists(pid):
        return True
    created = data.get("proc_created")
    if not isinstance(created, int | float):
        return False
    try:
        actual = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return True
    except psutil.Error:
        return False
    # 같은 PID라도 생성 시각이 다르면 PID가 다른 프로세스에 다시 쓰인 것이다.
    return abs(actual - created) > _CREATE_TIME_TOLERANCE


def acquire(db_file: Path) -> SyncLock | None:
    """잠금을 잡는다. 다른 살아 있는 프로세스가 잡고 있으면 None.

    잠금 파일을 남긴 프로세스가 살아 있지 않으면 지우고 진행한다.
    """
    path = lock_path(db_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if not _is_stale(path):
                return None
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # Windows에서 다른 프로세스가 파일을 열고 있으면 지울 수 없다. 잠긴 것으로 본다.
                return None
            continue
        except PermissionError:
            # Windows에서 지우는 중인 파일은 새로 만들 수 없다. 잠긴 것으로 본다.
            return None
        record = {
            "pid": os.getpid(),
            "started_at": now_utc(),
            "proc_created": _own_create_time(),
        }
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        return SyncLock(path)
    return None
