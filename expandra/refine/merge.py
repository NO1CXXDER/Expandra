"""링크 정규화와 자료 통합(A).

부트스트랩에는 `normalize_url()`만 있다. B가 '공식 확인'(협업 문서 §3.2)에 쓴다.
"""

import re
from urllib.parse import urlsplit

_GITHUB_HOSTS = {"github.com", "www.github.com"}
_HF_HOSTS = {"huggingface.co", "www.huggingface.co", "hf.co"}
_ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org"}

# 저장소가 아닌 GitHub 첫 경로
_GITHUB_RESERVED = {
    "about", "account", "advisories", "apps", "blog", "codespaces", "collections",
    "contact", "copilot", "customer-stories", "dashboard", "enterprise", "events",
    "explore", "features", "issues", "join", "login", "marketplace", "new",
    "notifications", "orgs", "organizations", "pricing", "pulls", "readme", "resources",
    "search", "security", "settings", "signup", "site", "solutions", "sponsors", "stars",
    "team", "teams", "topics", "trending", "user-attachments", "users",
}  # fmt: skip

# 모델이 아닌 Hugging Face 첫 경로
_HF_RESERVED = {
    "api", "blog", "chat", "collections", "datasets", "docs", "enterprise", "join",
    "learn", "login", "models", "new", "notifications", "organizations", "papers",
    "posts", "pricing", "search", "settings", "spaces", "tasks",
}  # fmt: skip

# 소유자 없는 옛 모델 주소(huggingface.co/gpt2/resolve/...)의 두 번째 경로. 모델 이름이 아니다.
_HF_SUBPATHS = {"blob", "commit", "commits", "discussions", "raw", "resolve", "tree"}

_GH_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_GH_REPO = re.compile(r"[A-Za-z0-9._-]+")
_HF_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ARXIV_ID = re.compile(
    r"(?P<id>\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?(?:\.pdf)?"
)


def normalize_url(url: str) -> str | None:
    """공식 링크를 정규화한다(협업 문서 §3.1). 세 형식이 아니면 None.

    - GitHub: `https://github.com/<소유자>/<저장소>` (소문자, `.git` · 끝 `/` · 쿼리 제거)
    - Hugging Face: `https://huggingface.co/<소유자>/<모델>`
    - arXiv: `https://arxiv.org/abs/<번호>` (버전 제거, PDF 주소도 abs로)
    """
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url:
        return None
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    segments = [s for s in parts.path.split("/") if s]

    if host in _GITHUB_HOSTS:
        return _github(segments)
    if host in _HF_HOSTS:
        return _huggingface(segments)
    if host in _ARXIV_HOSTS:
        return _arxiv(segments)
    return None


def _github(segments: list[str]) -> str | None:
    if len(segments) < 2:
        return None
    owner, repo = segments[0].lower(), segments[1].lower()
    repo = repo.rstrip(".")  # 문장 끝 마침표가 링크에 붙어 온 경우
    if repo.endswith(".git"):
        repo = repo[:-4]
    if owner in _GITHUB_RESERVED or repo in ("", ".", ".."):
        return None
    if not _GH_OWNER.fullmatch(owner) or not _GH_REPO.fullmatch(repo):
        return None
    return f"https://github.com/{owner}/{repo}"


def _huggingface(segments: list[str]) -> str | None:
    if len(segments) < 2:
        return None
    owner, model = segments[0], segments[1].rstrip(".")
    if owner.lower() in _HF_RESERVED or model.lower() in _HF_SUBPATHS:
        return None
    if not _HF_PART.fullmatch(owner) or not _HF_PART.fullmatch(model):
        return None
    return f"https://huggingface.co/{owner}/{model}"


def _arxiv(segments: list[str]) -> str | None:
    if len(segments) < 2 or segments[0] not in ("abs", "pdf"):
        return None
    match = _ARXIV_ID.fullmatch("/".join(segments[1:]))
    if match is None:
        return None
    return f"https://arxiv.org/abs/{match.group('id')}"
