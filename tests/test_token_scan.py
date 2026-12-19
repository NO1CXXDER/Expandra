"""저장소 파일에서 토큰을 찾는다(협업 문서 §5.1, §5.3).

무시된 디렉터리와 심볼릭 링크는 따라가지 않는다. 실패 시 파일 경로만 알린다.
CI에서는 Git 이력과 무시 규칙에 걸리는 추적 파일도 따로 검사한다.
"""

import re
from fnmatch import fnmatch
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = (
    re.compile(rb"ghp_[A-Za-z0-9]{30,}"),
    re.compile(rb"github_pat_[A-Za-z0-9_]{50,}"),
    re.compile(rb"hf_[A-Za-z0-9]{30,}"),
)
_CHUNK = 64 * 1024
# 가장 긴 패턴의 최소 탐지 길이보다 한 바이트 적게 남기면 경계의 토큰도 잡힌다.
_OVERLAP = len(b"github_pat_") + 50 - 1


def _ignore_rules() -> list[str]:
    rules = [".git", ".env"]
    gitignore = ROOT / ".gitignore"
    if gitignore.exists():
        for line in gitignore.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                rules.append(line)
    return rules


def _ignored(name: str, is_dir: bool, rules: list[str]) -> bool:
    # 이 프로젝트에서 쓰는 파일명 패턴, 디렉터리와 ! 예외를 순서대로 적용한다.
    for rule in reversed(rules):
        if rule.endswith("/") and not is_dir:
            continue
        if fnmatch(name, rule.removeprefix("!").removesuffix("/")):
            return not rule.startswith("!")
    return False


def _repo_files(root: Path, rules: list[str]):
    for path in root.iterdir():
        if path.is_symlink():
            continue
        is_dir = path.is_dir()
        if _ignored(path.name, is_dir, rules):
            continue
        if is_dir:
            yield from _repo_files(path, rules)
        elif path.is_file():
            yield path


def _has_token(path: Path) -> bool:
    tail = b""
    with path.open("rb") as source:
        while chunk := source.read(_CHUNK):
            data = tail + chunk
            if any(pattern.search(data) for pattern in PATTERNS):
                return True
            tail = data[-_OVERLAP:]
    return False


@pytest.mark.parametrize(
    "prefix,body",
    [(b"ghp_", b"A1" * 15), (b"hf_", b"x" * 30), (b"github_pat_", b"a_" * 25)],
)
def test_token_after_5mb_across_read_boundary(tmp_path, prefix, body):
    path = tmp_path / "large.txt"
    token = prefix + body
    with path.open("wb") as f:
        f.seek(80 * _CHUNK - len(token) + 1)
        f.write(token[:-1])
    assert path.stat().st_size > 5_000_000
    assert not _has_token(path)
    with path.open("ab") as f:
        f.write(token[-1:])
    assert _has_token(path)


def test_token_on_one_line_and_ordinary_names(tmp_path):
    path = tmp_path / "sample"
    path.write_bytes(b"hf_tasks = terms['hf_tasks']; github_topics")
    assert not _has_token(path)
    path.write_bytes(b"token = 'ghp_" + b"A1" * 18 + b"'")
    assert _has_token(path)


def test_ignored_files_are_skipped(tmp_path):
    for name in (
        ".env",
        ".env.local",
        ".env.production",
        "data/.env.example",
        ".git/config",
        ".local-dev/note.txt",
        ".venv/lib/x.py",
        "data/expandra.db",
        "data/expandra.db-wal",
        "data/expandra.db-shm",
        "data/expandra.db-journal",
        "models/qwen.gguf",
        "expandra/cli/__init__.py",
        "README.md",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    files = {
        p.relative_to(tmp_path).as_posix()
        for p in _repo_files(tmp_path, _ignore_rules())
    }
    assert files == {"data/.env.example", "expandra/cli/__init__.py", "README.md"}


def test_no_tokens_in_repository():
    found = [
        str(path.relative_to(ROOT))
        for path in _repo_files(ROOT, _ignore_rules())
        if _has_token(path)
    ]
    assert found == []
