"""Hacker News 수집기(A). 협업 문서 §3.1.

- `search()`: 공식 API의 top · best · new 목록을 이 순서로 합쳐 중복을 빼고, 앞에서부터 최대
  200개 글을 열어 AI 관련 글만 최대 50건 남긴다.
- `refresh()`: 이미 저장한 글의 점수와 댓글 수를 다시 조회한다.

상세 조회가 없다. DB에 쓰지 않는다. 결과 형식은 `expandra/collect/__init__.py`에 있다.
"""

import logging
import re
from datetime import UTC, datetime
from functools import lru_cache
from urllib.parse import urlsplit

from expandra.collect import (
    Candidate,
    Refresh,
    RefreshResult,
    SearchResult,
    metric_values,
    run_refresh,
    text_value,
)
from expandra.collect.http import (
    RateLimited,
    SourceClient,
    SourceError,
    fixture_name,
)
from expandra.common.limits import HN_SCAN_MAX, MAX_ITEMS
from expandra.common.timeutil import format_utc, now_utc

log = logging.getLogger(__name__)

SOURCE = "hackernews"
API = "https://hacker-news.firebaseio.com/v0"
LISTS = ("topstories", "beststories", "newstories")

# 링크가 이 사이트면 제목과 관계없이 AI 관련 글로 본다(§3.1).
RELATED_HOSTS = frozenset({"github.com", "huggingface.co", "arxiv.org"})

# 주소와 저장본 이름에 들어가므로 저장된 글 번호를 검사한다.
_STORY_ID = re.compile(r"[1-9][0-9]{0,18}")

# 글이 연달아 3번, 또는 모두 합쳐 10번 실패하면 출처 장애로 보고 멈춘다. 실패 하나마다 다시
# 시도하느라 7초를 기다리므로, 띄엄띄엄 실패해도 끝없이 이어 가지 않는다.
_MAX_FAILURES_IN_A_ROW = 3
_MAX_FAILURES = 10


def open_client() -> SourceClient:
    """Hacker News 클라이언트. 인증하지 않는다."""
    return SourceClient(SOURCE)


def item_url(story_id: str) -> str:
    """HN 글의 주소. HN 글만 있는 기술의 대표 링크다(§3.1)."""
    return f"https://news.ycombinator.com/item?id={story_id}"


# --- 검색 ---------------------------------------------------------------------


def search(
    client: SourceClient,
    terms: dict[str, list[str]],
    *,
    scan_max: int = HN_SCAN_MAX,
) -> SearchResult:
    """AI 관련 글을 찾는다. `terms`는 `search_terms(conn)`의 결과다. 검색어는 밖으로 보내지 않는다.

    `scan_max`는 열어 볼 글 수다. 실제 API를 조금만 불러 확인할 때 줄인다.
    글을 하나도 읽지 못했으면 SourceError다. 성공으로 적히지 않게 하기 위해서다.
    """
    keywords = [k for k in terms.get("keywords", []) if isinstance(k, str)]
    max_items = MAX_ITEMS[SOURCE]
    items: list[Candidate] = []
    opened = failures = in_a_row = 0
    error = None
    try:
        story_ids, list_error = _story_ids(client, scan_max)
        for story_id in story_ids:
            try:
                story = _fetch_story(client, story_id)
            except RateLimited:
                raise
            except SourceError as exc:
                error = str(exc)
                failures += 1
                in_a_row += 1
                log.warning("Hacker News 글을 받지 못했습니다: %s", error)
                if in_a_row >= _MAX_FAILURES_IN_A_ROW or failures >= _MAX_FAILURES:
                    break
                continue
            in_a_row = 0
            if story is None:
                continue
            opened += 1
            item = parse_story(story, story_id, now_utc())
            if item is not None and is_related(item, keywords):
                items.append(item)
                if len(items) >= max_items:
                    break
    except RateLimited as exc:
        return SearchResult(items, 0, exc.resume_at_utc, error, succeeded=opened)
    if not opened:
        raise SourceError(error or f"{SOURCE}: no readable stories")
    if failures:
        error = f"{SOURCE}: {failures} stories failed ({error})"
    error = error or list_error
    return SearchResult(items, 0, error=error, succeeded=opened)


def _story_ids(client: SourceClient, limit: int) -> tuple[list[int], str | None]:
    """세 목록을 순서대로 합쳐 앞에서부터 `limit`개와, 받지 못한 목록이 있으면 그 오류.

    이미 다 찼으면 뒤 목록은 부르지 않는다. 뒤 목록이 실패해도 앞에서 받은 것은 쓴다.
    """
    merged: dict[int, None] = {}
    error = None
    for name in LISTS:
        if len(merged) >= limit:
            break
        try:
            ids = _fetch_list(client, name)
        except RateLimited:
            raise
        except SourceError as exc:
            error = str(exc)
            log.warning("Hacker News 목록 하나를 받지 못했습니다: %s", error)
            continue
        merged.update(dict.fromkeys(i for i in ids if type(i) is int and i > 0))
    if not merged:
        raise SourceError(error or f"{SOURCE}: no stories in response")
    return list(merged)[:limit], error


