"""Hugging Face 수집기(A). 협업 문서 §3.1.

- `search()`: 새로 생긴 모델, 좋아요가 많은 모델, `hf_tasks`의 작업별 인기 모델을 찾는다.
- `fetch_details()`: 모델 카드 원문을 받는다. 공개 제한 모델은 401이 오고 '없음'이다.
- `refresh()`: 이미 저장한 모델의 지표를 다시 조회한다.

DB에 쓰지 않는다. 부르는 순서와 결과 형식은 `expandra/collect/__init__.py`에 있다.
"""

import logging
import re
from collections.abc import Collection

from expandra.collect import (
    Candidate,
    Detail,
    DetailResult,
    Query,
    Refresh,
    RefreshResult,
    SearchResult,
    fetch_document,
    int_value,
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
    SourceClient,
    SourceError,
    fixture_name,
    safe_query,
)
from expandra.common.limits import MAX_ITEMS
from expandra.common.timeutil import now_utc

log = logging.getLogger(__name__)

SOURCE = "huggingface"
SITE = "https://huggingface.co"

# `expand[]`를 쓰면 지정한 필드만 온다. 쓰는 것을 모두 적는다(§3.1).
EXPAND = (
    "downloads",
    "downloadsAllTime",
    "likes",
    "tags",
    "pipeline_tag",
    "createdAt",
    "cardData",
    "gated",
    "safetensors",
)

# 작업 이름(`text-generation` 등)에 쓰는 글자
_TASK = re.compile(r"[a-z0-9][a-z0-9-]*")
# 주소와 저장본 이름에 들어가므로 응답의 모델 id를 검사한다. 늘 `소유자/모델`이다.
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9_][A-Za-z0-9._-]*")


def open_client() -> SourceClient:
    """Hugging Face 클라이언트. 인증하지 않는다."""
    return SourceClient(SOURCE)


# --- 검색 ---------------------------------------------------------------------


def build_queries(terms: dict[str, list[str]]) -> list[Query]:
    """신규, 인기, 그리고 작업마다 질의 하나(§3.1). 작업 이름도 안전 검사를 거친다."""
    queries = [
        _query("new", {"sort": "createdAt"}),
        _query("likes", {"sort": "likes"}),
    ]
    for term in terms.get("hf_tasks", []):
        task = safe_query(term)
        if task is None:
            continue
        if not _TASK.fullmatch(task):
            log.warning("Hugging Face 작업 이름으로 쓸 수 없는 용어를 건너뜁니다.")
            continue
        queries.append(_query(f"task__{task}", {"pipeline_tag": task, "sort": "likes"}))
    return queries


def _query(name: str, params: dict[str, str]) -> Query:
    return Query(
        url=f"{SITE}/api/models",
        params={**params, "direction": "-1", "expand[]": list(EXPAND)},
        limit_param="limit",
        fixture=fixture_name("models", name, ext="json"),
        bucket="api",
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
        parse=lambda response: parse_items(SOURCE, response.json(), parse_model),
    )


def parse_model(model: dict, captured_at: str) -> Candidate | None:
    """모델 정보 하나를 읽는다. id가 `소유자/모델` 형식이 아니면 None."""
    model_id = model.get("id")
    if not _valid_id(model_id):
        return None
    tags = text_list(model.get("tags"))
    safetensors = model.get("safetensors")
    return Candidate(
        source=SOURCE,
        external_id=model_id,
        url=f"{SITE}/{model_id}",
        title=model_id.split("/")[1],
        captured_at=captured_at,
        tags=tags,
        license=_license(model.get("cardData"), tags),
        extra={
            "pipeline_tag": text_value(model.get("pipeline_tag")),
            "gated": _gated(model.get("gated")),
            "params": (
                int_value(safetensors.get("total"))
                if isinstance(safetensors, dict)
                else None
            ),
        },
        published_at=time_value(model.get("createdAt")),
        metrics=metric_values(
            downloads_30d=model.get("downloads"),
            downloads_total=model.get("downloadsAllTime"),
            likes=model.get("likes"),
        ),
    )


def _valid_id(model_id) -> bool:
    return isinstance(model_id, str) and _MODEL_ID.fullmatch(model_id) is not None


def _license(card, tags: list[str]) -> str | None:
    """`cardData.license`, 없으면 `license:` 태그(§3.1). 여러 개면 쉼표로 잇는다."""
    value = card.get("license") if isinstance(card, dict) else None
    names = text_list(value if isinstance(value, list) else [value])
    if not names:
        names = text_list(
            [tag.removeprefix("license:") for tag in tags if tag.startswith("license:")]
        )
    return ", ".join(dict.fromkeys(name.strip() for name in names)) or None


def _gated(value) -> bool | str:
    """False, "auto", "manual"(§4.2). 모르는 값은 제한이 있는 쪽("manual")으로 본다."""
    if value in ("auto", "manual"):
        return value
    return "manual" if value else False


# --- 상세 조회 ------------------------------------------------------------------


def fetch_details(
    client: SourceClient,
    external_ids: list[str],
    *,
    confirmed: Collection[str] = (),
) -> DetailResult:
    """모델 카드 원문을 받는다. 없으면(404 · 401 · 403) None으로 남긴다.

    `confirmed`(이번 검색에 나온 모델)는 GitHub 수집기와 부르는 방법을 맞춘 것이고 쓰지 않는다.
    인증하지 않으므로 비공개로 바뀐 모델의 카드는 오지 않는다.
    """
    return run_details(SOURCE, external_ids, lambda name: _fetch_detail(client, name))


def _fetch_detail(client: SourceClient, model_id: str) -> Detail:
    if not _valid_id(model_id):
        raise SourceError(f"{SOURCE}: bad model id")
    document = fetch_document(
        client,
        "model_card",
        f"{SITE}/{model_id}/raw/main/README.md",
        fixture=fixture_name("card", model_id, ext="md"),
        doc_fixture=fixture_name("hf", model_id, ext="md"),
        # 한도를 API와 따로 센다. 원문(`/raw/`)은 "resolvers" 묶음이다(12/17 실제 응답으로 확인).
        bucket="resolvers",
    )
    return Detail(document=document, checked_at=now_utc())


# --- 지표 갱신 ------------------------------------------------------------------


def refresh(client: SourceClient, external_ids: list[str]) -> RefreshResult:
    """저장된 모델의 지표를 다시 조회한다(§3.1 "지표 기록과 갱신")."""
    return run_refresh(SOURCE, external_ids, lambda name: _refresh_one(client, name))


def _refresh_one(client: SourceClient, model_id: str) -> Refresh:
    if not _valid_id(model_id):
        raise SourceError(f"{SOURCE}: bad model id")
    response = client.get(
        f"{SITE}/api/models/{model_id}",
        params={"expand[]": list(EXPAND)},
        fixture=fixture_name("model", model_id, ext="json"),
        bucket="api",
    )
    if not present(response):
        return Refresh()  # 없는 모델과 비공개 모델은 인증 없이 부르면 401이나 404다
    data = response.json()
    item = parse_model(data, now_utc()) if isinstance(data, dict) else None
    if item is None:
        raise SourceError(f"{SOURCE}: unexpected response format")
    return Refresh(item)
