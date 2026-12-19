"""GitHub 수집기(협업 문서 §3.1, §4.2, §4.8). 실제 네트워크를 쓰지 않는다."""

import json

import httpx
import pytest

from expandra.collect import github
from expandra.collect.http import SourceClient, SourceError
from expandra.recommend.profile import search_terms
from expandra.store.db import connect

NOW = "2026-12-17T03:00:00Z"


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", NOW)
    monkeypatch.delenv("EXPANDRA_OFFLINE", raising=False)


def repo(full_name="owner/repo", **over):
    data = {
        "full_name": full_name,
        "name": full_name.split("/")[-1],
        "description": "A <b>tool</b>",
        "html_url": f"https://github.com/{full_name}",
        "topics": ["llm", "agents"],
        "language": "Python",
        "license": {"key": "mit", "spdx_id": "MIT"},
        "homepage": "https://example.com",
        "stargazers_count": 120,
        "forks_count": 7,
        "private": False,
        "visibility": "public",
        "fork": False,
        "archived": False,
        "created_at": "2026-11-01T09:00:00Z",
    }
    return {**data, **over}


def make_client(handler):
    """handler(요청) → 응답. 보낸 요청은 calls에 남고, 기다린 시간은 흐르지 않는다."""
    calls: list[httpx.Request] = []

    def wrapped(request):
        calls.append(request)
        return handler(request)

    client = SourceClient(
        "github",
        offline=False,
        transport=httpx.MockTransport(wrapped),
        sleep=lambda sec: None,
        clock=lambda: 1_800_000_000.0,
    )
    return client, calls


def page(*repos):
    return httpx.Response(200, json={"total_count": len(repos), "items": list(repos)})


def limited(wait=1800):
    reset = str(1_800_000_000 + wait)
    return httpx.Response(
        403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}
    )


def terms(topics=(), keywords=()):
    return {"github_topics": list(topics), "hf_tasks": [], "keywords": list(keywords)}


# --- 질의 ---


def test_query_text_follows_the_spec():
    client, calls = make_client(lambda r: page(repo()))
    github.search(client, terms(["llm"], ["language model"]), 0)
    common = (
        "is:public fork:false archived:false created:>=2026-09-18"  # 12/17의 90일 전
    )
    assert [c.url.params["q"] for c in calls] == [
        f"topic:llm {common}",
        f'"language model" in:name,description {common}',
    ]
    for call in calls:
        assert call.url.path == "/search/repositories"
        assert call.url.params["sort"] == "stars"
        assert call.url.params["order"] == "desc"
        assert call.url.params["per_page"] == "25"  # ceil(50 ÷ 2)
        assert call.headers["accept"] == "application/vnd.github+json"
        assert call.headers["x-github-api-version"] == "2022-11-28"


def test_terms_that_fail_safe_query_are_never_sent(monkeypatch):
    monkeypatch.setattr("expandra.collect.http._personal_strings", lambda: {"jdoe"})
    client, calls = make_client(lambda r: page(repo()))
    github.search(
        client,
        terms(
            ["llm", "two words", "-x", "a/b"],
            ["me@example.com", "jdoe notes", 'x" OR user:a', "음성", "c:\\x"],
        ),
        0,
    )
    assert len(calls) == 1
    assert calls[0].url.params["q"].startswith("topic:llm ")


def test_at_most_five_queries_and_rotation_continues():
    topics = [f"t{i}" for i in range(7)]
    client, calls = make_client(lambda r: page(repo()))

    def sent():
        names = [c.url.params["q"].split()[0].removeprefix("topic:") for c in calls]
        calls.clear()
        return names

    first = github.search(client, terms(topics), 0)
    assert sent() == ["t0", "t1", "t2", "t3", "t4"]
    second = github.search(client, terms(topics), first.next_offset)
    assert sent() == ["t5", "t6", "t0", "t1", "t2"]
    assert second.next_offset == 3
    # 용어 목록이 줄어 저장된 위치가 범위를 벗어나도 이어서 돈다
    github.search(client, terms(topics[:3]), 5)
    assert sent() == ["t2", "t0", "t1"]


