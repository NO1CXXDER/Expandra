"""GitHub 수집기(A). 협업 문서 §3.1.

- `search()`: 검색 용어마다 질의 하나를 만들어 최근 90일 안에 생긴 저장소를 Stars 순으로 찾는다.
  질의는 Topic과 키워드를 번갈아 놓는다.
- `fetch_details()`: 저장소의 README 원문과 최신 릴리스를 받는다. 이번 검색에서 공개로 확인하지
  못한 저장소는 저장소 정보부터 조회해 지금도 수집 대상인지 본다.
- `refresh()`: 이미 저장한 저장소의 지표와 최신 릴리스를 다시 조회한다.

DB에 쓰지 않는다. 부르는 순서와 결과 형식은 `expandra/collect/__init__.py`에 있다.
"""

import logging
import re
from collections.abc import Collection
from datetime import timedelta
from itertools import chain, zip_longest

from expandra.collect import (
    Candidate,
    Detail,
    DetailInterrupted,
    DetailResult,
    Query,
    Refresh,
    RefreshResult,
    Release,
    SearchResult,
    fetch_document,
    metric_values,
    parse_items,
    present,
    run_details,
    run_refresh,
    run_search,
    text_list,
    text_value,
    time_value,
)
from expandra.collect.http import (
    Response,
    SourceClient,
    SourceError,
    fixture_name,
    github_token,
    safe_query,
)
from expandra.common.limits import GITHUB_CREATED_DAYS, MAX_ITEMS
from expandra.common.timeutil import now_utc, parse_utc

log = logging.getLogger(__name__)

SOURCE = "github"
API = "https://api.github.com"
_VERSION = {"X-GitHub-Api-Version": "2022-11-28"}
_JSON = {"Accept": "application/vnd.github+json", **_VERSION}
_RAW = {"Accept": "application/vnd.github.raw+json", **_VERSION}

# GitHub Topic에 쓸 수 있는 글자. 공백이 들면 `topic:` 뒤의 첫 단어만 Topic이 되어 질의가 달라진다.
_TOPIC = re.compile(r"[a-z0-9][a-z0-9-]*")
# 주소와 저장본 이름에 들어가므로 응답의 저장소 이름을 검사한다.
_FULL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*/(?!\.{1,2}$)[A-Za-z0-9._-]+")


def open_client() -> SourceClient:
    """GitHub 클라이언트. 토큰은 환경 변수에 있을 때만 쓴다(§3.1)."""
    return SourceClient(SOURCE, token=github_token())


# --- 검색 ---------------------------------------------------------------------


def build_queries(terms: dict[str, list[str]]) -> list[Query]:
    """용어마다 질의 하나(§3.1). 안전 검사를 통과하지 못한 용어는 뺀다.

    Topic 질의와 키워드 질의를 하나씩 번갈아 놓는다(Topic이 먼저). 한쪽이 끝나면 남은 쪽을
    잇는다. 한 실행에 질의를 5개만 쓰므로, `search_terms()`가 앞에 둔 용어(프로필의 Topic과
    키워드)가 첫 실행부터 함께 검색되게 하기 위해서다.
    """
    since = parse_utc(now_utc()) - timedelta(days=GITHUB_CREATED_DAYS)
    # is:public: 토큰에 비공개 저장소 권한이 있어도 공개 저장소만 찾는다(기획서 §6.1).
    common = f"is:public fork:false archived:false created:>={since:%Y-%m-%d}"
    topics, keywords = [], []
    for term in terms.get("github_topics", []):
        topic = safe_query(term)
        if topic is None:
            continue
        if not _TOPIC.fullmatch(topic):
            log.warning("GitHub Topic으로 쓸 수 없는 용어를 건너뜁니다.")
            continue
        topics.append(_query("topic", topic, f"topic:{topic} {common}"))
    for term in terms.get("keywords", []):
        keyword = safe_query(term)
        if keyword is None:
            continue
        keywords.append(
            _query("keyword", keyword, f'"{keyword}" in:name,description {common}')
        )
    # 거절된 용어를 뺀 뒤에 번갈아 놓는다. 빈자리 때문에 순서가 밀리지 않는다.
    pairs = chain.from_iterable(zip_longest(topics, keywords))
    return [query for query in pairs if query is not None]


