"""arXiv 수집기(A). 협업 문서 §3.1.

- `search()`: 네 분류(cs.AI, cs.CL, cs.LG, cs.CV)의 논문을 제출일 최신순으로 최대 100건 받는다.
  같은 UTC 날짜에 이미 성공했으면 부르지 않는다.

인기 지표와 상세 조회가 없다. DB에 쓰지 않는다. 결과 형식은 `expandra/collect/__init__.py`에 있다.
XML은 믿을 수 없는 입력이므로 `defusedxml`로만 읽는다(§5.1).
"""

import re
from xml.etree.ElementTree import Element, ParseError  # noqa: S405 - 형과 예외만 쓴다

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeET

from expandra.collect import (
    Candidate,
    Release,
    SearchResult,
    find_urls,
    text_value,
    time_value,
)
from expandra.collect.http import (
    RateLimited,
    SourceClient,
    SourceError,
    fixture_name,
)
from expandra.common.limits import MAX_ITEMS
from expandra.common.timeutil import now_utc, parse_utc

SOURCE = "arxiv"
API = "https://export.arxiv.org/api/query"
CATEGORIES = ("cs.AI", "cs.CL", "cs.LG", "cs.CV")

_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"

# 항목의 <id>: `http://arxiv.org/abs/2412.01234v2`, 옛 번호는 `.../abs/cs/0112017v1`
_ENTRY_ID = re.compile(
    r"https?://arxiv\.org/abs/(?P<id>[0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[A-Z]{2})?/[0-9]{7})"
    r"(?P<version>v[1-9][0-9]{0,3})?"
)


def open_client() -> SourceClient:
    """arXiv 클라이언트. 요청 사이를 3초 이상 띄우는 것은 `SourceClient`가 지킨다."""
    return SourceClient(SOURCE)


def fetched_today(last_success_at: str | None) -> bool:
    """마지막 성공이 오늘(UTC 날짜)이면 True."""
    if not last_success_at:
        return False
    last = parse_utc(last_success_at)
    return last is not None and last.date() == parse_utc(now_utc()).date()


def search(client: SourceClient, last_success_at: str | None) -> SearchResult | None:
    """새 논문을 찾는다. 오늘(UTC) 이미 성공했으면 부르지 않고 None(§3.1).

    `last_success_at`은 `source_state.last_success_at`이다. 부르는 쪽이 빠뜨리지 않도록 꼭 받는다.
    """
    if fetched_today(last_success_at):
        return None
    max_items = MAX_ITEMS[SOURCE]
    try:
        response = client.get(
            API,
            params={
                "search_query": " OR ".join(f"cat:{c}" for c in CATEGORIES),
                "sortBy": "submittedDate",
                "sortOrder": "descending",
                "start": 0,
                "max_results": max_items,
            },
            fixture=fixture_name("recent", ext="xml"),
        )
    except RateLimited as exc:
        return SearchResult([], 0, resume_at=exc.resume_at_utc)
    if not response.ok:
        raise SourceError(f"{SOURCE}: HTTP {response.status}")
    items = parse_feed(response.text)
    if not items:
        # arXiv는 가끔 빈 목록을 200으로 준다. 성공으로 적으면 오늘은 다시 부르지 않게 된다.
        raise SourceError(f"{SOURCE}: no papers in response")
    return SearchResult(items[:max_items], 0, succeeded=1)


# --- 응답 읽기 ------------------------------------------------------------------


def parse_feed(text: str) -> list[Candidate]:
    """Atom 응답을 읽는다. 읽지 못한 항목은 건너뛰고, 같은 논문은 먼저 나온 것만 둔다."""
    try:
        root = SafeET.fromstring(text, forbid_dtd=True)
    except (ParseError, DefusedXmlException, ValueError):
        root = None
    if root is None or root.tag != f"{_ATOM}feed":
        raise SourceError(f"{SOURCE}: invalid XML response")
    captured_at = now_utc()
    items: dict[str, Candidate] = {}
    for entry in root.iterfind(f"{_ATOM}entry"):
        item = parse_entry(entry, captured_at)
        if item is not None:
            items.setdefault(item.external_id, item)
    return list(items.values())


def parse_entry(entry: Element, captured_at: str) -> Candidate | None:
    """논문 하나. 번호나 제목이 없으면 None(오류 안내도 이 모양으로 온다)."""
    match = _ENTRY_ID.fullmatch(_text(entry, "id") or "")
    title = _text(entry, "title")
    if match is None or title is None:
        return None
    number = match.group("id")
    version = match.group("version") or "v1"
    categories = [
        term
        for node in entry.iterfind(f"{_ATOM}category")
        if (term := text_value(node.get("term"))) is not None
    ]
    primary = entry.find(f"{_ARXIV}primary_category")
    abstract = _text(entry, "summary")
    published_at = time_value(_text(entry, "published"))
    url = f"https://arxiv.org/abs/{number}"
    return Candidate(
        source=SOURCE,
        external_id=number,
        url=url,
        title=title,
        captured_at=captured_at,
        summary=abstract,
        tags=list(dict.fromkeys(categories)),
        extra={
            "version": version,
            "primary_category": (
                text_value(primary.get("term")) if primary is not None else None
            ),
        },
        published_at=published_at,
        links=find_urls(abstract),
        version=Release(
            tag=version,
            # <updated>는 이 버전을 낸 시각, <published>는 첫 버전을 낸 시각이다.
            published_at=time_value(_text(entry, "updated")) or published_at,
            url=f"{url}{version}",
        ),
    )


def _text(entry: Element, name: str) -> str | None:
    """바로 아래 요소의 글. 앞뒤 공백을 뺀다(줄바꿈은 정제할 때 정리한다)."""
    value = text_value(entry.findtext(f"{_ATOM}{name}"))
    return None if value is None else value.strip()
