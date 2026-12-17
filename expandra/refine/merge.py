"""링크 정규화와 자료 통합(A). 협업 문서 §3.1 "자료 통합과 버전".

- `normalize_url()`: 공식 링크 정규화. B가 '공식 확인'(§3.2)에 쓴다.
- `extract_links()`, `declared_links()`: 원문 속 공식 링크와, 그 가운데 같은 프로젝트의
  자료라고 밝힌 것.
- `save_items()`: 수집한 항목을 저장하고 같은 기술을 합친다. `sync`가 부른다.
"""

import json
import logging
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from expandra.refine.clean import clean_summary, clean_title, drop_comments
from expandra.refine.version import record_version

if TYPE_CHECKING:  # B가 normalize_url만 쓸 때 HTTP 쪽을 함께 읽지 않게 한다
    from expandra.collect import Candidate, Detail

log = logging.getLogger(__name__)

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


# --- 원문 속 공식 링크(§3.1 "항목의 링크") --------------------------------------------

# 주소 앞에 글자 · `/` · `=` 등이 붙어 있으면 다른 주소의 일부이거나 매개변수다
# (`api.github.com`, `web.archive.org/web/https://...`, `?url=https://...`).
# 주소에는 ASCII만 허용해, 바로 붙은 한글 조사(`.../repo를`)를 떼어 낸다.
_LINK = re.compile(
    r"(?<![A-Za-z0-9._%@/=-])(?:https?://)?(?:www\.)?"
    r"(?:github\.com|huggingface\.co|hf\.co|arxiv\.org)"
    r"/[A-Za-z0-9._~/?#@!$&+,;=%:-]+",
    re.IGNORECASE,
)


# 마크다운과 LaTeX가 밑줄 등의 앞에 붙이는 `\`. 그대로 두면 `my\_repo`가 `my`로 잘린다.
_ESCAPE = re.compile(r"\\([_%#&~])")


def _normalize_found(found: str) -> str | None:
    return normalize_url(found.rstrip(".,;:!?&"))


def extract_links(text: str | None) -> list[str]:
    """원문에서 찾은 공식 링크를 정규화해 나온 순서대로 돌려준다(중복 제거)."""
    if not isinstance(text, str):
        return []
    text = _ESCAPE.sub(r"\1", text)
    links = dict.fromkeys(_normalize_found(m.group(0)) for m in _LINK.finditer(text))
    return [link for link in links if link is not None]


# --- 같은 프로젝트라고 밝힌 링크(§3.1 "동일 기술") ----------------------------------------
#
# 서로 링크한 것만으로는 묶지 않는다. 링크가 든 문장(목록 항목, 표의 행)이 다음 중 하나로
# 상대를 '이 프로젝트의 자료'라고 밝혀야 한다.
#   1. 이름표: `Repository: <링크>`, `[Paper](<링크>)`, `모델: <링크>`
#   2. 소유 · 공개 표현과 자료 이름: "our model", "official implementation",
#      "code is available at", "이 프로젝트의 모델"
# 비교 · 의존 · 인용을 뜻하는 말이 그 문장이나 위의 제목에 있으면 밝힌 것으로 보지 않는다.
# 잘못 묶으면 남의 설치 안내가 섞이므로, 확실하지 않으면 묶지 않는 쪽을 고른다.

# 이보다 뒤에 있는 문장은 보지 않는다.
_DECLARE_MAX = 300_000
# 이름표로 볼 글의 최대 길이. 더 길면 이름표가 아니다.
_LABEL_MAX = 100

