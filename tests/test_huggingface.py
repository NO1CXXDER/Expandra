"""Hugging Face 수집기(협업 문서 §3.1, §4.2, §4.8). 실제 네트워크를 쓰지 않는다."""

import json

import httpx
import pytest

from expandra.collect import huggingface as hf
from expandra.collect.http import SourceClient, SourceError
from expandra.recommend.profile import search_terms
from expandra.store.db import connect

NOW = "2026-12-17T03:00:00Z"
EXPAND = {
    "downloads",
    "downloadsAllTime",
    "likes",
    "tags",
    "pipeline_tag",
    "createdAt",
    "cardData",
    "gated",
    "safetensors",
}


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", NOW)
    monkeypatch.delenv("EXPANDRA_OFFLINE", raising=False)


def model(model_id="Owner/Model-7B", **over):
    data = {
        "_id": "x",
        "id": model_id,
        "downloads": 1000,
        "downloadsAllTime": 50000,
        "likes": 42,
        "tags": ["safetensors", "ko", "license:mit"],
        "pipeline_tag": "text-generation",
        "createdAt": "2026-12-10T09:59:59.000Z",
        "cardData": {"license": "apache-2.0"},
        "gated": False,
        "safetensors": {"parameters": {"BF16": 7}, "total": 7_000_000_000},
    }
    return {**data, **over}


def make_client(handler):
    calls: list[httpx.Request] = []

    def wrapped(request):
        calls.append(request)
        return handler(request)

    client = SourceClient(
        "huggingface",
        offline=False,
        transport=httpx.MockTransport(wrapped),
        sleep=lambda sec: None,
        clock=lambda: 1_800_000_000.0,
    )
    return client, calls


def terms(*tasks):
    return {"github_topics": [], "hf_tasks": list(tasks), "keywords": []}


def first_item(**over):
    client, _ = make_client(lambda r: httpx.Response(200, json=[model(**over)]))
    return hf.search(client, terms(), 0).items[0]


# --- 질의 ---


def test_queries_follow_the_spec():
    client, calls = make_client(lambda r: httpx.Response(200, json=[model()]))
    hf.search(client, terms("text-generation", "text-to-speech"), 0)
    sent = [(c.url.params["sort"], c.url.params.get("pipeline_tag")) for c in calls]
    assert sent == [
        ("createdAt", None),
        ("likes", None),
        ("likes", "text-generation"),
        ("likes", "text-to-speech"),
    ]
    for call in calls:
        assert call.url.host == "huggingface.co" and call.url.path == "/api/models"
        assert call.url.params["direction"] == "-1"
        assert call.url.params["limit"] == "13"  # ceil(50 ÷ 4)
        assert set(call.url.params.get_list("expand[]")) == EXPAND
        assert "authorization" not in call.headers


def test_rotation_covers_all_tasks():
    tasks = [f"task-{i}" for i in range(5)]  # 신규 · 인기와 합쳐 질의 7개
    client, calls = make_client(lambda r: httpx.Response(200, json=[model()]))
    first = hf.search(client, terms(*tasks), 0)
    assert len(calls) == 5 and first.next_offset == 5
    second = hf.search(client, terms(*tasks), first.next_offset)
    assert [c.url.params.get("pipeline_tag") for c in calls[5:]] == [
        "task-3",
        "task-4",
        None,
        None,
        "task-0",
    ]
    assert second.next_offset == 3


def test_unsafe_tasks_are_never_sent():
    client, calls = make_client(lambda r: httpx.Response(200, json=[model()]))
    hf.search(client, terms("a/b", "me@example.com", "two words", "asr"), 0)
    assert [c.url.params.get("pipeline_tag") for c in calls] == [None, None, "asr"]


def test_works_with_search_terms_contract():
    conn = connect()
    try:
        found = search_terms(conn)
    finally:
        conn.close()
    client, calls = make_client(lambda r: httpx.Response(200, json=[model()]))
    hf.search(client, found, 0)
    assert "text-generation" in [c.url.params.get("pipeline_tag") for c in calls]


# --- 저장하는 값(§4.2) ---


def test_candidate_fields():
    item = first_item()
    assert item.source == "huggingface"
    assert item.external_id == "Owner/Model-7B"
    assert item.url == "https://huggingface.co/Owner/Model-7B"
    assert item.title == "Model-7B"
    assert item.summary is None and item.language is None
    assert item.tags == ["safetensors", "ko", "license:mit"]
    assert item.license == "apache-2.0"
    assert item.extra == {
        "pipeline_tag": "text-generation",
        "gated": False,
        "params": 7_000_000_000,
    }
    assert item.published_at == "2026-12-10T09:59:59Z"
    assert item.captured_at == NOW
    assert item.metrics == {
        "downloads_30d": 1000,
        "downloads_total": 50000,
        "likes": 42,
    }