def test_no_terms_sends_nothing():
    client, calls = make_client(lambda r: page(repo()))
    result = github.search(client, terms(), 3)
    assert (result.items, result.next_offset, result.resume_at) == ([], 0, None)
    assert calls == []


def test_works_with_search_terms_contract():
    conn = connect()
    try:
        found = search_terms(conn)
    finally:
        conn.close()
    client, calls = make_client(lambda r: page(repo()))
    github.search(client, found, 0)
    assert 1 <= len(calls) <= 5


# --- 합산 ---


def test_results_are_interleaved_deduplicated_and_capped():
    pages = {
        "a": [repo("o/a1"), repo("o/both"), repo("o/a3")],
        "b": [repo("o/b1"), repo("O/Both"), repo("o/b3")],
    }

    def handler(request):
        return page(*pages[request.url.params["q"].split()[0].removeprefix("topic:")])

    client, _ = make_client(handler)
    result = github.search(client, terms(["a", "b"]), 0)
    assert [i.external_id for i in result.items] == [
        "o/a1",
        "o/b1",
        "o/both",
        "o/a3",
        "o/b3",
    ]


def test_total_never_exceeds_fifty():
    def handler(request):
        topic = request.url.params["q"].split()[0].removeprefix("topic:")
        count = int(request.url.params["per_page"])
        assert count == 17  # ceil(50 ÷ 3)
        return page(*[repo(f"{topic}/r{i}") for i in range(count + 5)])

    client, _ = make_client(handler)
    result = github.search(client, terms(["a", "b", "c"]), 0)
    owners = [i.external_id.split("/")[0] for i in result.items]
    assert len(owners) == 50
    assert [owners.count(x) for x in "abc"] == [17, 17, 16]


# --- 저장하는 값(§4.2) ---


def test_candidate_fields():
    client, _ = make_client(lambda r: page(repo("Owner/Repo.py")))
    item = github.search(client, terms(["llm"]), 0).items[0]
    assert item.source == "github"
    assert item.external_id == "Owner/Repo.py"
    assert item.url == "https://github.com/Owner/Repo.py"
    assert item.title == "Repo.py"
    assert item.summary == "A <b>tool</b>"  # 정제는 refine/clean.py가 한다
    assert item.tags == ["llm", "agents"]
    assert item.language == "Python" and item.license == "MIT"
    assert item.extra == {
        "owner": "Owner",
        "homepage": "https://example.com",
        "fork": False,
        "archived": False,
    }
    assert item.published_at == "2026-11-01T09:00:00Z"
    assert item.captured_at == NOW
    assert item.metrics == {"stars": 120, "forks": 7}


def test_missing_or_odd_values_become_none():
    odd = repo(
        description=None,
        topics=None,
        language=None,
        license=None,
        homepage="javascript:alert(1)",
        stargazers_count="many",
        forks_count=True,
        created_at="yesterday",
    )
    client, _ = make_client(lambda r: page(odd))
    item = github.search(client, terms(["llm"]), 0).items[0]
    assert (item.summary, item.tags, item.language, item.license) == (
        None,
        [],
        None,
        None,
    )
    assert item.extra["homepage"] is None
    assert item.published_at is None
    assert item.metrics == {}


@pytest.mark.parametrize(
    ("value", "expected"),
    [(" https://x.com\n", "https://x.com"), ("", None), ("x.com", None), (3, None)],
)
def test_homepage(value, expected):
    client, _ = make_client(lambda r: page(repo(homepage=value)))
    item = github.search(client, terms(["llm"]), 0).items[0]
    assert item.extra["homepage"] == expected


