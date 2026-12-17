import json
import os
import time
from pathlib import Path

from expandra.store import lock


def _write_lock(tmp_path, record) -> Path:
    path = tmp_path / "sync.lock"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_acquire_and_release(tmp_path):
    db = tmp_path / "expandra.db"
    held = lock.acquire(db)
    assert held is not None
    data = json.loads((tmp_path / "sync.lock").read_text(encoding="utf-8"))
    assert {"pid", "started_at"} <= set(data)
    assert data["pid"] == os.getpid()
    assert lock.acquire(db) is None
    held.release()
    assert not (tmp_path / "sync.lock").exists()
    with lock.acquire(db) as again:
        assert again is not None
    assert not (tmp_path / "sync.lock").exists()


def test_dead_pid_lock_is_removed(tmp_path, monkeypatch):
    _write_lock(tmp_path, {"pid": 4242, "started_at": "x"})
    monkeypatch.setattr(lock.psutil, "pid_exists", lambda pid: False)
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


def test_live_lock_is_kept(tmp_path, monkeypatch):
    path = _write_lock(tmp_path, {"pid": 4242, "started_at": "x"})
    monkeypatch.setattr(lock.psutil, "pid_exists", lambda pid: True)
    assert lock.acquire(tmp_path / "expandra.db") is None
    assert path.exists()


def test_reused_pid_is_stale(tmp_path):
    # 살아 있는 PID(이 프로세스)지만 생성 시각이 다르면 다른 프로세스가 남긴 잠금이다.
    _write_lock(tmp_path, {"pid": os.getpid(), "started_at": "x", "proc_created": 1.0})
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


def test_same_process_lock_is_live(tmp_path):
    record = {
        "pid": os.getpid(),
        "started_at": "x",
        "proc_created": lock._own_create_time(),
    }
    _write_lock(tmp_path, record)
    assert lock.acquire(tmp_path / "expandra.db") is None


def test_invalid_pid_is_stale(tmp_path):
    _write_lock(tmp_path, {"pid": 0, "started_at": "x"})
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


def test_unreadable_lock_fresh_then_old(tmp_path):
    path = tmp_path / "sync.lock"
    path.write_text("", encoding="utf-8")
    assert lock.acquire(tmp_path / "expandra.db") is None
    old = time.time() - 60
    os.utime(path, (old, old))
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


def test_unlink_failure_is_treated_as_locked(tmp_path, monkeypatch):
    _write_lock(tmp_path, {"pid": 4242, "started_at": "x"})
    monkeypatch.setattr(lock, "_is_stale", lambda path: True)

    def deny(self, missing_ok=False):
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "unlink", deny)
    assert lock.acquire(tmp_path / "expandra.db") is None


def test_release_does_not_raise_when_unlink_fails(tmp_path, monkeypatch):
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    original = Path.unlink
    blocked = {"on": True}

    def maybe_deny(self, missing_ok=False):
        if blocked["on"]:
            raise PermissionError("in use")
        return original(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", maybe_deny)
    held.release()
    assert (tmp_path / "sync.lock").exists()
    blocked["on"] = False
    held.release()
    assert not (tmp_path / "sync.lock").exists()