# 링크가 가리키는 출처별 자료 이름
_NOUNS = {
    "github": (
        r"github|git|code|source|repo|repository|project|implementation"
        r"|저장소|코드|소스|구현|구현체|깃허브|프로젝트"
    ),
    "huggingface": (
        r"models?|weights|checkpoints?|hugging ?face|hf|model cards?"
        r"|모델|모델 카드|가중치|체크포인트|허깅 ?페이스"
    ),
    "arxiv": (
        r"paper|preprint|arxiv|technical report|tech report|publication"
        r"|논문|기술 보고서"
    ),
}
# 이름표 하나가 통째로 이 형식이어야 한다. 예: "Source code", "공식 모델", "Paper [optional]"
_LABEL = {
    source: re.compile(
        rf"(?:(?:the|our|official|project|model|source|github|hf|hugging ?face|공식|우리|"
        rf"이 프로젝트의|이 모델의|이 논문의) )*"
        rf"(?:{nouns})(?: (?:{nouns}|page|link|hub|페이지|링크))*(?: ?\(?optional\)?)?",
        re.IGNORECASE,
    )
    for source, nouns in _NOUNS.items()
}
_NOUN = {
    "github": re.compile(
        r"(?<![\w/-])(?:github|code|source|repo|repository|implementation)(?![\w/-])"
        r"|저장소|코드|소스|구현|깃허브",
        re.IGNORECASE,
    ),
    "huggingface": re.compile(
        r"(?<![\w/-])(?:models?|weights|checkpoints?|hugging ?face)(?![\w/-])"
        r"|모델|가중치|체크포인트|허깅 ?페이스",
        re.IGNORECASE,
    ),
    "arxiv": re.compile(
        r"(?<![\w/-])(?:paper|preprint|arxiv|technical report|tech report)(?![\w/-])"
        r"|논문|기술 보고서",
        re.IGNORECASE,
    ),
}
_OWN = re.compile(
    r"(?<![\w/-])(?:our|official(?:ly)?|available|released?|open-?sourced?"
    r"|this (?:project|repo|repository|model|paper|work|implementation|library|package|tool))"
    r"(?![\w/-])"
    r"|공식|공개|배포|우리|저희|(?<![가-힣])[이본] ?(?:프로젝트|모델|저장소|논문|연구|구현|도구)",
    re.IGNORECASE,
)
_NOT_OWN = re.compile(
    r"(?<![\w/-])(?:compar\w*|vs|versus|unlike|baselines?|benchmark\w*|alternatives?"
    r"|similar|related|(?:an)?other|competitors?"
    r"|bas(?:e|ed)|fork\w*|derived|adapted|ported|converted|built (?:on|with|using)"
    r"|use[sd]?|using|powered|trained (?:with|on|using)|fine-?tun\w*|distill\w*"
    r"|depend\w*|requir\w*|support\w*|compatible|integrat\w*"
    r"|inspired|thanks?|acknowledg\w*|credits?|cites|cited|references?"
    r"|unofficial|third-?party|community|not|original|upstream"
    r"|previous|earlier|predecessor|e\.g|example)(?![\w/-])"
    r"|n't(?!\w)"
    r"|비교|대비|대안|벤치마크|경쟁|유사|비슷|관련|다른|기반|파생|포크|변환|미세 ?조정|증류"
    r"|사용하|사용한|사용합|사용했|이용하|이용한|활용|의존|필요|지원|호환|연동"
    r"|영감|감사|인용한|참고 ?(?:문헌|자료|논문|구현)|비공식|커뮤니티|아니|아닌|아님"
    r"|원본|원저|이전|예시",
    re.IGNORECASE,
)

_IMAGE = re.compile(r"!\[([^\[\]]{0,200})\]\([^()\s]{0,1000}(?:\s[^()]{0,200})?\)")
_HTML_IMAGE = re.compile(r"<img\s(?:[^<>]{0,1000}\s)?alt=[\"']([^\"'<>]{0,200})[\"'][^<>]{0,1000}>", re.I)  # fmt: skip
_HTML_LINK = re.compile(r"<a\s[^<>]{0,500}?href=[\"']([^\"'<>]{1,1000})[\"'][^<>]{0,500}>", re.I)  # fmt: skip
_HTML_HEADING = re.compile(r"<h([1-6])(?:\s[^<>]{0,500})?>", re.I)
_HTML_BREAK = re.compile(r"</?(?:br|p|div|li|tr|h[1-6]|ul|ol|table)(?:[\s/][^<>]{0,500})?>", re.I)  # fmt: skip
_HTML_TAG = re.compile(r"</?[a-z][a-z0-9]{0,15}(?:[\s/][^<>]{0,1000})?>", re.I)
_MD_LINK = re.compile(r"\[([^\[\]]{0,300})\]\(\s*<?([^()\s<>]{1,1000})>?[^()]{0,300}\)")
_DOUBLE_BRACKET = re.compile(r"\[\[([^\[\]]{0,300})\]\]\(")  # [[Paper]](주소)
_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+(.*)")
_LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,9}[.)])\s+(.*)")
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+|\s[|·•]\s")
# 이름표를 읽을 때 무시하는 글자(강조, 괄호, 그림 문자 등). 글자와 숫자, 콜론만 남긴다.
_MARKUP = re.compile(r"[^\w\s:：]|_")

