"""init에서는 파일만 검사한다. 다운로드나 서버 실행은 하지 않는다."""

import hashlib
import json
import os
from importlib.resources import files
from pathlib import Path


def _catalog() -> dict:
    path = files("expandra").joinpath("data").joinpath("models.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _models() -> list[dict]:
    return _catalog()["models"]


def server_setting(value: str) -> dict[str, str]:
    path = Path(value).expanduser().resolve(strict=True)
    if (
        path.name.lower() not in ("llama-server", "llama-server.exe")
        or not path.is_file()
        or not os.access(path, os.X_OK)
    ):
        raise ValueError("llama-server")
    return {"llama.server_path": str(path)}


def model_settings(value: str) -> dict[str, str]:
    """등록할 때는 기존 캐시와 무관하게 SHA-256을 계산한다(§5.1)."""
    path = Path(value).expanduser().resolve(strict=True)
    spec = next((m for m in _models() if m["file"] == path.name), None)
    before = path.stat()
    if not path.is_file() or not spec or before.st_size != spec["size"]:
        raise ValueError("GGUF")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.stat()
    if (
        digest != spec["sha256"]
        or not os.path.samestat(before, after)
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise ValueError("SHA-256")
    return {
        "model.path": str(path),
        "model.checked": json.dumps(
            {"size": after.st_size, "mtime": after.st_mtime, "sha256": digest}
        ),
    }


def local_pair() -> tuple[Path, Path] | None:
    """사용자 전용 설치 위치만 조회한다. PATH나 현재 작업 폴더에서 서버를 고르지 않는다."""
    try:
        root = Path.home() / ".expandra"
        spec = _catalog()
        build = spec["llama_server"]["build"]
        binary = "llama-server.exe" if os.name == "nt" else "llama-server"
        server = root / "runtime" / f"llama-{build}" / binary
        model = root / "models" / spec["models"][0]["file"]
        if all(
            p.is_file() and p.resolve().is_relative_to(root.resolve())
            for p in (server, model)
        ):
            return server, model
    except (OSError, RuntimeError):
        pass
    return None
