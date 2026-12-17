import errno
import gc
import json
import multiprocessing
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from expandra.monitor.watch import run_cycle
from expandra.store import lock
from expandra.store.db import connect

ROOT = Path(__file__).resolve().parents[1]


def _info(tmp_path) -> dict:
    return json.loads((tmp_path / "sync.lock").read_text(encoding="utf-8"))


def _deny(*args, **kwargs):
    raise PermissionError(errno.EACCES, "denied")


# --- 한 프로세스 안에서 ----------------------------------------------------------------


def test_acquire_and_release(tmp_path):
    db = tmp_path / "expandra.db"
    held = lock.acquire(db)
    assert held is not None
    data = _info(tmp_path)
    assert {"pid", "started_at"} <= set(data)
    assert data["pid"] == os.getpid()
    assert lock.acquire(db) is None
    held.release()
    assert not (tmp_path / "sync.lock").exists()
    with lock.acquire(db) as again:
        assert again is not None
    assert not (tmp_path / "sync.lock").exists()
    assert (tmp_path / lock.GUARD_NAME).exists()


@pytest.mark.parametrize("leftover", ['{"pid": 4242, "started_at": "x"}', ""])
def test_leftover_info_file_does_not_block(tmp_path, leftover):
    # 죽은 프로세스가 남긴 sync.lock(쓰다 만 것 포함)은 잠금이 아니다. 덮어쓰고 잡는다.
    (tmp_path / "sync.lock").write_text(leftover, encoding="utf-8")
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    assert _info(tmp_path)["pid"] == os.getpid()
    held.release()


def test_release_twice_does_not_touch_a_newer_lock(tmp_path):
    db = tmp_path / "expandra.db"
    first = lock.acquire(db)
    first.release()
    second = lock.acquire(db)
    assert second is not None
    try:
        first.release()
        assert (tmp_path / "sync.lock").exists()
        assert lock.acquire(db) is None
    finally:
        second.release()


def test_dropped_lock_object_is_freed(tmp_path):
    # release() 전에 예외로 객체를 놓쳐도, 같은 프로세스의 다음 수집이 잠금을 잡을 수 있다.
    db = tmp_path / "expandra.db"
    held = lock.acquire(db)
    assert held is not None
    del held
    gc.collect()
    again = lock.acquire(db)
    assert again is not None
    again.release()


def test_release_frees_lock_even_if_info_file_stays(tmp_path, monkeypatch, caplog):
    # 다른 프로그램이 안내 파일을 열고 있어 못 지워도, 같은 watch의 다음 주기는 잠금을 잡는다.
    db = tmp_path / "expandra.db"
    held = lock.acquire(db)
    with monkeypatch.context() as patch, caplog.at_level("WARNING"):
        patch.setattr(Path, "unlink", _deny)
        held.release()
    assert caplog.records
    assert (tmp_path / "sync.lock").exists()
    again = lock.acquire(db)
    assert again is not None
    again.release()


def test_info_file_write_failure_still_locks(tmp_path, monkeypatch, caplog):
    db = tmp_path / "expandra.db"
    with monkeypatch.context() as patch, caplog.at_level("WARNING"):
        patch.setattr(Path, "write_text", _deny)
        held = lock.acquire(db)
    assert held is not None
    assert caplog.records
    try:
        assert lock.acquire(db) is None
    finally:
        held.release()


def test_unwritable_folder_is_an_error_not_contention(tmp_path, monkeypatch):
    # 가드 파일을 만들 수 없으면 '다른 수집 실행 중'(None)이 아니라 오류다.
    monkeypatch.setattr(lock.os, "open", _deny)
    with pytest.raises(PermissionError):
        lock.acquire(tmp_path / "expandra.db")


def test_only_busy_errors_mean_contention(tmp_path, monkeypatch):
    if sys.platform == "win32":
        module, name, busy = lock.msvcrt, "locking", errno.EACCES
    else:
        module, name, busy = lock.fcntl, "flock", errno.EWOULDBLOCK

    def fail_with(code):
        def fail(*args):
            raise OSError(code, os.strerror(code))

        return fail

    db = tmp_path / "expandra.db"
    monkeypatch.setattr(module, name, fail_with(busy))
    assert lock.acquire(db) is None
    monkeypatch.setattr(module, name, fail_with(errno.ENOLCK))
    with pytest.raises(OSError) as info:
        lock.acquire(db)
    assert info.value.errno == errno.ENOLCK