@pytest.mark.parametrize(
    ("card", "tags", "expected"),
    [
        ({"license": "mit"}, ["license:other"], "mit"),
        ({}, ["x", "license:llama3"], "llama3"),
        (None, ["license:mit"], "mit"),
        ("text", ["license:mit"], "mit"),
        ({"license": ["mit", "apache-2.0"]}, [], "mit, apache-2.0"),
        ({"license": ["mit", " mit"]}, [], "mit"),
        ({"license": ""}, ["license:"], None),
        (None, [], None),
    ],
)
def test_license_from_card_then_tag(card, tags, expected):
    assert first_item(cardData=card, tags=tags).license == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (False, False), (None, False), ("auto", "auto"), ("manual", "manual"),
        (True, "manual"), (["auto"], "manual"),
    ],
)  # fmt: skip
def test_gated(value, expected):
    assert first_item(gated=value).extra["gated"] == expected


@pytest.mark.parametrize("value", [None, {}, {"total": None}, {"total": "7B"}, 7])
def test_params_is_null_when_unknown(value):
    assert first_item(safetensors=value).extra["params"] is None


def test_unobserved_metrics_are_left_out():
    item = first_item(downloadsAllTime=None, downloads=-1)
    assert item.metrics == {"likes": 42}


def test_bad_ids_are_skipped():
    rows = [
        "text",
        {},
        model("gpt2"),
        model("../x"),
        model("a/.."),
        model("a/b/c"),
        model("a/b?x"),
        model("한/글"),
        model("o/good"),
    ]
    client, _ = make_client(lambda r: httpx.Response(200, json=rows))
    items = hf.search(client, terms(), 0).items
    assert [i.external_id for i in items] == ["o/good"]


# --- 실패와 한도 ---


def test_rate_limit_keeps_what_was_received():
    answers = [
        httpx.Response(200, json=[model("o/a")]),
        httpx.Response(429, headers={"ratelimit": '"api";r=0;t=200'}),
    ]
    client, calls = make_client(lambda r: answers[len(calls) - 1])
    result = hf.search(client, terms("asr"), 0)
    assert [i.external_id for i in result.items] == ["o/a"]
    assert result.next_offset == 1
    assert result.resume_at == "2027-01-15T08:03:20Z"


@pytest.mark.parametrize("body", ['{"error": "x"}', "null", "<html>"])
def test_unexpected_body_is_an_error(body):
    client, _ = make_client(lambda r: httpx.Response(200, text=body))
    result = hf.search(client, terms(), 0)
    assert result.items == [] and result.succeeded == 0 and result.error


def test_source_failure_is_an_error_and_moves_on():
    client, _ = make_client(lambda r: httpx.Response(500))
    result = hf.search(client, terms(), 0)
    assert (result.items, result.succeeded, result.next_offset) == ([], 0, 1)
    assert result.error == "huggingface: HTTP 500"


def test_bad_credentials_still_raise():
    client, _ = make_client(lambda r: httpx.Response(401))
    with pytest.raises(SourceError, match="401"):
        hf.search(client, terms(), 0)


# --- 모델 카드 ---


CARD = "---\nlicense: mit\n---\r\n# 모델\n"


def test_model_card_is_kept_as_is():
    def handler(request):
        assert str(request.url) == "https://huggingface.co/o/m/raw/main/README.md"
        return httpx.Response(200, content=CARD.encode())

    client, _ = make_client(handler)
    detail = hf.fetch_details(client, ["o/m"]).details["o/m"]
    assert detail.document.kind == "model_card"
    assert detail.document.body == CARD
    assert detail.release is None and detail.checked_at == NOW


@pytest.mark.parametrize("status", [401, 403, 404])
def test_gated_or_missing_card_is_not_a_failure(status):
    client, _ = make_client(lambda r: httpx.Response(status, text="Access restricted"))
    result = hf.fetch_details(client, ["o/m"])
    assert result.details["o/m"].document is None and result.error is None


def test_card_limit_defers_the_rest():
    answers = [
        httpx.Response(200, text="a"),
        httpx.Response(429, headers={"ratelimit": '"resolvers";r=0;t=250'}),
    ]
    client, calls = make_client(lambda r: answers[len(calls) - 1])
    result = hf.fetch_details(client, ["o/a", "o/b", "o/c"])
    assert list(result.details) == ["o/a"] and result.resume_at
    assert len(calls) == 2