_NAME = re.compile(r"\w[-_/.]\w")

# 문장 안의 링크를 바꿔 넣는 표시. 앞은 링크 글자, 뒤는 주소다.
_MARK = "\x00"


def _paragraphs(text: str) -> list[tuple[str, bool]]:
    """문단 · 목록 항목 · 표의 행으로 나눈다. (글, 비교 · 관련 자료 제목 아래인가)"""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":  # 모델 카드 머리의 YAML
        for i, line in enumerate(lines[1:], 1):
            if line.strip() in ("---", "..."):
                lines = lines[i + 1 :]
                break
    result: list[tuple[str, bool]] = []
    headings: dict[int, bool] = {}
    current: list[str] = []
    fence = None

    def flush() -> None:
        if current:
            result.append((" ".join(current), any(headings.values())))
            current.clear()

    for line in lines:
        mark = _FENCE.match(line)
        if fence is not None:
            if mark and mark.group(1).startswith(fence):
                fence = None
            continue
        if mark:
            flush()
            fence = mark.group(1)
            continue
        line = line.strip().lstrip(">").strip()
        heading = _HEADING.match(line)
        item = _LIST_ITEM.match(line)
        if not line:
            flush()
        elif heading:
            flush()
            level = len(heading.group(1))
            headings = {k: v for k, v in headings.items() if k < level}
            result.append((heading.group(2), any(headings.values())))
            # 문서 제목(1단계)은 아래 내용의 성격을 정하지 않는다.
            if level > 1:
                headings[level] = _NOT_OWN.search(heading.group(2)) is not None
        elif line.startswith("|"):
            flush()
            cells = [c.strip() for c in line.strip("|").split("|")]
            # 두 칸짜리 표는 '이름: 값'이다.
            row = ": ".join(cells) if len(cells) == 2 else " | ".join(cells)
            result.append((row, any(headings.values())))
        else:
            if item:
                flush()
                line = item.group(1)
            current.append(line)
    flush()
    return result


def _source_of(url: str) -> str:
    if url.startswith("https://github.com/"):
        return "github"
    return "arxiv" if url.startswith("https://arxiv.org/") else "huggingface"


def _is_label(text: str, source: str) -> bool:
    if _NAME.search(text):  # `our-model`처럼 저장소 이름인 글자는 이름표가 아니다
        return False
    text = " ".join(_MARKUP.sub(" ", text[:_LABEL_MAX]).split())
    return _LABEL[source].fullmatch(text) is not None


def declared_links(text: str | None) -> set[str]:
    """원문이 '이 프로젝트의 자료'라고 밝힌 공식 링크(위 규칙)."""
    if not isinstance(text, str):
        return set()
    text = drop_comments(text[:_DECLARE_MAX].replace(_MARK, ""))
    text = _ESCAPE.sub(r"\1", text)
    text = _DOUBLE_BRACKET.sub(r"[\1](", text)
    text = _HTML_IMAGE.sub(lambda m: f" {m.group(1)} ", text)
    text = _IMAGE.sub(lambda m: m.group(1), text)
    text = _HTML_LINK.sub(lambda m: f"[[{_MARK}{m.group(1)}{_MARK}", text)
    text = re.sub(r"</a>", "]]", text, flags=re.IGNORECASE)
    text = _HTML_HEADING.sub(lambda m: "\n\n" + "#" * int(m.group(1)) + " ", text)
    text = _HTML_TAG.sub("", _HTML_BREAK.sub("\n\n", text))
    found: set[str] = set()
    for paragraph, under_unrelated in _paragraphs(text):
        if under_unrelated:
            continue
        for sentence in _SENTENCE_END.split(paragraph):
            found |= _declared_in(sentence)
    return found