def test_bad_rows_are_skipped():
    rows = [
        None,
        {},
        repo("no-slash"),
        repo("../x"),
        repo("a/.."),
        repo("a/b/c"),
        repo("a/b?x=1"),
        repo("o/fork", fork=True),
        repo("o/old", archived=True),
        repo("o/good"),
    ]
    client, _ = make_client(lambda r: httpx.Response(200, json={"items": rows}))
    items = github.search(client, terms(["llm"]), 0).items
    assert [i.external_id for i in items] == ["o/good"]


def test_values_can_always_be_written_as_utf8():
    body = json.dumps({"items": [repo(description="bad \ud83d half")]})
    client, _ = make_client(lambda r: httpx.Response(200, text=body))
    item = github.search(client, terms(["llm"]), 0).items[0]
    assert item.summary == "bad ? half"


# --- 검색 실패와 한도 ---


def test_rate_limit_keeps_what_was_received_and_resumes_there():
    answers = [page(repo("o/a")), page(repo("o/b")), limited()]
    client, calls = make_client(lambda r: answers[len(calls) - 1])
    result = github.search(client, terms(["a", "b", "c", "d"]), 0)
    assert [i.external_id for i in result.items] == ["o/a", "o/b"]
    assert result.next_offset == 2  # 못 한 질의(c)부터 이어서
    assert result.resume_at == "2027-01-15T08:30:00Z"
    assert len(calls) == 3


def test_rate_limit_on_first_query():
    client, _ = make_client(lambda r: limited())
    result = github.search(client, terms(["a", "b"]), 1)
    assert result.items == [] and result.next_offset == 1 and result.resume_at


def test_one_rejected_query_does_not_fail_the_source():
    answers = [httpx.Response(422), page(repo("o/b"))]
    client, calls = make_client(lambda r: answers[len(calls) - 1])
    result = github.search(client, terms(["a", "b"]), 0)
    assert [i.external_id for i in result.items] == ["o/b"]
    assert result.succeeded == 1
    assert result.error == "github: 1 of 2 queries skipped (HTTP 422)"


def test_rotation_moves_on_when_every_query_is_rejected():
    # 예외를 던지면 query_offset을 적지 못해 늘 같은 질의에서 막힌다.
    def handler(request):
        good = request.url.params["q"].startswith("topic:t6 ")
        return page(repo("o/six")) if good else httpx.Response(422)

    client, _ = make_client(handler)
    topics = terms([f"t{i}" for i in range(7)])
    first = github.search(client, topics, 0)
    assert first.items == [] and first.succeeded == 0 and first.error
    assert first.next_offset == 5
    second = github.search(client, topics, first.next_offset)
    assert [i.external_id for i in second.items] == ["o/six"]


@pytest.mark.parametrize("status", [401, 403, 500])
def test_source_failure_raises(status):
    client, _ = make_client(lambda r: httpx.Response(status, json={"message": "x"}))
    with pytest.raises(SourceError, match=str(status)):
        github.search(client, terms(["a", "b"]), 0)


@pytest.mark.parametrize("body", ["[]", "{}", '{"items": {}}', "<html>"])
def test_unexpected_body_raises(body):
    client, _ = make_client(lambda r: httpx.Response(200, text=body))
    with pytest.raises(SourceError):
        github.search(client, terms(["a"]), 0)


# --- 상세 조회 ---


README = "# Title\r\n\r\n<!-- 주석 -->\n```sh\npip install x\n```\n"
RELEASE = {
    "tag_name": "v1.2.0",
    "published_at": "2026-12-01T00:00:00Z",
    "html_url": "https://github.com/o/r/releases/tag/v1.2.0",
}


def details_of(client, names):
    """이번 검색에 나온 저장소의 상세 조회. 공개 여부를 다시 묻지 않는다."""
    return github.fetch_details(client, names, confirmed=names)


