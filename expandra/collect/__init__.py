"""수집(A): 출처별 수집기와 HTTP 처리.

수집기(`github.py`, `huggingface.py` 등)가 함께 쓰는 결과 형식과 질의 순환 · 합산 규칙
(협업 문서 §3.1의 "검색 질의")이 여기에 있다.

수집기는 DB를 모른다. 네트워크에서 받은 것을 아래 형식으로 돌려주기만 하고, 부르는 쪽
(`sync`)이 다 받은 뒤 출처 하나를 한 트랜잭션으로 저장한다(§4.1의 4번).

1. DB에서 `search_terms(conn)`과 `source_state.query_offset`을 읽는다(읽고 바로 끝낸다).
2. `search(...)` → `SearchResult`
3. 상세 조회할 항목을 고른다: DB에서 `item.detail_checked_at`이 빈 것을 먼저, 그다음
   2번에서 찾은 것 가운데 DB에 없는 것. 지난 실행에서 실패한 항목이 늘 앞에 오면 새 항목
   차례가 오지 않을 수 있으므로 순서를 섞거나 뒤로 보낸다.
4. `fetch_details(...)` → `DetailResult`
5. `client.next_allowed_at()`을 읽고 클라이언트를 닫는다. 모두 성공했어도 마지막 응답에서 한도를
   다 썼으면 여기에 재개 시각이 있다. 결과의 `resume_at`과 이 값 가운데 늦은 것을
   `source_state.resume_at`에 적는다.
6. `with conn:` 하나로 저장한다.

2번에서 `SourceError`가 나오면 그 출처는 실패한 것이고 아무것도 쓰지 않는다. `error`가 있고
`succeeded`가 0이어도 실패다. 항목은 없고, 같은 질의에서 또 막히지 않게 `next_offset`만 적는다.
한도 초과는 예외로 나오지 않고 결과의 `resume_at`으로 알린다. 2번에서 한도에 걸렸거나 출처가
실패했으면 4번은 하지 않는다(그 출처의 남은 조회를 멈춘다, §3.1). 성공한 질의가 있으면 뒤의 질의가
실패했어도 4번을 한다. 그 질의만의 문제일 수 있기 때문이다. 2번을 4번보다 먼저 해야 한다. 토큰이
잘못되면 검색은 실패하지만, 상세 조회의 401은 '없음'이기 때문이다(§3.1).

arXiv와 Hacker News는 상세 조회가 없고(3번과 4번이 없다) `query_offset`도 쓰지 않는다.
`arxiv.search()`는 `source_state.last_success_at`을 받아, 오늘(UTC) 이미 성공했으면 부르지 않고
None을 돌려준다. 이때는 실패도 새 성공도 아니므로 그 출처의 상태를 고치지 않는다.

이미 저장한 항목의 지표는 `refresh(...)` → `RefreshResult`로 다시 조회한다(§3.1 "지표 기록과
갱신"). 무엇을 몇 건 갱신할지 고르고 저장하는 일은 `monitor/refresh.py`가 한다. arXiv에는 없다.
"""

import hashlib
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from expandra.collect.http import (
    RateLimited,
    Response,
    ResponseTooLarge,
    SourceClient,
    SourceError,
)
from expandra.common.limits import QUERIES_PER_RUN
from expandra.common.timeutil import format_utc, now_utc, parse_utc

log = logging.getLogger(__name__)

# 검색에서 이 상태는 그 질의 하나만의 문제로 보고 건너뛴다(잘못된 용어, 저장본 없음).
_SKIP_QUERY_STATUSES = (400, 404, 422)

# 상세 조회에서 '없음'으로 보는 상태(§3.1의 404 · 401 · 403에, 다시 불러도 같은 410 · 451을 더함).
_ABSENT_STATUSES = (401, 403, 404, 410, 451)

# 상세 조회가 연달아 이만큼 실패하면 출처 장애로 보고 남은 조회를 다음 실행으로 미룬다.
_MAX_DETAIL_FAILURES = 3

# SQLite INTEGER의 최댓값
_MAX_INT = 2**63 - 1