def _query(kind: str, term: str, q: str) -> Query:
    return Query(
        url=f"{API}/search/repositories",
        params={"q": q, "sort": "stars", "order": "desc"},
        limit_param="per_page",
        # 저장본 이름에는 날짜를 넣지 않는다. 시각을 바꿔도 같은 저장본을 읽기 위해서다.
        fixture=fixture_name("search", kind, term, ext="json"),
        bucket="search",
        headers=_JSON,
    )


def search(
    client: SourceClient, terms: dict[str, list[str]], query_offset: int
) -> SearchResult:
    """새 후보를 찾는다. `terms`는 `search_terms(conn)`의 결과다."""
    return run_search(
        client,
        build_queries(terms),
        offset=query_offset,
        max_items=MAX_ITEMS[SOURCE],
        parse=_parse_page,
    )


def _parse_page(response: Response) -> list[Candidate]:
    data = response.json()
    rows = data.get("items") if isinstance(data, dict) else None
    return parse_items(SOURCE, rows, parse_repo)


def is_public(repo: dict) -> bool:
    """공개 저장소라고 확인되면 True. 공개 여부를 알 수 없으면 공개가 아닌 것으로 본다."""
    return repo.get("private") is False and repo.get("visibility") in (None, "public")


def parse_repo(repo: dict, captured_at: str) -> Candidate | None:
    """저장소 정보 하나를 읽는다. 이름이 이상하거나, 공개가 아니거나, fork · 보관 저장소면
    None(§5.1)."""
    full_name = repo.get("full_name")
    if not isinstance(full_name, str) or not _FULL_NAME.fullmatch(full_name):
        return None
    if not is_public(repo):
        return None
    fork, archived = bool(repo.get("fork")), bool(repo.get("archived"))
    if fork or archived:
        return None
    owner, name = full_name.split("/")
    homepage = (text_value(repo.get("homepage")) or "").strip()
    if not homepage.lower().startswith(("http://", "https://")):
        homepage = None
    license_info = repo.get("license")
    return Candidate(
        source=SOURCE,
        external_id=full_name,
        url=f"https://github.com/{full_name}",
        title=name,
        captured_at=captured_at,
        summary=text_value(repo.get("description")),
        tags=text_list(repo.get("topics")),
        language=text_value(repo.get("language")),
        license=(
            text_value(license_info.get("spdx_id"))
            if isinstance(license_info, dict)
            else None
        ),
        extra={
            "owner": owner,
            "homepage": homepage,
            "fork": fork,
            "archived": archived,
        },
        published_at=time_value(repo.get("created_at")),
        metrics=metric_values(
            stars=repo.get("stargazers_count"), forks=repo.get("forks_count")
        ),
    )


# --- 상세 조회 ------------------------------------------------------------------


def fetch_details(
    client: SourceClient,
    external_ids: list[str],
    *,
    confirmed: Collection[str] = (),
) -> DetailResult:
    """README와 최신 릴리스를 받는다. README나 릴리스가 없으면(404 · 401 · 403) None으로 남긴다.

    `confirmed`: 이번 실행의 검색에 나온 저장소. 공개이고 fork · 보관이 아님을 방금 확인했다.
    여기에 없는 저장소(지난 실행에서 미룬 것)는 저장소 정보를 먼저 조회해, 지금도 수집 대상일
    때만 README와 릴리스를 요청한다(기획서 §6.1). 토큰에 읽기 권한이 있으면 그 사이 비공개로
    바뀐 저장소의 README도 200으로 오기 때문이다.
    """
    # GitHub는 저장소 이름의 대소문자를 가리지 않는다.
    seen = {name.lower() for name in confirmed}
    return run_details(
        SOURCE,
        external_ids,
        lambda name: _fetch_detail(client, name, confirmed=name.lower() in seen),
    )


def _fetch_detail(client: SourceClient, full_name: str, *, confirmed: bool) -> Detail:
    if not _FULL_NAME.fullmatch(full_name):
        raise SourceError(f"{SOURCE}: bad repository name")
    if not confirmed and fetch_repo(client, full_name) is None:
        # 지워졌거나 수집 대상에서 빠졌다. README와 릴리스를 요청하지 않는다. 다시 묻지 않게
        # 조회는 마친 것으로 적고, 저장해 둔 원문은 그대로 둔다(None은 지우라는 뜻이 아니다).
        # README가 404인 저장소를 조회를 마친 것으로 보는 것과 같은 규칙이다(§3.1).
        log.info("%s: 수집 대상이 아닌 저장소의 상세 조회를 건너뜁니다.", SOURCE)
        return Detail(checked_at=now_utc())
    document = fetch_document(
        client,
        "readme",
        f"{API}/repos/{full_name}/readme",
        headers=_RAW,
        fixture=fixture_name("readme", full_name, ext="md"),
        doc_fixture=fixture_name("gh", full_name, ext="md"),
        bucket="core",
    )
    try:
        release = fetch_latest_release(client, full_name)
    except SourceError as exc:  # 한도 초과(RateLimited) 포함
        if document is None:
            raise
        # README는 이미 받았으므로 남긴다. 릴리스를 못 봤으니 조회 시각은 비워 둔다(§3.1).
        raise DetailInterrupted(Detail(None, document=document), exc) from None
    return Detail(document=document, release=release, checked_at=now_utc())