def test_details_keep_readme_source_and_release():
    def handler(request):
        if request.url.path == "/repos/o/r/readme":
            assert request.headers["accept"] == "application/vnd.github.raw+json"
            return httpx.Response(200, content=README.encode())
        assert request.url.path == "/repos/o/r/releases/latest"
        return httpx.Response(200, json=RELEASE)

    client, _ = make_client(handler)
    result = details_of(client, ["o/r"])
    detail = result.details["o/r"]
    assert detail.checked_at == NOW
    assert detail.document.kind == "readme"
    assert detail.document.body == README  # 원문 그대로(§4.1의 6번)
    assert detail.release.tag == "v1.2.0"
    assert detail.release.published_at == "2026-12-01T00:00:00Z"
    assert detail.release.url == RELEASE["html_url"]
    assert result.resume_at is None and result.error is None


@pytest.mark.parametrize("status", [401, 403, 404])
def test_absent_readme_and_release_is_not_a_failure(status):
    client, _ = make_client(lambda r: httpx.Response(status, json={"message": "x"}))
    result = details_of(client, ["o/r"])
    detail = result.details["o/r"]
    assert detail.document is None and detail.release is None
    assert detail.checked_at == NOW and result.error is None


def test_detail_rate_limit_keeps_the_readme_but_not_as_checked():
    # 두 번째 저장소는 README만 받고 한도에 걸렸다. 원문은 남기되 조회를 마친 것으로 보지 않는다
    # (PR #5 리뷰, §3.1의 "이미 받은 것은 저장").
    answers = [
        httpx.Response(200, text="one"),
        httpx.Response(404),
        httpx.Response(200, text="two"),
        limited(),
    ]
    client, calls = make_client(lambda r: answers[len(calls) - 1])
    result = details_of(client, ["o/one", "o/two", "o/three"])
    assert list(result.details) == ["o/one", "o/two"]
    assert result.details["o/one"].checked_at == NOW
    two = result.details["o/two"]
    assert two.document.body == "two"
    assert two.checked_at is None and two.release is None
    assert result.resume_at == "2027-01-15T08:30:00Z"
    assert result.failed == [] and result.error is None
    assert len(calls) == 4


def test_readme_is_kept_when_the_release_lookup_fails():
    def handler(request):
        if request.url.path.endswith("/readme"):
            return httpx.Response(200, text=f"readme of {request.url.path}")
        return httpx.Response(500)

    client, _ = make_client(handler)
    result = details_of(client, [f"o/r{i}" for i in range(5)])
    # 연달아 3번 실패하면 멈추는 규칙은 그대로다.
    assert list(result.details) == result.failed == ["o/r0", "o/r1", "o/r2"]
    assert all(d.document and d.checked_at is None for d in result.details.values())
    assert "HTTP 500" in result.error


def test_nothing_is_kept_when_there_was_no_readme():
    answers = [httpx.Response(404), limited()]
    client, calls = make_client(lambda r: answers[len(calls) - 1])
    result = details_of(client, ["o/r"])
    assert result.details == {} and result.resume_at is not None


def test_one_broken_repository_does_not_lose_the_others():
    def handler(request):
        if "/repos/o/bad/" in request.url.path:
            return httpx.Response(500)
        return httpx.Response(404)

    client, _ = make_client(handler)
    result = details_of(client, ["o/a", "o/bad", "o/c"])
    assert list(result.details) == ["o/a", "o/c"]
    assert result.failed == ["o/bad"] and "HTTP 500" in result.error


def test_too_large_readme_counts_as_absent(monkeypatch):
    monkeypatch.setattr("expandra.collect.http.MAX_BODY_BYTES", 2000)

    def handler(request):
        if request.url.path.endswith("/readme"):
            return httpx.Response(200, text="x" * 2001)
        return httpx.Response(200, json=RELEASE)

    client, _ = make_client(handler)
    detail = details_of(client, ["o/r"]).details["o/r"]
    assert detail.document is None and detail.release.tag == "v1.2.0"


def test_outage_stops_after_three_failures_in_a_row():
    client, calls = make_client(lambda r: httpx.Response(502))
    result = details_of(client, [f"o/r{i}" for i in range(20)])
    assert result.details == {}
    assert len(calls) == 3 * 4  # 저장소 3개 × (요청 1 + 재시도 3)