_HTML_LINK_TEXT = re.compile(
    rf"\[\[{_MARK}([^{_MARK}]*){_MARK}([^{_MARK}\[\]]{{0,300}})\]\]"
)
_PLACE = re.compile(rf"{_MARK}(\d+){_MARK}")
_OTHER_URL = re.compile(r"https?://[^\s<>()\[\]]+", re.IGNORECASE)


def _declared_in(sentence: str) -> set[str]:
    """문장 하나에서 밝힌 링크."""
    links: list[tuple[str, str]] = []  # (링크 글자, 정규화한 주소)

    def keep(label: str, url: str) -> str:
        # 주소 속 낱말(`/compare/` 등)은 문장의 뜻이 아니므로 글에서 뺀다.
        label = _OTHER_URL.sub(" ", _LINK.sub(" ", label))
        normalized = extract_links(url)
        if not normalized:
            return f" {label} "
        links.append((label, normalized[0]))
        return f" {_MARK}{len(links) - 1}{_MARK} "

    sentence = _HTML_LINK_TEXT.sub(lambda m: keep(m.group(2), m.group(1)), sentence)
    sentence = _MD_LINK.sub(lambda m: keep(m.group(1), m.group(2)), sentence)
    sentence = _LINK.sub(lambda m: keep("", m.group(0)), sentence)
    if not links:
        return set()
    # [글, 링크 번호, 글, 링크 번호, ..., 글]
    parts = _PLACE.split(_OTHER_URL.sub(" ", sentence))
    words = " ".join([*parts[::2], *(label for label, _ in links)])
    if _NOT_OWN.search(words):
        return set()
    found = set()
    for before, number in zip(parts[::2], parts[1::2], strict=False):
        label, url = links[int(number)]
        source = _source_of(url)
        before = before.strip(" \t*_`[(<")
        if (
            (label and _is_label(label, source))
            or (before.endswith((":", "：")) and _is_label(before[:-1], source))
            or (_OWN.search(words) and _NOUN[source].search(words))
        ):
            found.add(url)
    return found


# --- 저장(§4.1의 4번, §4.2) ---------------------------------------------------------

# 대표 링크 우선순위(§3.1)
_PRIORITY = {"github": 0, "huggingface": 1, "arxiv": 2, "hackernews": 3}
_METRICS = (
    "stars", "forks", "downloads_30d", "downloads_total", "likes", "points", "comments",
)  # fmt: skip


@contextmanager
def _atomic(conn: sqlite3.Connection) -> Iterator[None]:
    """블록 전체를 한꺼번에 쓰거나 아무것도 쓰지 않는다.

    부르는 쪽 트랜잭션이 열려 있으면 그 안에서 이 블록이 쓴 것만 되돌리고, 커밋은 부르는
    쪽이 한다. 열려 있지 않으면 블록이 끝날 때 커밋한다.
    """
    conn.execute("SAVEPOINT refine")
    try:
        yield
        conn.execute("RELEASE refine")  # 바깥 트랜잭션이 없으면 여기서 커밋한다
    except BaseException:
        # 디스크 부족 같은 오류는 SQLite가 트랜잭션 전체를 이미 되돌렸을 수 있다.
        if conn.in_transaction:
            conn.execute("ROLLBACK TO refine")
            conn.execute("RELEASE refine")
        raise


@dataclass(frozen=True)
class SaveResult:
    """`save_items()`가 쓴 것. 알림과 `sync_run.counts`에 쓴다."""

    saved: int  # 저장하거나 갱신한 항목 수
    new_tech_ids: list[int]  # 이번에 생겼고, 기존 기술과 합쳐지지 않은 기술
    new_versions: list[tuple[int, str]]  # (기술 ID, 릴리스 태그). 알림 조건을 만족한 것