# --- DB 파일이 잠금 파일과 같을 때 ------------------------------------------------------


def _make_db(path: Path) -> bytes:
    conn = sqlite3.connect(path)
    with conn:
        conn.executescript((ROOT / "expandra/store/schema.sql").read_text("utf-8"))
        conn.execute("INSERT INTO settings (key, value) VALUES ('lang', 'en')")
    conn.close()
    return path.read_bytes()


@pytest.mark.parametrize("name", ["sync.lock", "sync.lock.guard", "Sync.Lock"])
def test_db_named_like_a_lock_file_is_refused_untouched(tmp_path, name):
    # 막지 않으면 안내 파일이 DB를 덮어쓰고, 잠금을 풀 때 지운다.
    db = tmp_path / name
    content = _make_db(db)
    with pytest.raises(lock.ReservedPathError, match="EXPANDRA_DB"):
        connect(db)
    with pytest.raises(lock.ReservedPathError):
        lock.acquire(db)
    conn = sqlite3.connect(db)  # connect()를 거치지 않은 연결도 수집에서 막힌다
    try:
        with pytest.raises(lock.ReservedPathError):
            run_cycle(conn)
    finally:
        conn.close()
    assert db.read_bytes() == content
    assert [path.name for path in tmp_path.iterdir()] == [name]


@pytest.mark.parametrize("name", ["sync.lock", "sync.lock.guard"])
def test_new_db_with_reserved_name_creates_nothing(tmp_path, name):
    with pytest.raises(lock.ReservedPathError):
        connect(tmp_path / "new" / name)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("name", ["sync.lock", "sync.lock.guard"])
def test_db_linked_to_a_lock_file_is_refused(tmp_path, name):
    target = tmp_path / name
    content = _make_db(target)
    db = tmp_path / "expandra.db"
    os.link(target, db)
    with pytest.raises(lock.ReservedPathError):
        connect(db)
    with pytest.raises(lock.ReservedPathError):
        lock.acquire(db)
    assert target.read_bytes() == content


def test_db_symlinked_to_a_lock_file_elsewhere_is_refused(tmp_path):
    (tmp_path / "data").mkdir()
    target = tmp_path / "data" / "sync.lock"
    content = _make_db(target)
    db = tmp_path / "expandra.db"
    try:
        db.symlink_to(target)
    except OSError:
        pytest.skip("이 PC에서는 심볼릭 링크를 만들 수 없다")
    with pytest.raises(lock.ReservedPathError):
        connect(db)
    assert target.read_bytes() == content


def test_leftover_lock_files_do_not_block_a_normal_db(tmp_path):
    # 이름이 다른 DB는 같은 폴더에 잠금 파일이 남아 있어도 열리고, 수집 뒤에도 그대로다.
    for name in (lock.LOCK_NAME, lock.GUARD_NAME):
        (tmp_path / name).write_text("", encoding="utf-8")
    conn = connect(tmp_path / "expandra.db")
    try:
        assert run_cycle(conn) is not None
        assert conn.execute("SELECT count(*) FROM sync_run").fetchone()[0] == 1
    finally:
        conn.close()


def test_another_db_at_the_info_file_is_kept(tmp_path, caplog):
    # 예전에 sync.lock으로 쓰던 DB를 둔 채 EXPANDRA_DB만 바꿔도, 수집이 그 DB를 건드리지 않는다.
    other = tmp_path / "sync.lock"
    content = _make_db(other)
    conn = connect(tmp_path / "expandra.db")
    try:
        with caplog.at_level("WARNING"):
            assert run_cycle(conn) is not None
    finally:
        conn.close()
    assert other.read_bytes() == content
    assert any("그대로 둡니다" in r.getMessage() for r in caplog.records)
    held = lock.acquire(tmp_path / "expandra.db")
    assert (
        lock.acquire(tmp_path / "expandra.db") is None
    )  # 안내 파일이 없어도 잠금은 걸린다
    held.release()
    assert other.read_bytes() == content