# --- 이번 검색에 나오지 않은 저장소는 공개 여부부터 확인(기획서 §6.1, PR #9 리뷰) ---


def repo_api(info):
    """저장소 정보는 info, README와 릴리스는 읽기 권한이 있는 토큰처럼 200으로 답한다."""

    def handler(request):
        path = request.url.path
        if path.endswith("/readme"):
            return httpx.Response(200, text="SECRET")
        if path.endswith("/releases/latest"):
            return httpx.Response(200, json=RELEASE)
        return info(path.removeprefix("/repos/")) if callable(info) else info

    return handler


def test_unconfirmed_repository_is_checked_before_its_readme():
    client, calls = make_client(
        repo_api(lambda name: httpx.Response(200, json=repo(name)))
    )
    result = github.fetch_details(client, ["o/r"])
    assert [c.url.path for c in calls] == [
        "/repos/o/r",
        "/repos/o/r/readme",
        "/repos/o/r/releases/latest",
    ]
    assert calls[0].headers["accept"] == "application/vnd.github+json"
    detail = result.details["o/r"]
    assert (detail.checked_at, detail.document.body) == (NOW, "SECRET")
    assert detail.release.tag == "v1.2.0"


@pytest.mark.parametrize(
    "info",
    [
        httpx.Response(200, json=repo("o/r", private=True, visibility="private")),
        httpx.Response(200, json=repo("o/r", private=True, visibility="internal")),
        httpx.Response(200, json=repo("o/r", private=False, visibility="internal")),
        httpx.Response(200, json=repo("o/r", private=None)),
        httpx.Response(200, json=repo("o/r", archived=True)),
        httpx.Response(200, json=repo("o/r", fork=True)),
        httpx.Response(403, json={"message": "Repository access blocked"}),
        httpx.Response(404),
        httpx.Response(410),
        httpx.Response(451),
    ],
)
def test_repository_that_left_gets_no_detail_request(info):
    client, calls = make_client(repo_api(info))
    result = github.fetch_details(client, ["o/r"])
    assert [c.url.path for c in calls] == ["/repos/o/r"]
    detail = result.details["o/r"]
    # 다시 묻지 않게 조회는 마친 것으로 둔다. 원문과 릴리스는 없다(저장한 것을 지우지 않는다).
    assert (detail.checked_at, detail.document, detail.release) == (NOW, None, None)
    assert result.failed == [] and result.error is None


@pytest.mark.parametrize(
    ("info", "error"),
    [
        (httpx.Response(500), "github: HTTP 500"),
        (httpx.Response(401), "github: HTTP 401"),
        (httpx.Response(200, json=[repo("o/r")]), "github: unexpected response format"),
        (httpx.Response(200, json={"id": 1}), "github: unexpected response format"),
        (httpx.Response(200, text="<html>"), "github: invalid JSON response"),
    ],
)
def test_failed_check_is_not_taken_as_public_or_as_gone(info, error):
    client, calls = make_client(repo_api(info))
    result = github.fetch_details(client, ["o/r"])
    assert all(c.url.path == "/repos/o/r" for c in calls)  # 재시도뿐이다
    assert result.details == {} and result.failed == ["o/r"]
    assert result.error == error


def test_rate_limit_during_the_check_stops_before_any_readme():
    client, calls = make_client(repo_api(limited()))
    result = github.fetch_details(client, ["o/one", "o/two"])
    assert [c.url.path for c in calls] == ["/repos/o/one"]
    assert result.details == {} and result.failed == []
    assert result.resume_at == "2027-01-15T08:30:00Z"