def official_url(source: str, external_id: str) -> str:
    """항목의 공식 주소. `normalize_url()`의 결과와 같은 형식이다.

    고유 ID로 만들어 서로 다른 항목의 주소가 겹치지 않게 한다(`tech.canonical_url`은 유일).
    """
    if source == "github":
        return f"https://github.com/{external_id.lower()}"
    if source == "huggingface":
        return f"https://huggingface.co/{external_id}"
    if source == "arxiv":
        return f"https://arxiv.org/abs/{external_id}"
    return f"https://news.ycombinator.com/item?id={external_id}"


def _find_item(conn: sqlite3.Connection, source: str, external_id: str):
    """GitHub는 대소문자만 다른 이름이 같은 저장소다. DB의 유일 조건은 구분한다."""
    match = "lower(external_id) = lower(?)" if source == "github" else "external_id = ?"
    return conn.execute(
        f"SELECT * FROM item WHERE source = ? AND {match}", (source, external_id)
    ).fetchone()


def save_items(
    conn: sqlite3.Connection,
    source: str,
    candidates: "list[Candidate]",
    details: "dict[str, Detail] | None" = None,
) -> SaveResult:
    """출처 하나에서 수집한 항목과 상세 조회 결과를 저장하고, 같은 기술을 합친다.

    `details`는 `DetailResult.details`(고유 ID → 결과)다. 이번에 찾은 항목이 아니어도 된다
    (지난 실행에서 미룬 조회). 네트워크 조회를 모두 마친 뒤에 부른다. 중간에 실패하면 아무것도 쓰지 않는다.
    출처 상태(`source_state`)를 함께 쓰려면 `with conn:` 안에서 부른다.
    """
    new_tech_ids: list[int] = []
    versions: list[tuple[int, str]] = []
    # 초록은 1,000자에서 잘려 저장되므로 링크와 밝힌 관계는 받은 원문에서 읽는다.
    originals: dict[int, str] = {}
    touched: dict[int, None] = {}
    with _atomic(conn):
        for candidate in candidates:
            item_id, created_tech = _save_candidate(conn, candidate)
            touched[item_id] = None
            if created_tech is not None:
                new_tech_ids.append(created_tech)
            if source == "arxiv" and candidate.summary:
                originals[item_id] = candidate.summary
        for external_id, detail in (details or {}).items():
            item = _find_item(conn, source, external_id)
            if item is None:
                log.warning("%s: 저장되지 않은 항목의 상세 조회를 버립니다.", source)
                continue
            touched[item["id"]] = None
            tag = _save_detail(conn, item, detail)
            if tag is not None:
                versions.append((item["id"], tag))
        for item_id in touched:
            _join_same_projects(conn, item_id, originals)
        for tech_id in {_tech_of(conn, item_id) for item_id in touched}:
            _update_representative(conn, tech_id)
        alive = [i for i in new_tech_ids if _tech_exists(conn, i)]
        new_versions = [(_tech_of(conn, item_id), tag) for item_id, tag in versions]
    return SaveResult(len(candidates), alive, new_versions)


