"""수집 잠금(A). 수집이 동시에 두 개 돌지 않게 한다(협업 문서 §3.1).

- 잠금 자체는 DB 파일 옆 `sync.lock.guard`에 건 OS 파일 잠금이다(Windows `msvcrt`,
  macOS · Linux `fcntl`). 수집이 끝날 때까지 쥐고 있다. OS 잠금은 한 번에 한 프로세스만 잡을 수
  있고, 프로세스가 끝나면 OS가 풀어 준다. 그래서 죽은 프로세스의 잠금이 남지 않고, 오래된
  잠금인지 PID로 추측해 지울 일이 없다(지우다 남의 새 잠금을 지우는 경합도 없다).
- `sync.lock`은 누가 언제 잡았는지(PID, 시작 시각) 적는 안내 파일이다. 잠금을 잡으면 새로 쓰고
  (남아 있던 것은 덮어쓴다), 풀 때 지운다. 이 파일을 지우거나 쓰지 못해도 잠금은 그대로다.
- 가드 파일은 지우지 않는다. 지우면 두 프로세스가 서로 다른 파일을 잠글 수 있다.
"""

import errno
import json
import logging
import os
import sys
import weakref
from pathlib import Path

from expandra.common.timeutil import now_utc

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

log = logging.getLogger(__name__)

LOCK_NAME = "sync.lock"
GUARD_NAME = "sync.lock.guard"

# 다른 쪽이 잠금을 쥐고 있을 때 나오는 errno. 그 밖의 실패는 잠금 경합이 아니라 오류다.
if sys.platform == "win32":
    _BUSY = frozenset({errno.EACCES, errno.EDEADLK})  # msvcrt.locking(LK_NBLCK)
else:
    _BUSY = frozenset({errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES})  # flock(LOCK_NB)


def _os_try_lock(fd: int) -> bool:
    """파일에 배타 잠금을 건다. 다른 쪽이 쥐고 있으면 False, 그 밖의 실패는 OSError."""
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in _BUSY:
            return False
        raise
    return True


def _os_unlock(fd: int) -> None:
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass  # 파일을 닫으면 OS가 푼다


def _close(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


class SyncLock:
    """잡은 잠금. `release()`로 풀고, `with` 문으로도 쓴다. 두 번 풀어도 된다."""

    def __init__(self, path: Path, fd: int) -> None:
        self.path = path
        self._fd: int | None = fd
        # release() 없이 객체를 놓쳐도 파일을 닫아 잠금을 푼다. 오래 도는 watch가 자기 잠금에
        # 막히지 않게 하는 안전망이다.
        self._finalizer = weakref.finalize(self, _close, fd)

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        self._finalizer.detach()
        try:
            # 잠금을 쥔 동안 안내 파일은 이 프로세스 것이다. 못 지워도 다음 수집이 덮어쓴다.
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("수집 잠금 안내 파일을 지우지 못했습니다: %s", exc)
        finally:
            _os_unlock(fd)
            _close(fd)

    def __enter__(self) -> "SyncLock":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


def lock_path(db_file: Path) -> Path:
    """안내 파일 `sync.lock`의 경로."""
    return Path(db_file).parent / LOCK_NAME


def acquire(db_file: Path) -> SyncLock | None:
    """잠금을 잡는다. 다른 프로세스(또는 이 프로세스의 다른 잠금)가 쥐고 있으면 None.

    폴더에 가드 파일을 만들 수 없거나 OS 잠금을 쓸 수 없으면 OSError를 던진다. 잠금 경합(None)과
    구분하기 위해서다.
    """
    path = lock_path(db_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.parent / GUARD_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    locked = False
    try:
        locked = _os_try_lock(fd)
    finally:
        if not locked:
            _close(fd)
    if not locked:
        return None
    try:
        _write_info(path)
    except BaseException:
        _os_unlock(fd)
        _close(fd)
        raise
    return SyncLock(path, fd)


def _write_info(path: Path) -> None:
    record = {"pid": os.getpid(), "started_at": now_utc()}
    try:
        path.write_text(json.dumps(record), encoding="utf-8")
    except OSError as exc:
        # 안내 파일일 뿐이다. 잠금은 이미 잡았다.
        log.warning("수집 잠금 안내 파일을 쓰지 못했습니다: %s", exc)