# --- 결과 형식 ------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """찾은 항목 하나. 이름은 `item` 열과 같다(§4.2).

    `title`과 `summary`는 받은 그대로다. 정제(`refine/clean.py`)는 저장할 때 한다.
    `metrics`는 `metric_snapshot`의 열 이름으로, 관측에 성공한 값만 넣는다.
    `links`는 원문(arXiv 초록, HN 글의 링크)에서 찾은 주소 그대로다. `item.links`에는 저장할 때
    `normalize_url()`로 바꾼 공식 링크만 넣는다. README · 모델 카드의 링크는 여기에 없다.
    `version`은 검색 응답에 든 버전(arXiv)이다. GitHub 릴리스는 `Detail.release`에 있다.
    """

    source: str
    external_id: str
    url: str
    title: str
    captured_at: str  # 지표를 관측한 시각
    summary: str | None = None
    tags: list[str] = field(default_factory=list)
    language: str | None = None
    license: str | None = None
    extra: dict = field(default_factory=dict)
    published_at: str | None = None
    metrics: dict[str, int] = field(default_factory=dict)
    links: list[str] = field(default_factory=list)
    version: "Release | None" = None


@dataclass(frozen=True)
class Document:
    """README · 모델 카드 원문. 정제하지 않는다(§4.1의 6번)."""

    kind: str  # 'readme' 또는 'model_card'
    body: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Release:
    """GitHub 최신 릴리스나 arXiv 버전(`item_version` 한 행)."""

    tag: str
    published_at: str | None
    url: str | None


@dataclass(frozen=True)
class Detail:
    """상세 조회 결과. 없는 것은 None이다(실패가 아니다, §3.1).

    `checked_at`이 None이면 일부만 받은 것이다(README는 받고 릴리스는 한도에 걸린 경우). 받은
    원문은 저장하고 `detail_checked_at`은 비워 둔다. 다음 실행에서 이 항목부터 다시 조회한다.
    """

    checked_at: str | None  # item.detail_checked_at
    document: Document | None = None
    release: Release | None = None


@dataclass(frozen=True)
class SearchResult:
    items: list[Candidate]
    next_offset: int  # source_state.query_offset에 적을 값
    resume_at: str | None = None  # 한도 때문에 멈췄으면 재개 시각(실행 상태는 partial)
    # 건너뛰거나 실패한 질의가 있으면 그 이유(sync_run.errors). succeeded가 0이면 출처 실패다.
    error: str | None = None
    succeeded: int = 0  # 성공한 질의 수. 0이면 last_success_at을 고치지 않는다


@dataclass(frozen=True)
class DetailResult:
    """`details`에 없거나 `checked_at`이 None인 항목은 조회를 마치지 못한 것이다.

    그런 항목은 `detail_checked_at`을 비워 둔다.
    """

    details: dict[str, Detail]  # external_id → 결과
    resume_at: str | None = None
    error: str | None = None  # 한도가 아닌 이유로 못 받은 항목이 있으면 마지막 오류
    failed: list[str] = field(default_factory=list)  # 그렇게 실패한 항목


@dataclass(frozen=True)
class Refresh:
    """저장된 항목 하나를 다시 조회한 결과.

    `item`은 새로 관측한 값이다. GitHub는 최신 릴리스를 확인했으면 `detail`도 있다(원문은 없다).
    둘 다 없으면 더는 수집할 수 없는 항목이다(`gone`): 지워짐, 비공개로 바뀜, 보관됨, 숨겨진 글.
    실패가 아니며, 새로 저장할 것도 없다.

    `item.external_id`는 출처가 알려 준 지금 이름이다. 이름이 바뀐 저장소나 모델이면 물어본
    이름과 다르다.
    """

    item: Candidate | None = None
    detail: Detail | None = None

    @property
    def gone(self) -> bool:
        return self.item is None and self.detail is None


@dataclass(frozen=True)
class RefreshResult:
    """`DetailResult`와 같은 규칙이다. 지표는 받고 릴리스 조회에 실패한 저장소는 `refreshed`와
    `failed` 양쪽에 있다."""

    refreshed: dict[str, Refresh]  # 물어본 external_id → 결과
    resume_at: str | None = None
    error: str | None = None
    failed: list[str] = field(default_factory=list)


# --- 질의 순환과 합산(§3.1) --------------------------------------------------------


@dataclass(frozen=True)
class Query:
    """검색 질의 하나. 받을 개수는 `run_search()`가 `limit_param`에 넣는다."""

    url: str
    params: dict
    limit_param: str
    fixture: str
    bucket: str
    headers: dict[str, str] | None = None


def rotate(queries: list, offset: int) -> list:
    """`offset`부터 이번 실행에 쓸 질의를 최대 `QUERIES_PER_RUN`개 고른다."""
    count = min(QUERIES_PER_RUN, len(queries))
    return [queries[(offset + i) % len(queries)] for i in range(count)]


def interleave(groups: list[list[Candidate]], max_items: int) -> list[Candidate]:
    """질의 순서대로 번갈아 담으며 중복을 빼고 `max_items`에서 자른다."""
    merged: dict[str, Candidate] = {}
    for rank in range(max((len(g) for g in groups), default=0)):
        for group in groups:
            if rank < len(group):
                item = group[rank]
                merged.setdefault(item.external_id.lower(), item)
                if len(merged) >= max_items:
                    return list(merged.values())
    return list(merged.values())


def run_search(
    client: SourceClient,
    queries: list[Query],
    *,
    offset: int,
    max_items: int,
    parse: Callable[[Response], list[Candidate]],
) -> SearchResult:
    """질의를 돌려 쓰고 결과를 합친다.

    한도에 걸리면 그때까지 받은 것을 돌려주고, 다음 실행은 못 한 질의부터 이어서 한다.

    질의 하나가 실패하면(재시도한 뒤에도 5xx · 연결 오류, 읽을 수 없는 응답) 거기서 멈춘다.
    출처 장애라면 남은 질의도 하나에 7초씩 기다린 뒤 실패하기 때문이다. 받은 것은 돌려주고,
    다음 실행은 실패한 질의의 다음부터 한다. 질의를 모두 건너뛰거나 첫 질의가 실패해도 예외를
    던지지 않는다. 던지면 `next_offset`을 적지 못해 다음 실행도 같은 질의에서 막힌다.

    401 · 403처럼 질의가 아니라 출처 전체의 문제인 응답은 SourceError다.
    """
    if not queries:
        log.warning("%s: 보낼 검색 질의가 없습니다.", client.source)
        return SearchResult([], 0)
    picked = rotate(queries, offset)
    per_query = math.ceil(max_items / len(picked))
    groups: list[list[Candidate]] = []
    done = 0
    resume_at = None
    skipped: list[int] = []
    failure = None
    for query in picked:
        try:
            response = client.get(
                query.url,
                params={**query.params, query.limit_param: per_query},
                headers=query.headers,
                fixture=query.fixture,
                bucket=query.bucket,
            )
        except RateLimited as exc:
            resume_at = exc.resume_at_utc
            break
        except SourceError as exc:
            done += 1
            failure = str(exc)
            break
        done += 1
        if response.status in _SKIP_QUERY_STATUSES:
            skipped.append(response.status)
            log.warning(
                "%s: 질의 하나를 건너뜁니다(HTTP %d).", client.source, response.status
            )
            continue
        if not response.ok:
            raise SourceError(f"{client.source}: HTTP {response.status}")
        try:
            groups.append(parse(response)[:per_query])
        except SourceError as exc:
            failure = str(exc)
            break
    problems = []
    if skipped:
        problems.append(
            f"{client.source}: {len(skipped)} of {done} queries skipped "
            f"(HTTP {skipped[-1]})"
        )
    if failure is not None:
        log.warning(
            "%s: 질의 하나가 실패해 검색을 멈춥니다: %s", client.source, failure
        )
        problems.append(failure)
    return SearchResult(
        items=interleave(groups, max_items),
        next_offset=(offset + done) % len(queries),
        resume_at=resume_at,
        error="; ".join(problems) or None,
        succeeded=len(groups),
    )


# --- 상세 조회(§3.1) --------------------------------------------------------------


class DetailInterrupted(SourceError):
    """상세 조회 도중 멈췄지만 먼저 받은 것이 있다. `run_details()`가 받아 처리한다."""

    def __init__(self, received: "Detail | Refresh", cause: SourceError) -> None:
        super().__init__(str(cause))
        self.received = received
        self.cause = cause


def run_details(
    source: str, external_ids: list[str], fetch_one: "Callable[[str], Detail | Refresh]"
) -> DetailResult:
    """항목마다 `fetch_one`을 부른다. 한도에 걸리면 멈추고 남은 것은 다음 실행으로 미룬다.

    항목 하나의 실패로 이미 받은 것을 버리지 않는다. 연달아 실패하면 장애로 보고 멈춘다.
    한 항목 안에서 먼저 받은 원문도 남긴다(`DetailInterrupted`).
    """
    details: dict[str, Detail] = {}
    error = None
    failed: list[str] = []
    in_a_row = 0
    for external_id in external_ids:
        try:
            details[external_id] = fetch_one(external_id)
            in_a_row = 0
            continue
        except DetailInterrupted as exc:
            details[external_id] = exc.received
            problem = exc.cause
        except SourceError as exc:
            problem = exc
        if isinstance(problem, RateLimited):
            return DetailResult(details, problem.resume_at_utc, error, failed)
        error = str(problem)
        failed.append(external_id)
        in_a_row += 1
        log.warning("상세 조회를 마치지 못했습니다: %s", error)
        if in_a_row >= _MAX_DETAIL_FAILURES:
            log.warning("%s: 남은 상세 조회를 다음 실행으로 미룹니다.", source)
            break
    return DetailResult(details, None, error, failed)


def run_refresh(
    source: str, external_ids: list[str], fetch_one: Callable[[str], Refresh]
) -> RefreshResult:
    """저장된 항목을 하나씩 다시 조회한다. 멈추고 남기는 규칙은 `run_details()` 그대로다."""
    result = run_details(source, external_ids, fetch_one)
    return RefreshResult(result.details, result.resume_at, result.error, result.failed)


def present(response: Response) -> bool:
    """상세 조회 응답에 내용이 있으면 True, '없음'이면 False. 그 밖의 상태는 실패다."""
    if response.ok:
        return True
    if response.status in _ABSENT_STATUSES:
        return False
    raise SourceError(f"{response.source}: HTTP {response.status}")


def fetch_document(
    client: SourceClient, kind: str, url: str, **request
) -> Document | None:
    """README · 모델 카드 원문. 없으면 None.

    상한보다 큰 문서도 None이다. 다시 불러도 같으므로 실패로 두면 매번 다시 조회하게 된다.
    """
    try:
        response = client.get(url, **request)
    except ResponseTooLarge:
        log.warning("%s: 너무 큰 문서를 저장하지 않습니다.", client.source)
        return None
    return Document(kind, response.text) if present(response) else None


# --- 응답 값 읽기 -----------------------------------------------------------------
# 형식이 다른 값은 없는 것으로 본다. 응답 하나가 이상해도 나머지를 버리지 않기 위해서다.


def text_value(value) -> str | None:
    """빈 문자열이 아닌 문자열이면 그대로, 아니면 None. UTF-8로 쓸 수 없는 문자는 `?`로 바꾼다."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value.encode("utf-8", "replace").decode("utf-8")


