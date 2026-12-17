"""수집 잠금(A). 수집이 동시에 두 개 돌지 않게 한다(협업 문서 §3.1).

- 잠금 자체는 DB 파일 옆 `sync.lock.guard`에 건 OS 파일 잠금이다(Windows `msvcrt`,
  macOS · Linux `fcntl`). 수집이 끝날 때까지 쥐고 있다. OS 잠금은 한 번에 한 프로세스만 잡을 수
  있고, 프로세스가 끝나면 OS가 풀어 준다. 그래서 죽은 프로세스의 잠금이 남지 않고, 오래된
  잠금인지 PID로 추측해 지울 일이 없다(지우다 남의 새 잠금을 지우는 경합도 없다).
- `sync.lock`은 누가 언제 잡았는지(PID, 시작 시각) 적는 안내 파일이다. 잠금을 잡으면 새로 쓰고
  (남아 있던 것은 덮어쓴다), 풀 때 지운다. 이 파일을 지우거나 쓰지 못해도 잠금은 그대로다.
- 가드 파일은 지우지 않는다. 지우면 두 프로세스가 서로 다른 파일을 잠글 수 있다.
- DB 파일이 이 두 파일과 같으면 안내 파일을 쓰고 지우다 DB를 잃는다. `reject_reserved_path()`가
  아무것도 쓰기 전에 막는다. 다른 DB나 링크가 `sync.lock` 자리에 있으면 안내 파일을 쓰지도
  지우지도 않는다(`_is_info_file()`).
"""

import errno
import json
import logging
import os
import stat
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

# 안내 파일의 첫 부분. `_write_info()`가 쓰는 JSON의 시작과 같아야 한다.
_INFO_HEAD = b'{"pid": '

# 다른 쪽이 잠금을 쥐고 있을 때 나오는 errno. 그 밖의 실패는 잠금 경합이 아니라 오류다.
if sys.platform == "win32":
    _BUSY = frozenset({errno.EACCES, errno.EDEADLK})  # msvcrt.locking(LK_NBLCK)
else:
    _BUSY = frozenset({errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES})  # flock(LOCK_NB)


class ReservedPathError(OSError):
    """DB 파일 경로가 수집 잠금이 쓰는 파일과 같다. 사용자가 DB 파일 이름을 바꿔야 한다."""


def reject_reserved_path(db_file: Path) -> None:
    """DB가 `sync.lock`이나 `sync.lock.guard`와 같은 파일이면 ReservedPathError를 던진다.

    파일을 만들거나 바꾸지 않는다. Windows와 macOS는 이름의 대소문자를 가리지 않으므로 어디서나
    가리지 않고 비교하고, 링크는 가리키는 파일까지 본다.
    """
    db_file = Path(db_file)
    for candidate in (db_file, Path(os.path.realpath(db_file))):
        name = candidate.name
        if sys.platform == "win32":
            name = name.split(":")[0]  # `sync.lock:이름`은 sync.lock 안의 스트림이다
        # Windows는 이름 끝의 점과 공백을 무시한다.
        if name.rstrip(" .").casefold() in (LOCK_NAME, GUARD_NAME):
            raise ReservedPathError(_reserved_message(db_file))
        for name in (LOCK_NAME, GUARD_NAME):
            try:
                ours, theirs = os.stat(candidate), os.stat(candidate.parent / name)
            except OSError:
                continue  # 둘 중 하나가 아직 없다
            # 파일 번호를 주지 않는 파일 시스템(0)에서는 모든 파일이 같아 보이므로 비교하지 않는다.
            if ours.st_ino and os.path.samestat(ours, theirs):
                raise ReservedPathError(_reserved_message(db_file))


def _reserved_message(db_file: Path) -> str:
    return (
        f"{db_file}: {LOCK_NAME}와 {GUARD_NAME}는 수집 잠금이 쓰는 파일이라 DB로 쓸 수 없습니다. "
        "DB 파일 이름을 바꾸고 EXPANDRA_DB를 맞춰 주세요."
    )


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

    def __init__(self, path: Path, fd: int, *, wrote_info: bool) -> None:
        self.path = path
        self._wrote_info = wrote_info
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
            # 이 프로세스가 쓴 안내 파일만 지운다. 못 지워도 다음 수집이 덮어쓴다.
            if self._wrote_info and _is_info_file(self.path):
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
    구분하기 위해서다. DB 파일이 잠금 파일과 같으면 ReservedPathError(OSError)를 던진다.
    """
    reject_reserved_path(db_file)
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
        wrote_info = _write_info(path)
    except BaseException:
        _os_unlock(fd)
        _close(fd)
        raise
    return SyncLock(path, fd, wrote_info=wrote_info)


def _is_info_file(path: Path) -> bool:
    """`sync.lock` 자리에 있는 것이 안내 파일이거나 비어 있거나 없으면 True.

    이름만 같은 사용자의 파일(예: 예전에 `sync.lock`으로 쓰던 DB)이나 다른 파일을 가리키는 링크를
    덮어쓰거나 지우지 않으려고 확인한다.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return True
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        return False
    with path.open("rb") as file:
        head = file.read(len(_INFO_HEAD))
    return head in (b"", _INFO_HEAD)


def _write_info(path: Path) -> bool:
    """안내 파일을 쓴다. 썼으면 True."""
    record = {"pid": os.getpid(), "started_at": now_utc()}
    try:
        if not _is_info_file(path):
            log.warning(
                "수집 잠금 안내 파일이 아닌 파일이 있어 그대로 둡니다: %s", path
            )
            return False
        path.write_text(json.dumps(record), encoding="utf-8")
    except OSError as exc:
        # 안내 파일일 뿐이다. 잠금은 이미 잡았다.
        log.warning("수집 잠금 안내 파일을 쓰지 못했습니다: %s", exc)
        return False
    return True
