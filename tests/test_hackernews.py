"""Hacker News 수집기(협업 문서 §3.1, §4.2). 실제 네트워크를 쓰지 않는다."""

import json

import httpx
import pytest

from expandra.collect import hackernews as hn
from expandra.collect.http import SourceClient, SourceError
from expandra.recommend.profile import search_terms
from expandra.store.db import connect

NOW = "2026-12-17T03:00:00Z"
TERMS = {"github_topics": ["only-a-topic"], "hf_tasks": [], "keywords": ["llm", "rag"]}


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", NOW)
    monkeypatch.delenv("EXPANDRA_OFFLINE", raising=False)


def story(story_id, title="An invented LLM tool", **over):
    data = {
        "id": story_id,
        "type": "story",
        "by": "someone",
        "title": title,
        "url": f"https://example.test/{story_id}",
        "score": 120,
        "descendants": 34,
        "time": 1_797_000_000,
    }
    return {k: v for k, v in {**data, **over}.items() if v is not ...}


class Server:
    """가짜 HN API. `stories`에 없는 글은 실제처럼 200과 null을 준다."""

    def __init__(self, top=(), best=(), new=(), stories=None, override=None):
        self.lists = {
            "topstories": list(top),
            "beststories": list(best),
            "newstories": list(new),
        }
        self.stories = stories
        self.override = override or {}
        self.paths: list[str] = []
        self.client = SourceClient(
            "hackernews",
            offline=False,
            transport=httpx.MockTransport(self.handle),
            sleep=lambda sec: None,
            clock=lambda: 1_800_000_000.0,
        )

    def handle(self, request):
        assert request.url.scheme == "https"
        assert request.url.host == "hacker-news.firebaseio.com"
        assert not request.url.query  # 검색어를 보내지 않는다
        name = request.url.path.removeprefix("/v0/").removesuffix(".json")
        self.paths.append(name)
        if name in self.override:
            return self.override[name]
        if name in self.lists:
            return httpx.Response(200, json=self.lists[name])
        story_id = int(name.removeprefix("item/"))
        if self.stories is None:
            return httpx.Response(200, json=story(story_id))
        return httpx.Response(200, text=json.dumps(self.stories.get(story_id)))

    def opened(self):
        return [int(p.split("/")[1]) for p in self.paths if p.startswith("item/")]


def related(title="", url="https://example.test/x", keywords=("llm", "rag")):
    item = hn.parse_story(story(1, title or "Untitled", url=url), 1, NOW)
    return hn.is_related(item, list(keywords))


# --- 목록 합치기 ---


def test_lists_are_merged_in_order_without_duplicates():
    server = Server(top=[3, 1], best=[1, 4, 3], new=[5, 4, 2])
    result = hn.search(server.client, TERMS)
    assert server.paths[:3] == ["topstories", "beststories", "newstories"]
    assert server.opened() == [3, 1, 4, 5, 2]
    assert [i.external_id for i in result.items] == ["3", "1", "4", "5", "2"]
    assert result.succeeded == 5 and result.error is None and result.next_offset == 0


def test_opens_at_most_200_stories_from_the_front():
    ids = list(range(1, 151))
    off_topic = {i: story(i, "Gardening") for i in range(1, 301)}
    server = Server(top=ids, best=range(101, 301), new=[999], stories=off_topic)
    result = hn.search(server.client, TERMS)
    assert server.opened() == list(range(1, 201))
    # 앞의 두 목록으로 200개가 찼으므로 new는 부르지 않는다(결과는 같다).
    assert "newstories" not in server.paths
    assert result.items == [] and result.succeeded == 200


def test_stops_at_50_related_stories():
    server = Server(top=range(1, 201))
    result = hn.search(server.client, TERMS)
    assert len(result.items) == 50
    assert server.opened() == list(range(1, 51))


def test_scan_max_limits_calls():
    server = Server(top=range(1, 201))
    hn.search(server.client, TERMS, scan_max=5)
    assert len(server.opened()) == 5


# --- AI 관련성 ---


@pytest.mark.parametrize(
    ("title", "keyword", "expected"),
    [
        ("New LLMs for developers", "llm", True),
        ("(LLM)-based search", "LLM", True),
        ("Local storage engine", "rag", False),
        ("storage", "agent", False),
        ("agentic workflows", "agent", False),
        ("RAG: a benchmark", "rag", True),
        ("Build AI-agents today", "ai agent", True),
        ("AI    agents", "ai-agent", True),
        ("Search libraries", "library", True),
        ("vector searches", "vector search", True),
        ("a llamaXcpp port", "llama.cpp", False),
        ("LLAMA.CPP on CPU", "llama.cpp", True),
        ("llm2", "llm", False),
        ("The LLM's memory", "llm", True),
        ("hello", "   ", False),
        # B의 `matches_keyword()`와 같은 규칙(§4.4): 밑줄과 흔한 한국어 조사
        ("awesome_llm list", "llm", True),
        ("Multi_agent systems", "multi-agent", True),
        ("LLM을 위한 도구", "llm", True),
        ("LLM에서는 다르다", "llm", True),
        ("LLM이라는 말", "llm", False),
    ],
)
def test_keywords_match_whole_words_and_plurals(title, keyword, expected):
    assert related(title, keywords=[keyword]) is expected