def _fetch_list(client: SourceClient, name: str) -> list:
    response = client.get(f"{API}/{name}.json", fixture=fixture_name(name, ext="json"))
    if not response.ok:
        raise SourceError(f"{SOURCE}: HTTP {response.status}")
    ids = response.json()
    if not isinstance(ids, list):
        raise SourceError(f"{SOURCE}: unexpected response format")
    return ids


def _fetch_story(client: SourceClient, story_id: int) -> dict | None:
    """글 하나. 없는 글이면 None(API는 200과 `null`을 준다).

    404는 없는 글이 아니라 실패다. 오프라인 모드에서는 저장본이 빠졌다는 뜻이다.
    """
    response = client.get(
        f"{API}/item/{story_id}.json",
        fixture=fixture_name("item", str(story_id), ext="json"),
    )
    if not response.ok:
        raise SourceError(f"{SOURCE}: HTTP {response.status}")
    data = response.json()
    if data is not None and not isinstance(data, dict):
        raise SourceError(f"{SOURCE}: unexpected response format")
    return data


# --- 지표 갱신 ------------------------------------------------------------------


def refresh(client: SourceClient, external_ids: list[str]) -> RefreshResult:
    """저장된 글의 점수와 댓글 수를 다시 조회한다(§3.1 "지표 기록과 갱신").

    지워지거나 숨겨진 글은 새로 저장할 것이 없다(`Refresh.gone`).
    """
    return run_refresh(SOURCE, external_ids, lambda name: _refresh_one(client, name))


def _refresh_one(client: SourceClient, external_id: str) -> Refresh:
    if not _STORY_ID.fullmatch(external_id):
        raise SourceError(f"{SOURCE}: bad story id")
    story_id = int(external_id)
    return Refresh(parse_story(_fetch_story(client, story_id), story_id, now_utc()))


# --- 응답 읽기 ------------------------------------------------------------------


def parse_story(
    story: dict | None, story_id: int, captured_at: str
) -> Candidate | None:
    """글 하나를 읽는다. 삭제됐거나 숨겨진 글, 글이 아닌 것(댓글 · 채용 · 투표)이면 None."""
    if (
        story is None
        or story.get("type") != "story"
        or story.get("deleted")
        or story.get("dead")
    ):
        return None
    title = text_value(story.get("title"))
    if title is None:
        return None
    external_id = str(story_id)
    link = _web_url(story.get("url"))
    return Candidate(
        source=SOURCE,
        external_id=external_id,
        # 글이 가리키는 링크. Ask HN처럼 링크가 없으면 HN 글 주소.
        url=link or item_url(external_id),
        title=title,
        captured_at=captured_at,
        published_at=_posted_at(story.get("time")),
        metrics=metric_values(
            points=story.get("score"), comments=story.get("descendants")
        ),
        links=[link] if link else [],
    )


def _web_url(value) -> str | None:
    """http · https 주소만(§4.2). 그 밖은 None.

    역슬래시나 사용자 정보가 든 주소는 보이는 사이트와 실제로 열리는 사이트가 다를 수 있어 버린다.
    """
    url = (text_value(value) or "").strip()
    if not _host(url) or "\\" in url or "@" in urlsplit(url).netloc:
        return None
    return url


def _host(url: str) -> str:
    """http · https 주소의 호스트. `www.`는 뺀다. 아니면 빈 문자열."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host.removeprefix("www.") if parts.scheme in ("http", "https") else ""


def _posted_at(value) -> str | None:
    """작성 시각(유닉스 초)을 DB 형식으로 바꾼다(§4.1의 5번)."""
    if type(value) is not int or value <= 0:
        return None
    try:
        return format_utc(datetime.fromtimestamp(value, UTC))
    except (OverflowError, OSError, ValueError):
        return None


# --- AI 관련성(§3.1) -------------------------------------------------------------


def is_related(item: Candidate, keywords: list[str]) -> bool:
    """제목에 키워드가 있거나 링크가 정해 둔 세 사이트면 True."""
    if any(_host(link) in RELATED_HOSTS for link in item.links):
        return True
    title = _normalize(item.title)
    return any(
        pattern.search(title)
        for pattern in map(_keyword_pattern, keywords)
        if pattern is not None
    )


def _normalize(text: str) -> str:
    """대소문자, 하이픈, 공백 차이를 없앤다(`multi-agent` = `Multi Agent`)."""
    return " ".join(text.casefold().replace("-", " ").split())


@lru_cache(maxsize=512)
def _keyword_pattern(keyword: str) -> re.Pattern[str] | None:
    """단어 단위로 찾는다. 마지막 단어는 복수형도 맞는다(`LLMs`는 `llm`, `storage`는 `rag` 아님).

    B의 분야 판정(`data/matching.py`)과 같은 규칙이다. 그 파일이 main에 들어오면 하나로 합친다.
    """
    term = _normalize(keyword)
    if not term:
        return None
    variants = [term]
    last = term.split()[-1]
    if last.isascii() and last.isalpha() and len(last) > 1:
        if last.endswith("y") and last[-2] not in "aeiou":
            variants.append(term[:-1] + "ies")
        elif last.endswith(("ch", "sh", "ss", "x", "z")):
            variants.append(term + "es")
        elif not last.endswith("s"):
            variants.append(term + "s")
    return re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, variants))})(?!\w)")
