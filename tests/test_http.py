"""collect/http.py의 한도 · 재시도 · 호스트 제한 · 토큰 · 오프라인 모드(협업 문서 §3.1, §4.8, §5.1)."""

import json
import logging

import httpx
import pytest

from expandra.collect import http
from expandra.collect.http import (
    HostNotAllowed,
    RateLimited,
    Response,
    SourceClient,
    SourceError,
    fixture_name,
)

GH = "https://api.github.com/search/repositories"
GH_REPO = "https://api.github.com/repos/a/b"
HF = "https://huggingface.co/api/models"
ARXIV = "https://export.arxiv.org/api/query"
HN = "https://hacker-news.firebaseio.com/v0/topstories.json"
TOKEN = "ghp_" + "T0k" * 12  # 가짜 토큰(실행 중에 만든다)


class FakeTime:
    """가짜 시계. sleep을 부르면 시각이 그만큼 흐른다."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.sleeps.append(sec)
        self.now += sec


def make_client(source, handler, *, ft=None, **kwargs):
    ft = ft or FakeTime()
    client = SourceClient(
        source,
        offline=False,
        transport=httpx.MockTransport(handler),
        sleep=ft.sleep,
        clock=ft.clock,
        monotonic=ft.clock,
        **kwargs,
    )
    return client, ft


def replies(*responses):
    """차례로 돌려줄 응답 목록. 요청은 calls에 남는다."""
    calls: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler, calls


# --- 성공 · 재시도 ---


def test_success_keeps_only_rate_headers():
    handler, calls = replies(
        httpx.Response(
            200,
            json={"items": []},
            headers={"x-ratelimit-remaining": "9", "set-cookie": "a=b", "server": "x"},
        )
    )
    client, ft = make_client("github", handler)
    resp = client.get(
        GH, fixture="search.json", params={"q": "topic:llm"}, bucket="search"
    )
    assert resp.ok and resp.json() == {"items": []}
    assert resp.headers == {"x-ratelimit-remaining": "9"}
    assert calls[0].headers["user-agent"].startswith("expandra")
    assert ft.sleeps == []


def test_5xx_and_connection_errors_retry_1_2_4():
    handler, calls = replies(
        httpx.Response(502),
        httpx.ConnectError("boom"),
        httpx.Response(503),
        httpx.Response(200, text="ok"),
    )
    client, ft = make_client("hackernews", handler)
    resp = client.get(HN, fixture="top.json")
    assert resp.text == "ok"
    assert ft.sleeps == [1, 2, 4]
    assert len(calls) == 4


def test_retries_give_up_after_three():
    handler, calls = replies(*[httpx.Response(500)] * 4)
    client, ft = make_client("huggingface", handler)
    with pytest.raises(SourceError, match="HTTP 500"):
        client.get(HF, fixture="models.json")
    assert ft.sleeps == [1, 2, 4]
    assert len(calls) == 4


def test_connection_error_message_and_logs_have_no_url_or_token(caplog):
    handler, _ = replies(*[httpx.ConnectError(f"failed {GH}?q=secret {TOKEN}")] * 4)
    client, _ = make_client("github", handler, token=TOKEN)
    with caplog.at_level(logging.DEBUG), pytest.raises(SourceError) as exc:
        client.get(GH, fixture="search.json", params={"q": "secret"}, bucket="search")
    message = str(exc.value)
    assert (
        TOKEN not in message
        and "secret" not in message
        and "api.github.com" not in message
    )
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("status", [401, 403, 404])
def test_missing_statuses_are_returned_not_retried(status):
    handler, calls = replies(httpx.Response(status, json={"message": "Not Found"}))
    client, ft = make_client("github", handler)
    resp = client.get(GH_REPO + "/readme", fixture="readme.md", bucket="core")
    assert resp.missing
    assert len(calls) == 1 and ft.sleeps == []


# --- 한도 ---


def test_429_retry_after_short_waits_in_place():
    handler, calls = replies(
        httpx.Response(429, headers={"retry-after": "5"}),
        httpx.Response(200, text="ok"),
    )
    client, ft = make_client("huggingface", handler)
    assert client.get(HF, fixture="m.json").text == "ok"
    assert ft.sleeps == [6.0]  # 5초 + 여유 1초
    assert len(calls) == 2


def test_waits_in_place_only_once_then_stops():
    handler, calls = replies(
        httpx.Response(429, headers={"retry-after": "5"}),
        httpx.Response(429, headers={"retry-after": "5"}),
    )
    client, ft = make_client("huggingface", handler)
    with pytest.raises(RateLimited) as exc:
        client.get(HF, fixture="m.json")
    assert ft.sleeps == [6.0]
    assert exc.value.resume_at == ft.now + 5
    assert len(calls) == 2


def test_github_403_remaining_zero_long_reset_raises_rate_limited():
    ft = FakeTime()
    reset = int(ft.now) + 1800
    handler, calls = replies(
        httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
        )
    )
    client, _ = make_client("github", handler, ft=ft)
    with pytest.raises(RateLimited) as exc:
        client.get(GH, fixture="s.json", bucket="search")
    assert exc.value.resume_at == reset
    assert exc.value.resume_at_utc.endswith("Z")
    assert ft.sleeps == [] and len(calls) == 1


def test_github_403_with_retry_after_is_secondary_limit():
    handler, _ = replies(httpx.Response(403, headers={"retry-after": "600"}))
    client, ft = make_client("github", handler)
    with pytest.raises(RateLimited) as exc:
        client.get(GH, fixture="s.json", bucket="search")
    assert exc.value.resume_at == ft.now + 600


def test_github_secondary_limit_without_headers_is_not_missing():
    # GitHub 2차 한도는 헤더 없이 본문으로만 알릴 때가 있다. '없음'으로 보면 안 된다.
    body = {
        "message": "You have exceeded a secondary rate limit. Please wait a few minutes."
    }
    handler, calls = replies(
        httpx.Response(403, json=body, headers={"x-ratelimit-remaining": "4999"}),
        httpx.Response(403, json=body, headers={"x-ratelimit-remaining": "4999"}),
    )
    client, ft = make_client("github", handler)
    with pytest.raises(RateLimited):
        client.get(GH_REPO + "/readme", fixture="r.md", bucket="core")
    assert ft.sleeps == [61.0]  # 알 수 없으면 1분(+여유) 쉬고 한 번 더 본다
    assert len(calls) == 2


def test_plain_403_is_not_a_rate_limit():
    handler, _ = replies(
        httpx.Response(
            403,
            json={"message": "Repository access blocked"},
            headers={"x-ratelimit-remaining": "42"},
        )
    )
    client, ft = make_client("github", handler)
    assert client.get(GH_REPO, fixture="s.json", bucket="core").missing
    assert ft.sleeps == []


def test_reset_in_the_past_waits_at_least_a_minute():
    ft = FakeTime()
    handler, _ = replies(
        httpx.Response(
            403,
            headers={
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(int(ft.now) - 100),
            },
        ),
        httpx.Response(200, text="ok"),
    )
    client, _ = make_client("github", handler, ft=ft)
    assert client.get(GH, fixture="s.json", bucket="search").text == "ok"
    assert ft.sleeps == [61.0]


def test_503_with_retry_after_is_treated_as_limit():
    handler, calls = replies(httpx.Response(503, headers={"retry-after": "3600"}))
    client, ft = make_client("arxiv", handler)
    with pytest.raises(RateLimited) as exc:
        client.get(ARXIV, fixture="q.xml")
    assert exc.value.resume_at == ft.now + 3600
    assert len(calls) == 1 and ft.sleeps == []


def test_huge_or_odd_header_values_do_not_crash():
    handler, _ = replies(httpx.Response(429, headers={"retry-after": "99999999999"}))
    client, ft = make_client("huggingface", handler)
    with pytest.raises(RateLimited) as exc:
        client.get(HF, fixture="m.json")
    assert exc.value.resume_at == ft.now + 24 * 3600  # 상한
    assert exc.value.resume_at_utc.endswith("Z")
    assert http._retry_after("²", 0.0) is None  # isdigit()는 참이지만 숫자가 아니다
    assert http._epoch("12a") is None


def test_remaining_zero_blocks_next_request_of_same_bucket_only():
    ft = FakeTime()
    soon = int(ft.now) + 30
    later = int(ft.now) + 3000
    handler, calls = replies(
        # 검색 한도가 30초 뒤에 풀린다
        httpx.Response(
            200,
            text="s1",
            headers={
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(soon),
                "x-ratelimit-resource": "search",
            },
        ),
        # core는 막히지 않았다
        httpx.Response(
            200,
            text="c1",
            headers={
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(later),
                "x-ratelimit-resource": "core",
            },
        ),
        httpx.Response(200, text="s2"),
    )
    client, _ = make_client("github", handler, ft=ft)
    assert client.get(GH, fixture="a.json", bucket="search").text == "s1"
    assert client.get(GH_REPO, fixture="b.json", bucket="core").text == "c1"
    assert ft.sleeps == []
    # 검색은 30초(+1) 기다린 뒤 보낸다
    assert client.get(GH, fixture="c.json", bucket="search").text == "s2"
    assert ft.sleeps == [31.0]
    # core는 50분 뒤에 풀리므로 보내지 않고 멈춘다
    with pytest.raises(RateLimited):
        client.get(GH_REPO + "/x", fixture="d.json", bucket="core")
    assert len(calls) == 3


def test_github_requires_bucket():
    handler, calls = replies(httpx.Response(200))
    client, _ = make_client("github", handler)
    with pytest.raises(ValueError):
        client.get(GH, fixture="s.json")
    assert calls == []


def test_huggingface_ratelimit_header_on_429():
    ft = FakeTime()
    handler, _ = replies(
        httpx.Response(
            429,
            headers={
                "ratelimit": '"api";r=0;t=240',
                "ratelimit-policy": '"fixed window";"api";q=500;w=300',
            },
        )
    )
    client, _ = make_client("huggingface", handler, ft=ft)
    with pytest.raises(RateLimited) as exc:
        client.get(HF, fixture="m.json")
    assert exc.value.resume_at == ft.now + 240


def test_huggingface_r0_on_200_blocks_next_request():
    handler, calls = replies(
        httpx.Response(200, text="a", headers={"ratelimit": '"api";r=0;t=20'}),
        httpx.Response(200, text="b", headers={"ratelimit": '"api";r=0;t=200'}),
    )
    client, ft = make_client("huggingface", handler)
    assert client.get(HF, fixture="a.json").text == "a"
    assert client.get(HF, fixture="b.json").text == "b"
    assert ft.sleeps == [21.0]
    with pytest.raises(RateLimited):
        client.get(HF, fixture="c.json")
    assert len(calls) == 2


def test_pre_wait_counts_as_the_one_wait():
    # 미리 55초 기다린 요청이 다시 한도에 걸리면 또 기다리지 않고 멈춘다.
    ft = FakeTime()
    handler, calls = replies(
        httpx.Response(
            200,
            text="a",
            headers={
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(int(ft.now) + 55),
            },
        ),
        httpx.Response(429, headers={"retry-after": "60"}),
    )
    client, _ = make_client("github", handler, ft=ft)
    client.get(GH, fixture="a.json", bucket="search")
    with pytest.raises(RateLimited):
        client.get(GH, fixture="b.json", bucket="search")
    assert ft.sleeps == [56.0]
    assert len(calls) == 2


def test_block_from_other_resource_applies_to_both_names():
    ft = FakeTime()
    later = int(ft.now) + 3000
    handler, calls = replies(
        httpx.Response(
            200,
            headers={
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(later),
                "x-ratelimit-resource": "search",
            },
        ),
    )
    client, _ = make_client("github", handler, ft=ft)
    client.get(GH_REPO, fixture="a.json", bucket="core")
    for bucket in ("core", "search"):
        with pytest.raises(RateLimited):
            client.get(GH, fixture="b.json", bucket=bucket)
    assert len(calls) == 1


def test_parse_ratelimit_and_retry_after():
    assert http._parse_ratelimit('"api";r=489;t=189') == (489, 189)
    assert http._parse_ratelimit(None) == (None, None)
    assert http._retry_after("10", 100.0) == 110.0
    assert http._retry_after("Wed, 21 Oct 2015 07:28:00 GMT", 0.0) == 1445412480.0
    assert http._retry_after("soon", 0.0) is None


# --- 요청 간격 ---


def test_arxiv_is_spaced_3_seconds_even_without_argument():
    handler, _ = replies(httpx.Response(200), httpx.Response(200))
    client, ft = make_client("arxiv", handler)
    assert client.min_interval == 3.0
    client.get(ARXIV, fixture="q1.xml")
    ft.now += 1.0
    client.get(ARXIV, fixture="q2.xml")
    assert ft.sleeps == [2.0]


def test_arxiv_interval_cannot_be_lowered():
    client, _ = make_client("arxiv", replies()[0], min_interval=0.5)
    assert client.min_interval == 3.0


def test_spacing_uses_monotonic_clock_not_wall_clock():
    # 벽시계가 1시간 뒤로 가도 간격은 단조 시계로 잰다: 1초 지났으니 2초만 더 기다린다.
    wall = FakeTime()
    mono = FakeTime(start=500.0)
    handler, _ = replies(httpx.Response(200), httpx.Response(200))
    client = SourceClient(
        "arxiv",
        offline=False,
        transport=httpx.MockTransport(handler),
        sleep=mono.sleep,
        clock=wall.clock,
        monotonic=mono.clock,
    )
    client.get(ARXIV, fixture="q1.xml")
    wall.now -= 3600
    mono.now += 1.0
    client.get(ARXIV, fixture="q2.xml")
    assert mono.sleeps == [2.0]


# --- 호스트 제한 · 토큰(§5.1) ---


@pytest.mark.parametrize(
    ("source", "url"),
    [
        ("github", "https://evil.example.com/x"),
        ("github", "http://api.github.com/search/repositories"),
        ("huggingface", "https://api.github.com/repos/a/b"),
        ("github", "https://api.github.com.evil.com/x"),
    ],
)
def test_requests_only_go_to_allowed_https_hosts(source, url):
    handler, calls = replies(httpx.Response(200))
    client, _ = make_client(source, handler)
    with pytest.raises(HostNotAllowed):
        client.get(url, fixture="x.json", bucket="core")
    assert calls == []


def test_redirect_to_other_host_is_blocked():
    handler, calls = replies(
        httpx.Response(302, headers={"location": "https://evil.example.com/steal"}),
        httpx.Response(200),
    )
    client, _ = make_client("huggingface", handler)
    with pytest.raises(HostNotAllowed):
        client.get("https://huggingface.co/a/b/raw/main/README.md", fixture="card.md")
    assert len(calls) == 1


def test_redirect_within_allowed_host_is_followed():
    handler, calls = replies(
        httpx.Response(
            307,
            headers={"location": "https://huggingface.co/new/name/raw/main/README.md"},
        ),
        httpx.Response(200, text="# card"),
    )
    client, _ = make_client("huggingface", handler)
    assert (
        client.get(
            "https://huggingface.co/old/name/raw/main/README.md", fixture="card.md"
        ).text
        == "# card"
    )
    assert len(calls) == 2


def test_token_only_for_github_and_hidden_from_repr():
    handler, calls = replies(httpx.Response(200))
    client, _ = make_client("github", handler, token=TOKEN)
    client.get(GH, fixture="s.json", bucket="search")
    assert calls[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in repr(client)
    with pytest.raises(ValueError):
        SourceClient("huggingface", token=TOKEN, offline=True)


def test_no_authorization_without_token():
    handler, calls = replies(httpx.Response(200))
    client, _ = make_client("github", handler)
    client.get(GH, fixture="s.json", bucket="search")
    assert "authorization" not in calls[0].headers


def test_github_token_from_env_only(monkeypatch, caplog):
    monkeypatch.delenv(http.TOKEN_ENV, raising=False)
    assert http.github_token() is None
    monkeypatch.setenv(http.TOKEN_ENV, "  ")
    assert http.github_token() is None
    monkeypatch.setenv(http.TOKEN_ENV, TOKEN)
    assert http.github_token() == TOKEN
    bad = "ghp_abc\x7fdef"
    monkeypatch.setenv(http.TOKEN_ENV, bad)
    with caplog.at_level(logging.WARNING):
        assert http.github_token() is None
    assert "abc" not in caplog.text


# --- 저장본 기록 ---


def test_recorder_gets_final_success_only():
    handler, _ = replies(
        httpx.Response(500),
        httpx.Response(200, text="ok"),
        httpx.Response(404, json={"message": "Not Found"}),
    )
    seen = []
    client, _ = make_client(
        "hackernews", handler, recorder=lambda name, r: seen.append((name, r.status))
    )
    client.get(HN, fixture="item__1.json")
    client.get(HN, fixture="item__2.json")
    assert seen == [("item__1.json", 200)]


def test_bad_json_raises_source_error():
    with pytest.raises(SourceError, match="invalid JSON"):
        Response("github", 200, "not json").json()


# --- 오프라인 모드(§4.8) ---


@pytest.fixture
def fixtures(tmp_path, monkeypatch):
    root = tmp_path / "fx"
    gh = root / "api" / "day1" / "github"
    gh.mkdir(parents=True)
    (gh / "search__topic_llm.json").write_text('{"items": [1]}', encoding="utf-8")
    (gh / "headers.json").write_text(
        json.dumps(
            {
                "search__topic_llm.json": {
                    "X-RateLimit-Remaining": "8",
                    "Set-Cookie": "x",
                }
            }
        ),
        encoding="utf-8",
    )
    day2 = root / "api" / "day2" / "github"
    day2.mkdir(parents=True)
    (day2 / "search__topic_llm.json").write_text('{"items": [2]}', encoding="utf-8")
    docs = root / "docs"
    docs.mkdir()
    (docs / "gh__expandra-fixture__ko-asr.md").write_text(
        "# 표본 README", encoding="utf-8"
    )
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(root))
    monkeypatch.delenv("EXPANDRA_FIXTURE_SET", raising=False)
    return root


def test_offline_never_creates_network_client(fixtures):
    client = SourceClient("github")
    assert client.offline and client._http is None


def test_offline_reads_fixture_and_headers(fixtures):
    resp = SourceClient("github").get(
        GH, fixture=fixture_name("search", "topic:llm", ext="json"), bucket="search"
    )
    assert resp.json() == {"items": [1]}
    assert resp.headers == {"x-ratelimit-remaining": "8"}


def test_offline_fixture_set(fixtures, monkeypatch):
    monkeypatch.setenv("EXPANDRA_FIXTURE_SET", "day2")
    resp = SourceClient("github").get(
        GH, fixture="search__topic_llm.json", bucket="search"
    )
    assert resp.json() == {"items": [2]}


def test_offline_missing_fixture_is_404(fixtures):
    resp = SourceClient("github").get(GH, fixture="readme__a__b.md", bucket="core")
    assert resp.status == 404 and resp.missing


def test_offline_prefers_doc_fixture(fixtures):
    resp = SourceClient("github").get(
        "https://api.github.com/repos/expandra-fixture/ko-asr/readme",
        fixture="readme__expandra-fixture__ko-asr.md",
        doc_fixture="gh__Expandra-Fixture__ko-asr.md",  # 대소문자는 맞춰 읽는다
        bucket="core",
    )
    assert resp.ok and resp.text == "# 표본 README"


@pytest.mark.parametrize(
    "name",
    [
        "../secret.json",
        "a/b.json",
        "..\\x",
        ".hidden",
        "",
        "x.json.",
        "x.json...",
        "a b.json",
    ],
)
def test_fixture_names_cannot_escape_folder(fixtures, name):
    with pytest.raises(ValueError):
        SourceClient("github").get(GH, fixture=name, bucket="core")
    with pytest.raises(ValueError):
        SourceClient("github").get(
            GH, fixture="ok.json", doc_fixture=name, bucket="core"
        )


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (("readme", "Owner/Repo.name"), "readme__owner__repo.name.md"),
        (("search", 'topic:"llm" in:name'), "search__topic__llm__in_name.md"),
        (("../../x",), "x.md"),
        (("a.",), "a.md"),
        (("",), "x.md"),
        (("_",), "x.md"),
        (("..",), "x.md"),
        (("한글",), "x.md"),
    ],
)
def test_fixture_name_helper(parts, expected):
    name = fixture_name(*parts, ext="md")
    assert name == expected
    assert http._FIXTURE_NAME.fullmatch(name)


def test_bad_fixture_set_falls_back(monkeypatch):
    monkeypatch.setenv("EXPANDRA_FIXTURE_SET", "../day1")
    assert http.fixture_set() == "day1"