def test_relevance_uses_the_shared_matcher(monkeypatch):
    """분야 판정(B)과 HN 관련성(A)이 같은 함수를 쓴다. 규칙이 따로 놀지 않게 한다."""
    seen = []

    def spy(text, keyword):
        seen.append((text, keyword))
        return keyword == "rag"

    monkeypatch.setattr(hn, "matches_keyword", spy)
    assert related("Some title", keywords=["llm", "rag", "never asked"])
    assert seen == [("Some title", "llm"), ("Some title", "rag")]
    assert not hasattr(hn, "_keyword_pattern")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/a/b", True),
        ("http://www.github.com/a/b", True),
        ("https://HuggingFace.co/a/b", True),
        ("https://arxiv.org/abs/2612.00001", True),
        ("https://github.com.evil.test/a", False),
        ("https://notgithub.com/a", False),
        ("https://example.test/?u=https://github.com/a/b", False),
        ("https://evil.test\\@github.com/a/b", False),
        ("https://user:pw@github.com/a", False),
        ("https://GITHUB.COM./a/b", True),
        (None, False),
    ],
)
def test_links_to_official_sites_are_related(url, expected):
    assert related("Plain title", url) is expected


def test_only_keywords_are_compared_not_topics():
    assert not related("only a topic", keywords=TERMS["keywords"])


def test_works_with_search_terms_contract():
    conn = connect()
    try:
        found = search_terms(conn)
    finally:
        conn.close()
    server = Server(top=[1, 2], stories={1: story(1, "LLMs"), 2: story(2, "Gardening")})
    assert [i.external_id for i in hn.search(server.client, found).items] == ["1"]


# --- 저장하는 값(§4.2) ---


def test_candidate_fields():
    server = Server(top=[42])
    (item,) = hn.search(server.client, TERMS).items
    assert item.source == "hackernews"
    assert item.external_id == "42"
    assert item.url == "https://example.test/42"
    assert item.links == ["https://example.test/42"]
    assert item.title == "An invented LLM tool"
    assert item.metrics == {"points": 120, "comments": 34}
    assert item.published_at == "2026-12-11T14:40:00Z"
    assert item.captured_at == NOW
    assert item.extra == {} and item.tags == [] and item.summary is None
    assert item.version is None


@pytest.mark.parametrize("url", [..., "", "javascript:alert(1)", "http://[bad", 5])
def test_story_without_a_web_link_uses_the_hn_page(url):
    item = hn.parse_story(story(7, url=url), 7, NOW)
    assert item.url == "https://news.ycombinator.com/item?id=7"
    assert item.links == []


def test_missing_numbers_are_left_out():
    item = hn.parse_story(story(1, score=..., descendants=..., time="x"), 1, NOW)
    assert item.metrics == {} and item.published_at is None


@pytest.mark.parametrize(
    "bad",
    [
        None,
        story(1, type="job"),
        story(1, type="comment"),
        story(1, type="poll"),
        story(1, deleted=True),
        story(1, dead=True),
        story(1, title=...),
        story(1, title="  "),
    ],
)
def test_not_a_live_story_is_skipped(bad):
    assert hn.parse_story(bad, 1, NOW) is None


# --- 실패 ---


def test_one_failed_story_does_not_stop_the_rest():
    server = Server(top=[1, 2, 3], override={"item/2": httpx.Response(500)})
    result = hn.search(server.client, TERMS)
    assert [i.external_id for i in result.items] == ["1", "3"]
    assert result.error == "hackernews: 1 stories failed (hackernews: HTTP 500)"
    assert result.succeeded == 2


def test_failures_in_a_row_stop_the_scan_and_keep_results():
    bad = {f"item/{i}": httpx.Response(200, text="{broken") for i in (2, 3, 4)}
    server = Server(top=[1, 2, 3, 4, 5], override=bad)
    result = hn.search(server.client, TERMS)
    assert [i.external_id for i in result.items] == ["1"]
    assert server.opened() == [1, 2, 3, 4]
    assert "3 stories failed" in result.error


def test_scattered_failures_stop_at_ten():
    bad = {f"item/{i}": httpx.Response(500) for i in range(2, 201, 2)}
    server = Server(top=range(1, 201), override=bad)
    result = hn.search(server.client, TERMS)
    assert len(set(server.opened())) == 20
    assert len(result.items) == 10 and "10 stories failed" in result.error