def _save_candidate(
    conn: sqlite3.Connection, candidate: "Candidate"
) -> tuple[int, int | None]:
    """항목 하나를 만들거나 갱신한다. (항목 ID, 새로 만든 기술 ID 또는 None)"""
    source, external_id = candidate.source, candidate.external_id
    title = clean_title(candidate.title, external_id)
    values = {
        "external_id": external_id,
        "url": candidate.url,
        "title": title,
        "summary": clean_summary(candidate.summary),
        "tags": _json(candidate.tags),
        "language": candidate.language,
        "license": candidate.license,
        "extra": _json(candidate.extra),
        "last_seen": candidate.captured_at,
    }
    # GitHub · HF의 링크는 원문(README · 모델 카드)을 받을 때 적는다. 초록과 HN 글의 링크는
    # 검색 응답에 들어 있다.
    if source == "arxiv":
        values["links"] = _links_json(candidate.summary, source, external_id)
    elif source == "hackernews":
        values["links"] = _links_json(candidate.url, source, external_id)

    item = _find_item(conn, source, external_id)
    created_tech = None
    if item is None:
        cur = conn.execute(
            "INSERT INTO tech (name, canonical_url, first_seen) VALUES (?, ?, ?)",
            (title, official_url(source, external_id), candidate.captured_at),
        )
        created_tech = cur.lastrowid
        values |= {
            "tech_id": created_tech,
            "source": source,
            "published_at": candidate.published_at,
            "first_seen": candidate.captured_at,
        }
        columns = ", ".join(values)
        marks = ", ".join("?" * len(values))
        item_id = conn.execute(
            f"INSERT INTO item ({columns}) VALUES ({marks})", tuple(values.values())
        ).lastrowid
    else:
        item_id = item["id"]
        values["published_at"] = candidate.published_at or item["published_at"]
        changes = ", ".join(f"{column} = ?" for column in values)
        conn.execute(
            f"UPDATE item SET {changes} WHERE id = ?", (*values.values(), item_id)
        )
    save_metrics(conn, item_id, candidate.captured_at, candidate.metrics)
    # arXiv 버전. 적기만 하고 알리지 않는다(§3.1).
    version = getattr(candidate, "version", None)
    if version is not None:
        record_version(
            conn,
            item_id,
            version.tag,
            published_at=version.published_at,
            url=version.url,
            seen_at=candidate.captured_at,
        )
    return item_id, created_tech


def save_metrics(
    conn: sqlite3.Connection, item_id: int, captured_at: str, metrics: dict[str, int]
) -> None:
    """관측한 지표를 적는다. 같은 시각이면 나중 값으로 덮어쓰되, 못 본 값은 지우지 않는다."""
    if not metrics:
        return
    values = [metrics.get(name) for name in _METRICS]
    updates = ", ".join(f"{m} = coalesce(excluded.{m}, {m})" for m in _METRICS)
    conn.execute(
        f"INSERT INTO metric_snapshot (item_id, captured_at, {', '.join(_METRICS)}) "
        f"VALUES (?, ?, {', '.join('?' * len(_METRICS))}) "
        f"ON CONFLICT(item_id, captured_at) DO UPDATE SET {updates}",
        (item_id, captured_at, *values),
    )


def _save_detail(conn: sqlite3.Connection, item, detail: "Detail") -> str | None:
    """원문과 릴리스를 적는다. 새 버전으로 알릴 릴리스면 그 태그를 돌려준다.

    원문이 '없음'이어도 예전에 받은 원문은 지우지 않는다(401 · 403은 잠깐일 수 있다).
    """
    item_id = item["id"]
    if detail.document is not None:
        conn.execute(
            "INSERT INTO document (item_id, kind, body, sha256, fetched_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(item_id) DO UPDATE SET "
            "kind = excluded.kind, body = excluded.body, sha256 = excluded.sha256, "
            "fetched_at = excluded.fetched_at",
            (
                item_id,
                detail.document.kind,
                detail.document.body,
                detail.document.sha256,
                detail.checked_at,
            ),
        )
        conn.execute(
            "UPDATE item SET links = ? WHERE id = ?",
            (
                _links_json(detail.document.body, item["source"], item["external_id"]),
                item_id,
            ),
        )
    is_new = False
    if detail.release is not None:
        is_new = record_version(
            conn,
            item_id,
            detail.release.tag,
            published_at=detail.release.published_at,
            url=detail.release.url,
            seen_at=detail.checked_at,
        )
    conn.execute(
        "UPDATE item SET detail_checked_at = ? WHERE id = ?",
        (detail.checked_at, item_id),
    )
    # 처음 받은 릴리스는 '새 버전'이 아니다(§3.1 "미룬 조회").
    if is_new and item["detail_checked_at"] is not None:
        return detail.release.tag
    return None


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _links_json(text: str | None, source: str, external_id: str) -> str:
    own = official_url(source, external_id)
    return _json([link for link in extract_links(text) if link != own])


# --- 같은 기술 찾기와 합치기(§3.1 "동일 기술", "기술 합치기") -------------------------------


def _item_for_url(conn: sqlite3.Connection, url: str):
    source = _source_of(url)
    prefix = official_url(source, "")
    return _find_item(conn, source, url.removeprefix(prefix))