def test_only_names_from_this_search_skip_the_check():
    private = repo("o/gone", private=True, visibility="private")

    def info(name):
        return httpx.Response(200, json=private if name == "o/gone" else repo(name))

    client, calls = make_client(repo_api(info))
    result = github.fetch_details(
        client, ["o/gone", "O/Seen", "o/kept"], confirmed={"o/seen"}
    )
    assert [c.url.path for c in calls] == [
        "/repos/o/gone",
        "/repos/O/Seen/readme",  # 이름의 대소문자는 가리지 않는다
        "/repos/O/Seen/releases/latest",
        "/repos/o/kept",
        "/repos/o/kept/readme",
        "/repos/o/kept/releases/latest",
    ]
    assert result.details["o/gone"].document is None
    assert result.details["O/Seen"].document and result.details["o/kept"].document


def test_fetch_repo_reads_a_public_repository():
    client, _ = make_client(lambda r: httpx.Response(200, json=repo("o/r")))
    found = github.fetch_repo(client, "o/r")
    assert (found.external_id, found.metrics) == ("o/r", {"stars": 120, "forks": 7})


def test_offline_mode_takes_a_missing_repo_file_as_gone(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "gh__o__r.md").write_text("# 표본", encoding="utf-8")
    (tmp_path / "api" / "day1" / "github").mkdir(parents=True)
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(tmp_path))
    with github.open_client() as client:
        assert github.fetch_details(client, ["o/r"]).details["o/r"].document is None
        assert details_of(client, ["o/r"]).details["o/r"].document.body == "# 표본"


# --- 공개 저장소만(기획서 §6.1, PR #5 리뷰 1번) ---


def test_every_query_asks_for_public_repositories():
    client, calls = make_client(lambda r: page(repo()))
    github.search(client, {"github_topics": ["llm"], "keywords": ["ai agent"]}, 0)
    assert len(calls) == 2
    assert all("is:public" in c.url.params["q"].split() for c in calls)


def test_only_public_repositories_become_candidates():
    unknown = repo("o/unknown")
    del unknown["private"]
    no_visibility = repo("o/old")
    del no_visibility["visibility"]
    client, _ = make_client(
        lambda r: page(
            repo("o/public"),
            repo("o/private", private=True, visibility="private"),
            repo("o/internal", private=True, visibility="internal"),
            repo("o/odd", private=False, visibility="internal"),
            repo("o/text", private="false"),
            unknown,
            no_visibility,
        )
    )
    result = github.search(client, {"github_topics": ["llm"], "keywords": []}, 0)
    assert [i.external_id for i in result.items] == ["o/public", "o/old"]


def test_authenticated_responses_are_never_recorded():
    # 기록은 응답을 읽기 전에 하므로, 토큰을 쓰면 비공개 자료가 저장본에 남을 수 있다.
    seen = []
    with pytest.raises(ValueError, match="token"):
        SourceClient(
            "github",
            token="x" * 20,
            offline=False,
            recorder=lambda name, r: seen.append(name),
        )
    assert seen == []


# --- 토큰 · 오프라인 모드 ---


def test_open_client_uses_env_token_only(monkeypatch):
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.delenv("EXPANDRA_GITHUB_TOKEN", raising=False)
    with github.open_client() as client:
        assert client.source == "github" and client.offline


def test_offline_mode_reads_search_docs_and_release(tmp_path, monkeypatch):
    api = tmp_path / "api" / "day1" / "github"
    api.mkdir(parents=True)
    name = "expandra-fixture/ko-asr"
    (api / "search__topic__speech-recognition.json").write_text(
        json.dumps({"items": [repo(name)]}), encoding="utf-8"
    )
    (api / "release__expandra-fixture__ko-asr.json").write_text(
        json.dumps({**RELEASE, "tag_name": "v1.0.0"}), encoding="utf-8"
    )
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "gh__expandra-fixture__ko-asr.md").write_text("# 표본", encoding="utf-8")
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(tmp_path))
    with github.open_client() as client:
        # 저장본이 없는 질의(llm)는 건너뛴다
        found = github.search(client, terms(["llm", "speech-recognition"]), 0)
        details = details_of(client, [name]).details
    assert [i.external_id for i in found.items] == [name]
    assert details[name].document.body == "# 표본"
    assert details[name].release.tag == "v1.0.0"
