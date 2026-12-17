"""저장소 파일 전체에서 토큰처럼 보이는 문자열을 찾는다(협업 문서 §5.3).

`.gitignore`가 빼는 파일(`.env`, DB, 가상환경 등)은 읽지 않는다(§5.1: `.env`는 읽지 않는다).
"""

import re
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = [
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{50,}"),
    re.compile(r"hf_[A-Za-z0-9]{30,}"),
]


def _ignore_rules() -> list[str]:
    rules = [".git/", ".env"]
    gitignore = ROOT / ".gitignore"
    if gitignore.exists():
        for line in gitignore.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "!")):
                rules.append(line)
    return rules


def _ignored(rel: Path, rules: list[str]) -> bool:
    parts = rel.parts
    for rule in rules:
        if rule.endswith("/"):
            if any(fnmatch(part, rule.rstrip("/")) for part in parts[:-1]):
                return True
        elif any(fnmatch(part, rule) for part in parts):
            return True
    return False


def _repo_files():
    rules = _ignore_rules()
    for path in ROOT.rglob("*"):
        if path.is_file() and not _ignored(path.relative_to(ROOT), rules):
            yield path


def find_tokens(text: str) -> list[str]:
    return [m.group(0) for p in PATTERNS for m in p.finditer(text)]


def test_patterns_catch_tokens_and_skip_names():
    fake = "ghp_" + "A1" * 18
    assert find_tokens(f"token = '{fake}'") == [fake]
    assert find_tokens("hf_" + "x" * 34)
    assert find_tokens("github_pat_" + "a_" * 30)
    assert find_tokens("hf_tasks = terms['hf_tasks']; github_topics") == []


def test_ignored_files_are_skipped():
    rules = _ignore_rules()
    assert _ignored(Path(".env"), rules)
    assert _ignored(Path(".venv/lib/x.py"), rules)
    assert _ignored(Path("data/expandra.db"), rules)
    assert _ignored(Path("models/qwen.gguf"), rules)
    assert not _ignored(Path("expandra/cli/__init__.py"), rules)
    assert not _ignored(Path("README.md"), rules)


def test_no_tokens_in_repository():
    found = []
    for path in _repo_files():
        if path.stat().st_size > 5_000_000:
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore")
        if find_tokens(text):
            found.append(str(path.relative_to(ROOT)))
    assert found == []
