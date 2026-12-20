"""사용자 설정의 모델을 검증한 뒤 show 동안만 루프백 서버를 실행한다."""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import time
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from threading import Timer

import httpx
import psutil

from expandra.llm.client import RESPONSE_TIMEOUT
from expandra.store.settings import get_setting, set_setting

READY_TIMEOUT = 60
SUMMARY_TIMEOUT = 60
SHUTDOWN_RESERVE = 1
CONTEXT_SIZE = 8192


def configured(conn):
    model = get_setting(conn, "model.path")
    server = get_setting(conn, "llama.server_path")
    return (Path(server), Path(model)) if model and server else None


def validate(conn, binary, model):
    if (
        not binary.is_absolute()
        or not binary.is_file()
        or binary.name.lower() not in ("llama-server", "llama-server.exe")
    ):
        raise ValueError("llama-server")
    if not model.is_absolute() or not model.is_file():
        raise ValueError("GGUF")
    catalog = json.loads(
        files("expandra")
        .joinpath("data")
        .joinpath("models.json")
        .read_text(encoding="utf-8")
    )
    spec = next((m for m in catalog["models"] if m["file"] == model.name), None)
    stat = model.stat()
    if not spec or not spec["sha256"] or spec["size"] != stat.st_size:
        raise ValueError("GGUF size")
    check = {"size": stat.st_size, "mtime": stat.st_mtime, "sha256": spec["sha256"]}
    try:
        cached = json.loads(get_setting(conn, "model.checked") or "{}")
    except ValueError:
        cached = {}
    if check != cached:
        with model.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != spec["sha256"] or model.stat().st_mtime_ns != stat.st_mtime_ns:
            raise ValueError("GGUF hash")
        set_setting(conn, "model.checked", json.dumps(check))
    return catalog["llama_server"]["args"]


def _available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def summary_deadline():
    return time.monotonic() + SUMMARY_TIMEOUT


@contextmanager
def local_server(binary, model, args, *, deadline=None):
    if deadline is None:
        deadline = summary_deadline()
    cutoff = deadline - SHUTDOWN_RESERVE
    if time.monotonic() >= cutoff:
        raise TimeoutError("llama-server")
    port = _available_port()
    key = secrets.token_hex(32)
    env = {
        k: os.environ[k]
        for k in ("HOME", "PATH", "TMPDIR", "TEMP", "SystemRoot", "LANG")
        if k in os.environ
    }
    env["LLAMA_API_KEY"] = key
    command = [
        str(binary),
        "-m",
        str(model),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "-c",
        str(CONTEXT_SIZE),
        "-t",
        str(psutil.cpu_count(logical=False) or 1),
        *args,
        "--offline",
        "--no-webui",
        "--no-warmup",
        "--parallel",
        "1",
    ]
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        trust_env=False,
        headers={"Authorization": f"Bearer {key}"},
        timeout=RESPONSE_TIMEOUT,
    ) as client:
        proc = subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # HTTP 읽기 제한은 데이터가 도착할 때마다 갱신된다. 준비와 응답을
        # 합친 시간이 지나면 이번 show가 띄운 프로세스만 중단한다.
        watchdog = Timer(max(0, cutoff - time.monotonic()), lambda: proc.kill())
        try:
            watchdog.start()
            ready_by = min(cutoff, time.monotonic() + READY_TIMEOUT)
            while proc.poll() is None:
                remaining = ready_by - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("llama-server")
                try:
                    health = client.get("/health", timeout=min(1, remaining))
                    if (
                        health.status_code == 200
                        and proc.poll() is None
                        and time.monotonic() < ready_by
                    ):
                        break
                except httpx.TransportError:
                    pass
                time.sleep(min(0.2, max(0, ready_by - time.monotonic())))
            else:
                raise TimeoutError("llama-server")
            yield client
            if time.monotonic() >= cutoff:
                raise TimeoutError("llama-server")
        finally:
            watchdog.cancel()
            if watchdog.is_alive():
                watchdog.join()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=min(5, max(0, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if time.monotonic() >= deadline:
            raise TimeoutError("llama-server")