def test_missing_stories_are_skipped_but_all_missing_is_a_source_error():
    result = hn.search(Server(top=[1, 2], stories={2: story(2)}).client, TERMS)
    assert [i.external_id for i in result.items] == ["2"]
    assert result.succeeded == 1 and result.error is None
    # 하나도 읽지 못했는데 성공으로 적히면 안 된다.
    with pytest.raises(SourceError, match="no readable stories"):
        hn.search(Server(top=[1, 2], stories={}).client, TERMS)


@pytest.mark.parametrize("broken", [httpx.Response(500), httpx.Response(200, text="x")])
def test_later_list_failure_keeps_the_first_list(broken):
    server = Server(top=[1], new=[2], override={"beststories": broken})
    result = hn.search(server.client, TERMS)
    assert [i.external_id for i in result.items] == ["1", "2"]
    assert result.error


def test_odd_keywords_are_ignored():
    server = Server(top=[1])
    result = hn.search(server.client, {"keywords": [None, 5, ["llm"], "llm"]})
    assert len(result.items) == 1


def test_every_story_failing_is_a_source_error():
    bad = {f"item/{i}": httpx.Response(500) for i in (1, 2, 3)}
    with pytest.raises(SourceError, match="HTTP 500"):
        hn.search(Server(top=[1, 2, 3, 4], override=bad).client, TERMS)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404),
        httpx.Response(200, json={"a": 1}),
        httpx.Response(200, text="x"),
    ],
)
def test_broken_list_is_a_source_error(response):
    with pytest.raises(SourceError):
        hn.search(Server(top=[1], override={"topstories": response}).client, TERMS)


def test_empty_lists_are_a_source_error():
    with pytest.raises(SourceError, match="no stories"):
        hn.search(Server(top=["x", True, -1, None]).client, TERMS)


def test_rate_limit_keeps_what_was_collected():
    limited = httpx.Response(429, headers={"retry-after": "600"})
    server = Server(top=[1, 2, 3], override={"item/2": limited})
    result = hn.search(server.client, TERMS)
    assert [i.external_id for i in result.items] == ["1"]
    assert result.resume_at == "2027-01-15T08:10:00Z"
    assert server.opened() == [1, 2]


def test_offline_mode_reads_fixtures(tmp_path, monkeypatch):
    folder = tmp_path / "api" / "day1" / "hackernews"
    folder.mkdir(parents=True)
    for name, body in {
        "topstories": [1, 2],
        "beststories": [],
        "newstories": [],
        "item__1": story(1),
    }.items():
        (folder / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(tmp_path))
    with hn.open_client() as client:
        result = hn.search(client, TERMS)
    assert [i.external_id for i in result.items] == ["1"]
    assert "1 stories failed" in result.error  # 2번 글의 저장본이 빠진 것을 알린다


# --- 지표 갱신(§3.1 "지표 기록과 갱신") ------------------------------------------------


def test_refresh_reads_score_and_comments():
    server = Server(stories={7: story(7, score=300, descendants=90)})
    got = hn.refresh(server.client, ["7"]).refreshed["7"]
    assert got.item.metrics == {"points": 300, "comments": 90}
    assert got.item.captured_at == NOW and not got.gone
    assert server.paths == ["item/7"]  # 목록은 다시 부르지 않는다


@pytest.mark.parametrize("change", [None, {"deleted": True}, {"dead": True}])
def test_refresh_of_a_removed_story(change):
    body = None if change is None else story(7, **change)
    result = hn.refresh(Server(stories={7: body}).client, ["7"])
    assert result.refreshed["7"].gone
    assert result.failed == [] and result.error is None


def test_refresh_failures():
    broken = {f"item/{i}": httpx.Response(404) for i in (1, 3, 4, 5)}
    result = hn.refresh(Server(override=broken).client, ["1", "2", "3", "4", "5", "6"])
    assert list(result.refreshed) == ["2"]
    assert result.failed == ["1", "3", "4", "5"]  # 연달아 3번 실패하면 멈춘다
    assert result.error == "hackernews: HTTP 404"


def test_refresh_limit_stops_the_rest():
    limited = httpx.Response(429, headers={"retry-after": "1800"})
    server = Server(override={"item/2": limited})
    result = hn.refresh(server.client, ["1", "2", "3"])
    assert list(result.refreshed) == ["1"]
    assert result.resume_at == "2027-01-15T08:30:00Z" and server.opened() == [1, 2]


def test_refresh_never_sends_a_bad_id():
    server = Server()
    assert hn.refresh(server.client, ["0", "x/../1"]).failed == ["0", "x/../1"]
    assert server.paths == []