def _original_text(conn: sqlite3.Connection, item, originals: dict[int, str]):
    if item["source"] == "arxiv":
        return originals.get(item["id"]) or item["summary"]
    row = conn.execute(
        "SELECT body FROM document WHERE item_id = ?", (item["id"],)
    ).fetchone()
    return None if row is None else row["body"]


def _join_same_projects(
    conn: sqlite3.Connection, item_id: int, originals: dict[int, str]
) -> None:
    """서로를 같은 프로젝트의 자료라고 밝힌, 출처가 다른 항목의 기술을 합친다.

    HN 글은 프로젝트의 문서가 아니고 상대가 되돌려 링크할 공식 주소도 없으므로 묶지 않는다.
    """
    item = conn.execute("SELECT * FROM item WHERE id = ?", (item_id,)).fetchone()
    if item["source"] == "hackernews":
        return
    own = official_url(item["source"], item["external_id"])
    for url in sorted(declared_links(_original_text(conn, item, originals))):
        other = _item_for_url(conn, url)
        if other is None or other["source"] == item["source"]:
            continue
        if own in declared_links(_original_text(conn, other, originals)):
            merge_techs(conn, _tech_of(conn, item_id), _tech_of(conn, other["id"]))


def merge_techs(conn: sqlite3.Connection, first: int, second: int) -> int:
    """두 기술을 합치고 남은 ID(작은 쪽)를 돌려준다. 중간에 실패하면 아무것도 바꾸지 않는다.

    외래 키와 `canonical_url`의 유일 조건 때문에 순서를 바꿀 수 없다(§3.1).
    """
    keep, gone = min(first, second), max(first, second)
    if keep == gone:
        return keep
    with _atomic(conn):
        # 1. 큰 ID를 가리키던 것을 작은 ID로 바꾼다.
        conn.execute("UPDATE item SET tech_id = ? WHERE tech_id = ?", (keep, gone))
        conn.execute("UPDATE alert SET tech_id = ? WHERE tech_id = ?", (keep, gone))
        conn.execute("UPDATE tech_alias SET new_id = ? WHERE new_id = ?", (keep, gone))
        # 2. 두 기술의 요약을 지운다. 다음 show에서 다시 만든다.
        conn.execute("DELETE FROM summary WHERE tech_id IN (?, ?)", (keep, gone))
        # 3. 옛 ID로도 찾을 수 있게 한다.
        conn.execute(
            "INSERT INTO tech_alias (old_id, new_id) VALUES (?, ?)", (gone, keep)
        )
        # 4. 큰 ID의 기술을 지운다.
        conn.execute("DELETE FROM tech WHERE id = ?", (gone,))
        # 5. 대표 링크와 이름을 고친다.
        _update_representative(conn, keep)
    return keep


def _update_representative(conn: sqlite3.Connection, tech_id: int) -> None:
    """대표 항목(GitHub > Hugging Face > arXiv > HN)의 주소와 이름을 기술에 적는다.

    같은 출처의 항목이 여럿이면 먼저 저장한 것이 대표다.
    """
    items = conn.execute(
        "SELECT id, source, external_id, title FROM item WHERE tech_id = ?", (tech_id,)
    ).fetchall()
    top = min(items, key=lambda item: (_PRIORITY[item["source"]], item["id"]))
    url, name = official_url(top["source"], top["external_id"]), top["title"]
    conn.execute(
        "UPDATE tech SET canonical_url = ?, name = ? "
        "WHERE id = ? AND (canonical_url <> ? OR name <> ?)",
        (url, name, tech_id, url, name),
    )


def _tech_of(conn: sqlite3.Connection, item_id: int) -> int:
    return conn.execute("SELECT tech_id FROM item WHERE id = ?", (item_id,)).fetchone()[
        "tech_id"
    ]


def _tech_exists(conn: sqlite3.Connection, tech_id: int) -> bool:
    row = conn.execute("SELECT 1 FROM tech WHERE id = ?", (tech_id,)).fetchone()
    return row is not None