def test_exhausted_list_limit_does_not_block_cards():
    # 실제 응답처럼 목록은 "api", 모델 카드는 "resolvers" 한도를 따로 쓴다.
    def handler(request):
        if request.url.path == "/api/models":
            header = '"api";r=0;t=200'
            return httpx.Response(
                200, json=[model("o/a")], headers={"ratelimit": header}
            )
        header = '"resolvers";r=2999;t=40'
        return httpx.Response(200, text="card", headers={"ratelimit": header})

    client, calls = make_client(handler)
    found = hf.search(client, terms(), 0)
    assert found.resume_at and len(calls) == 1  # 두 번째 목록 질의는 나가지 않는다
    assert hf.fetch_details(client, ["o/a"]).details["o/a"].document.body == "card"


def test_offline_mode(tmp_path, monkeypatch):
    api = tmp_path / "api" / "day1" / "huggingface"
    api.mkdir(parents=True)
    name = "expandra-fixture/ko-asr-model"
    (api / "models__new.json").write_text(json.dumps([model(name)]), encoding="utf-8")
    (api / "models__task__automatic-speech-recognition.json").write_text(
        json.dumps([model("o/other"), model(name)]), encoding="utf-8"
    )
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "hf__expandra-fixture__ko-asr-model.md").write_text(
        "# 카드", encoding="utf-8"
    )
    (api / "card__o__other.md").write_text("# 저장본", encoding="utf-8")
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(tmp_path))
    with hf.open_client() as client:
        found = hf.search(client, terms("automatic-speech-recognition"), 0)
        details = hf.fetch_details(client, [name, "o/other"]).details
    assert [i.external_id for i in found.items] == [name, "o/other"]
    assert details[name].document.body == "# 카드"
    assert details["o/other"].document.body == "# 저장본"


# --- 지표 갱신(§3.1 "지표 기록과 갱신") ------------------------------------------------


def test_refresh_reads_one_model():
    client, calls = make_client(
        lambda r: httpx.Response(200, json=model(downloads=1200, likes=50))
    )
    result = hf.refresh(client, ["Owner/Model-7B"])
    got = result.refreshed["Owner/Model-7B"]
    assert got.item.metrics == {
        "downloads_30d": 1200,
        "downloads_total": 50000,
        "likes": 50,
    }
    assert got.item.captured_at == NOW and got.detail is None and not got.gone
    assert [c.url.path for c in calls] == ["/api/models/Owner/Model-7B"]
    assert set(calls[0].url.params.get_list("expand[]")) == EXPAND


@pytest.mark.parametrize("status", [401, 403, 404])
def test_refresh_of_a_removed_or_private_model(status):
    client, _ = make_client(lambda r: httpx.Response(status))
    result = hf.refresh(client, ["o/m"])
    assert result.refreshed["o/m"].gone
    assert result.failed == [] and result.error is None


def test_refresh_limit_keeps_what_was_received():
    answers = [
        httpx.Response(200, json=model("o/a")),
        httpx.Response(429, headers={"retry-after": "1800"}),
    ]
    client, calls = make_client(lambda r: answers[len(calls) - 1])
    result = hf.refresh(client, ["o/a", "o/b", "o/c"])
    assert list(result.refreshed) == ["o/a"]
    assert result.resume_at == "2027-01-15T08:30:00Z" and len(calls) == 2


def test_refresh_follows_a_renamed_model():
    def handler(request):
        if request.url.path == "/api/models/o/old":
            return httpx.Response(307, headers={"location": "/api/models/o/new"})
        return httpx.Response(200, json=model("o/new"))

    client, _ = make_client(handler)
    got = hf.refresh(client, ["o/old"]).refreshed["o/old"]
    assert got.item.external_id == "o/new"


@pytest.mark.parametrize("body", ["[]", "{}", "null", "<html>"])
def test_refresh_unexpected_body_is_a_failure(body):
    client, _ = make_client(lambda r: httpx.Response(200, text=body))
    result = hf.refresh(client, ["o/m"])
    assert result.refreshed == {} and result.failed == ["o/m"]


def test_refresh_never_sends_a_bad_id():
    client, calls = make_client(lambda r: httpx.Response(200, json=model()))
    assert hf.refresh(client, ["../x"]).failed == ["../x"]
    assert calls == []