def fetch_repo(client: SourceClient, full_name: str) -> Candidate | None:
    """저장소 정보를 조회한다. 지금은 수집 대상이 아니면 None.

    None인 경우: 지워졌거나 접근이 막혔다(404 · 403 · 410 · 451), 비공개로 바뀌었다, fork나
    보관 저장소가 됐다, 공개 여부를 알 수 없다. 토큰에 권한이 없으면 GitHub는 지워진 저장소와
    비공개 저장소를 구분해 주지 않는다.
    확인하지 못했으면(한도, 5xx, 읽을 수 없는 응답) 오류를 던진다. None으로 넘기지 않는다.
    """
    # 이름을 바꾸거나 옮긴 저장소는 301이 오고, 클라이언트가 같은 호스트 안에서 따라간다.
    response = client.get(
        f"{API}/repos/{full_name}",
        headers=_JSON,
        fixture=fixture_name("repo", full_name, ext="json"),
        bucket="core",
    )
    if response.status == 401:  # 저장소가 아니라 토큰의 문제다
        raise SourceError(f"{SOURCE}: HTTP 401")
    if not present(response):
        return None
    data = response.json()
    if not isinstance(data, dict) or not isinstance(data.get("full_name"), str):
        raise SourceError(f"{SOURCE}: unexpected response format")
    # 토큰에 권한이 있으면 비공개 저장소도 200으로 온다. parse_repo()가 is_public()을 확인한다.
    return parse_repo(data, now_utc())


def fetch_latest_release(client: SourceClient, full_name: str) -> Release | None:
    response = client.get(
        f"{API}/repos/{full_name}/releases/latest",
        headers=_JSON,
        fixture=fixture_name("release", full_name, ext="json"),
        bucket="core",
    )
    if not present(response):
        return None
    data = response.json()
    tag = text_value(data.get("tag_name")) if isinstance(data, dict) else None
    if tag is None:
        raise SourceError(f"{SOURCE}: unexpected response format")
    url = text_value(data.get("html_url"))
    if url and not url.startswith("https://github.com/"):
        url = None
    return Release(tag=tag, published_at=time_value(data.get("published_at")), url=url)


# --- 지표 갱신 ------------------------------------------------------------------


def refresh(
    client: SourceClient,
    external_ids: list[str],
    *,
    release_only: Collection[str] = (),
) -> RefreshResult:
    """저장된 저장소의 지표와 최신 릴리스를 다시 조회한다(§3.1 "지표 기록과 갱신").

    `release_only`: 이번 실행의 검색에서 이미 본 저장소. 지표와 공개 여부를 방금 확인했으므로
    릴리스만 조회한다.
    """
    return run_refresh(
        SOURCE,
        external_ids,
        lambda name: _refresh_one(client, name, release_only=name in release_only),
    )


def _refresh_one(
    client: SourceClient, full_name: str, *, release_only: bool
) -> Refresh:
    if not _FULL_NAME.fullmatch(full_name):
        raise SourceError(f"{SOURCE}: bad repository name")
    if release_only:
        release = fetch_latest_release(client, full_name)
        return Refresh(detail=Detail(now_utc(), release=release))
    # 이름을 바꾸거나 옮긴 저장소는 응답의 full_name이 새 이름이다.
    item = fetch_repo(client, full_name)
    if item is None:
        return (
            Refresh()
        )  # 지워졌거나 수집 대상에서 빠졌다. 릴리스를 포함해 더 읽지 않는다
    try:
        release = fetch_latest_release(client, item.external_id)
    except SourceError as exc:  # 한도 초과(RateLimited) 포함. 받은 지표는 남긴다
        raise DetailInterrupted(Refresh(item), exc) from None
    return Refresh(item, Detail(now_utc(), release=release))