# 글 속의 주소. LaTeX의 `\url{...}`, 괄호, 따옴표에서 끊는다. 초록에는 `github.com/...`처럼
# `https://` 없이 적은 주소도 많아 공식 사이트 세 곳은 그것도 찾는다.
_END = r"""[^\s<>"'`{}|\\^\[\]]+"""
_URL = re.compile(
    rf"https?://{_END}"
    rf"|(?<![\w./@-])(?:www\.)?(?:github\.com|huggingface\.co|arxiv\.org)/{_END}",
    re.IGNORECASE,
)
_LATEX_ESCAPE = re.compile(r"\\([_%#&~])")


def find_urls(text: str | None) -> list[str]:
    """글에서 주소를 나온 순서대로 찾는다. 중복은 빼고, 모두 http · https로 시작한다."""
    if not text:
        return []
    urls: dict[str, None] = {}
    for url in _URL.findall(_LATEX_ESCAPE.sub(r"\1", text)):
        url = url.rstrip(".,;:!?)*$")  # 문장 부호와 닫는 괄호가 끝에 붙어 온다
        if not url.lower().startswith(("http://", "https://")):
            url = f"https://{url}"
        if not url.endswith("//"):
            urls[url] = None
    return list(urls)


def int_value(value) -> int | None:
    """0 이상의 정수(SQLite에 들어가는 크기)만."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= _MAX_INT else None


def time_value(value) -> str | None:
    """출처의 시각 문자열을 DB 형식(UTC)으로 바꾼다."""
    # 긴 값은 시각이 아니다. `parse_utc()`가 틀린 값을 로그에 그대로 남기므로 넘기지 않는다.
    if not isinstance(value, str) or len(value) > 64:
        return None
    parsed = parse_utc(value)
    return None if parsed is None else format_utc(parsed)


def text_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for text in map(text_value, value) if text is not None]


def metric_values(**values) -> dict[str, int]:
    """관측에 성공한 지표만 남긴다(§3.1)."""
    parsed = {name: int_value(value) for name, value in values.items()}
    return {name: value for name, value in parsed.items() if value is not None}


def parse_items(source: str, rows, parse_one: Callable) -> list[Candidate]:
    """검색 응답의 항목 목록을 읽는다. 읽지 못한 항목은 건너뛰고 몇 개인지 남긴다."""
    if not isinstance(rows, list):
        raise SourceError(f"{source}: unexpected response format")
    captured_at = now_utc()
    items = [
        item
        for item in (
            parse_one(row, captured_at) if isinstance(row, dict) else None
            for row in rows
        )
        if item is not None
    ]
    if len(items) < len(rows):
        log.info("%s: 항목 %d개를 건너뜁니다.", source, len(rows) - len(items))
    return items