def test_file_linked_from_the_info_file_is_kept(tmp_path):
    (tmp_path / "other").mkdir()
    other = tmp_path / "other" / "important.db"
    content = _make_db(other)
    os.link(other, tmp_path / "sync.lock")
    with lock.acquire(tmp_path / "expandra.db"):
        pass
    assert other.read_bytes() == content
    assert (tmp_path / "sync.lock").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS 스트림은 Windows에만 있다")
def test_stream_of_a_lock_file_is_refused(tmp_path):
    with pytest.raises(lock.ReservedPathError):
        connect(Path(f"{tmp_path / 'sync.lock'}:db"))
    assert not (tmp_path / "sync.lock").exists()


# --- 두 프로세스 이상 ------------------------------------------------------------------


def _hold(db: str, pipe) -> None:
    held = lock.acquire(Path(db))
    pipe.send("held" if held is not None else "none")
    pipe.poll(60)  # 놓으라는 신호가 올 때까지 쥐고 있는다
    if held is not None:
        held.release()


class _Holders:
    """다른 프로세스에서 잠금을 잡고, 놓으라고 할 때까지 쥐고 있게 한다.

    프로세스마다 파이프를 따로 쓴다. 공유 Event나 Queue는 쓰던 프로세스가 죽으면 멈출 수 있다.
    """

    def __init__(self) -> None:
        self._ctx = multiprocessing.get_context("spawn")
        self._items: list = []

    def start(self, db: Path) -> int:
        ours, theirs = self._ctx.Pipe()
        proc = self._ctx.Process(target=_hold, args=(str(db), theirs), daemon=True)
        proc.start()
        theirs.close()
        self._items.append((proc, ours))
        return len(self._items) - 1

    def result(self, index: int) -> str:
        pipe = self._items[index][1]
        assert pipe.poll(60), "다른 프로세스가 답하지 않습니다"
        return pipe.recv()

    def kill(self, index: int) -> None:
        proc = self._items[index][0]
        proc.kill()
        proc.join(timeout=30)

    def stop(self) -> None:
        for proc, pipe in self._items:
            try:
                pipe.send("release")
            except OSError:
                pass  # 이미 죽은 프로세스
            proc.join(timeout=30)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=10)
            pipe.close()
        self._items.clear()


@pytest.fixture
def holders():
    group = _Holders()
    yield group
    group.stop()


def test_second_process_fails_while_first_holds(tmp_path, holders):
    # PR #2 리뷰 1번: 첫 작업이 잠금을 쥐고 있는 동안 두 번째 작업은 반드시 실패한다.
    db = tmp_path / "expandra.db"
    assert holders.result(holders.start(db)) == "held"
    assert holders.result(holders.start(db)) == "none"
    assert lock.acquire(db) is None
    holders.stop()
    held = lock.acquire(db)
    assert held is not None
    held.release()


def test_removing_info_file_does_not_let_another_process_in(tmp_path, holders):
    # 이전 방식에서는 잠금 파일을 지우는 순간 다른 쪽도 잠금을 잡을 수 있었다(리뷰 1번의 경합).
    db = tmp_path / "expandra.db"
    assert holders.result(holders.start(db)) == "held"
    (tmp_path / "sync.lock").unlink()
    assert holders.result(holders.start(db)) == "none"
    assert lock.acquire(db) is None


def test_racing_processes_get_one_holder(tmp_path, holders):
    db = tmp_path / "expandra.db"
    (tmp_path / "sync.lock").write_text('{"pid": 0}', encoding="utf-8")
    started = [holders.start(db) for _ in range(3)]
    results = sorted(holders.result(index) for index in started)
    assert results == ["held", "none", "none"]


def test_lock_is_freed_when_holder_dies(tmp_path, holders):
    # 수집 중에 프로세스가 죽어도 OS가 잠금을 푼다. 남은 sync.lock은 덮어쓴다.
    db = tmp_path / "expandra.db"
    first = holders.start(db)
    assert holders.result(first) == "held"
    holders.kill(first)
    deadline = time.monotonic() + 10
    held = lock.acquire(db)
    while held is None and time.monotonic() < deadline:
        time.sleep(0.1)  # OS가 죽은 프로세스의 잠금을 푸는 데 잠깐 걸릴 수 있다
        held = lock.acquire(db)
    assert held is not None
    assert _info(tmp_path)["pid"] == os.getpid()
    held.release()
