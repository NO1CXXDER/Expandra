from pathlib import Path

import pytest

from expandra.collect import http
from expandra.collect.http import safe_query
from expandra.refine.merge import normalize_url


@pytest.mark.parametrize(
    "q", ["llm", "speech recognition", "text-to-speech", "qwen3 4b v1.5", ".net", "c", "4"]
)  # fmt: skip
def test_safe_query_ok(q):
    assert safe_query(q) == q


@pytest.mark.parametrize(
    "q",
    [
        "", "   ", "a" * 51, "C:\\Users\\x", "~/models", "/home/x", "a/b", "me@example.com",
        "음성 인식", "llm; rm -rf", "line\nbreak", "tab\tbreak", None,
    ],
)  # fmt: skip
def test_safe_query_rejects(q):
    assert safe_query(q) is None


@pytest.mark.parametrize("q", ["-", ".", "--", "- .", ". - .", "-" * 50])
def test_safe_query_rejects_punctuation_only(q):
    """찾을 낱말이 없는 검색어는 보내지 않는다. `init --keyword -`처럼 들어올 수 있다."""
    assert safe_query(q) is None


def test_safe_query_rejects_user_name(monkeypatch):
    monkeypatch.setattr(http, "_personal_strings", lambda: {"jdoe"})
    assert safe_query("jdoe llm") is None
    assert safe_query("JDOE") is None
    assert safe_query("jdoex llm") == "jdoex llm"


@pytest.mark.parametrize("name", ["xy", "q"])
def test_safe_query_rejects_short_user_name(monkeypatch, name):
    # PR #2 리뷰 2번(§5.1): 1~2자 이름도 독립된 단어로 들어가면 막고,
    # 다른 단어의 일부이면 통과시킨다. 계정 이름과 홈 폴더 이름을 모두 짧게 둔다.
    monkeypatch.setattr(http.getpass, "getuser", lambda: name)
    monkeypatch.setattr(http.Path, "home", classmethod(lambda cls: Path("home") / name))
    assert safe_query(f"{name} llm") is None
    assert safe_query(f"llm {name}") is None
    assert safe_query(name.upper()) is None
    assert safe_query(f"{name}lophone llm") == f"{name}lophone llm"
    assert safe_query(f"llm a{name}") == f"llm a{name}"


def test_safe_query_checks_home_folder_name_separately(monkeypatch):
    monkeypatch.setattr(http.getpass, "getuser", lambda: "someone")
    monkeypatch.setattr(http.Path, "home", classmethod(lambda cls: Path("home") / "Zq"))
    assert safe_query("zq agents") is None
    assert safe_query("zqa agents") == "zqa agents"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/Owner/Repo.git", "https://github.com/owner/repo"),
        ("http://www.github.com/owner/repo/", "https://github.com/owner/repo"),
        ("https://github.com/owner/repo?tab=readme#x", "https://github.com/owner/repo"),
        (
            "https://github.com/owner/repo/tree/main/docs",
            "https://github.com/owner/repo",
        ),
        ("github.com/owner/repo", "https://github.com/owner/repo"),
        (
            "https://huggingface.co/Qwen/Qwen3-4B-GGUF",
            "https://huggingface.co/Qwen/Qwen3-4B-GGUF",
        ),
        (
            "https://hf.co/Qwen/Qwen3-4B/blob/main/README.md",
            "https://huggingface.co/Qwen/Qwen3-4B",
        ),
        ("https://arxiv.org/abs/2401.12345v2", "https://arxiv.org/abs/2401.12345"),
        ("https://arxiv.org/pdf/2401.12345v3.pdf", "https://arxiv.org/abs/2401.12345"),
        ("https://arxiv.org/abs/cs/0112017v1", "https://arxiv.org/abs/cs/0112017"),
        ("https://github.com/owner/repo.", "https://github.com/owner/repo"),
        (
            "https://huggingface.co/Qwen/Qwen3-4B.",
            "https://huggingface.co/Qwen/Qwen3-4B",
        ),
    ],
)
def test_normalize_url(url, expected):
    assert normalize_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/user-attachments/assets/0f1e2d3c",
        "https://github.com/copilot/c/123",
        "https://github.com/advisories/GHSA-xxxx",
        "https://github.com/stars/owner/lists/x",
        "https://huggingface.co/gpt2/resolve/main/config.json",
        "https://huggingface.co/bert-base-uncased/tree/main",
        # 모델 ID는 늘 owner/name이다. 이름만 있는 옛 주소는 묶지 않는다(놓치는 쪽이 안전).
        "https://huggingface.co/bert-base-uncased",
        "ftp://github.com/owner/repo",
    ],
)
def test_normalize_url_rejects_non_repo_links(url):
    assert normalize_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "", None, "ftp://github.com/a/b", "javascript:alert(1)", "https://github.com/owner",
        "https://github.com/topics/llm", "https://github.com/orgs/x/repo",
        "https://huggingface.co/datasets/a/b", "https://huggingface.co/spaces/a/b",
        "https://huggingface.co/gpt2", "https://arxiv.org/list/cs.AI/new",
        "https://example.com/a/b", "https://github.com.evil.example/a/b",
        "https://news.ycombinator.com/item?id=1",
    ],
)  # fmt: skip
def test_normalize_url_rejects(url):
    assert normalize_url(url) is None
