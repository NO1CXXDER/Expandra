"""수집 실행(협업 문서 §3.1, §4.1의 4번): `sync`와 `run_cycle()`부터 DB까지.

`online()`으로 바꾼 출처만 정해 둔 응답을 받고, 나머지는 저장본(§4.8)을 읽는다. 실제 네트워크는
쓰지 않는다.
"""

import json
import sqlite3

import httpx
import pytest
from typer.testing import CliRunner

from expandra import cli
from expandra.collect import arxiv, github, hackernews, huggingface
from expandra.collect.http import SourceClient
from expandra.common.limits import SOURCES
from expandra.common.timeutil import parse_utc
from expandra.i18n import set_lang
from expandra.monitor import watch
from expandra.monitor.watch import run_cycle, run_sync
from expandra.store import lock
from expandra.store.db import connect
from expandra.store.settings import set_setting

NOW = "2026-12-17T03:00:00Z"
COLLECTORS = {
    "github": github,
    "huggingface": huggingface,
    "arxiv": arxiv,
    "hackernews": hackernews,
}
TOKEN = "ghp_" + "x" * 36


def at(monkeypatch, when):
    monkeypatch.setenv("EXPANDRA_NOW", when)


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    at(monkeypatch, NOW)


@pytest.fixture
def conn():
    conn = connect()
    yield conn
    conn.close()


@pytest.fixture
def online(monkeypatch):
    """출처 하나를 handler(요청) → 응답으로 바꾼다. 보낸 요청의 경로 목록을 돌려준다."""

    def use(source, handler):
        paths = []

        def wrapped(request):
            paths.append(request.url.path)
            return handler(request)

        def open_client():
            return SourceClient(
                source,
                offline=False,
                transport=httpx.MockTransport(wrapped),
                sleep=lambda sec: None,
                clock=lambda: parse_utc(watch.now_utc()).timestamp(),
            )

        monkeypatch.setattr(COLLECTORS[source], "open_client", open_client)
        return paths

    return use


def repo(name):
    return {
        "full_name": name,
        "description": "An LLM tool",
        "topics": ["llm"],
        "stargazers_count": 120,
        "forks_count": 7,
        "private": False,
        "visibility": "public",
        "created_at": "2026-11-01T09:00:00Z",
    }


def limit_headers(when, remaining="0"):
    reset = str(int(parse_utc(when).timestamp()))
    return {"x-ratelimit-remaining": remaining, "x-ratelimit-reset": reset}


def limited(when):
    return httpx.Response(403, headers=limit_headers(when))


def github_api(*names, readme=None, release=None, search=None, info=None):
    """저장소 목록과 상세 조회. readme, release, info는 저장소 이름을 받아 응답을 돌려준다.

    info는 저장소 정보(`/repos/{소유자}/{저장소}`)다. 따로 주지 않으면 공개 저장소로 답한다.
    """

    def handler(request):
        path = request.url.path
        if path == "/search/repositories":
            if search is not None:
                return search()
            return httpx.Response(200, json={"items": [repo(n) for n in names]})
        name = "/".join(path.split("/")[2:4])
        if path == f"/repos/{name}":
            answer = info(name) if info else None
            return answer or httpx.Response(200, json=repo(name))
        if path.endswith("/readme"):
            answer = readme(name) if readme else None
            return answer or httpx.Response(200, text=f"# {name}")
        answer = release(name) if release else None
        return answer or httpx.Response(200, json={"tag_name": "v1.0.0"})

    return handler


def state(conn, source):
    row = conn.execute(
        "SELECT last_success_at, resume_at, query_offset FROM source_state "
        "WHERE source = ?",
        (source,),
    ).fetchone()
    return None if row is None else tuple(row)


def item(conn, name):
    return conn.execute(
        "SELECT item.id, detail_checked_at, body, tag FROM item "
        "LEFT JOIN document ON document.item_id = item.id "
        "LEFT JOIN item_version ON item_version.item_id = item.id "
        "WHERE external_id = ?",
        (name,),
    ).fetchone()


def run_row(conn, run_id=None):
    row = conn.execute("SELECT * FROM sync_run ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row)


def count(conn, source):
    return conn.execute(
        "SELECT count(*) FROM item WHERE source = ?", (source,)
    ).fetchone()[0]


def by_source(report):
    return {source.source: source for source in report.sources}


def invoke(*args, lang="ko"):
    set_lang(lang)
    app = cli.create_app()
    cli.register_commands(app)
    return CliRunner().invoke(app, list(args))


# --- 모두 성공 ---


def test_sync_saves_every_source_and_its_state(conn):
    report = run_sync(conn)
    assert report.status == "ok"
    assert [s.source for s in report.sources] == list(SOURCES)
    assert {s.state for s in report.sources} == {"ok"}
    row = run_row(conn)
    assert (row["id"], row["status"]) == (report.run_id, "ok")
    assert row["started_at"] and row["finished_at"]
    assert json.loads(row["counts"]) == {s: count(conn, s) for s in SOURCES}
    assert json.loads(row["errors"]) == {}
    for source in SOURCES:
        last, resume_at, offset = state(conn, source)
        assert (last, resume_at) == (NOW, None)
        assert (offset > 0) == (
            source == "github"
        )  # HF는 용어가 5개 이하라 한 바퀴 돈다
    techs = conn.execute("SELECT count(*) FROM tech").fetchone()[0]
    assert len(report.new_tech_ids) == techs
    pending = conn.execute(
        "SELECT count(*) FROM item WHERE detail_checked_at IS NULL "
        "AND source IN ('github', 'huggingface')"
    ).fetchone()[0]
    assert pending == 0


def test_second_sync_continues_the_queries_and_skips_known_details(
    conn, online, monkeypatch
):
    monkeypatch.setattr(
        "expandra.monitor.refresh.filter_relevant", lambda conn, ids: ids
    )
    paths = online("github", github_api("o/a"))
    run_sync(conn)
    first = state(conn, "github")[2]
    assert "/repos/o/a/readme" in paths
    paths.clear()
    at(monkeypatch, "2026-12-17T05:00:00Z")
    run_sync(conn)
    assert state(conn, "github")[2] != first
    # 원문은 다시 받지 않는다. 릴리스는 지표 갱신이 다시 확인한다.
    assert set(paths) == {"/search/repositories", "/repos/o/a/releases/latest"}


def test_no_transaction_is_open_during_requests(conn, online):
    """네트워크 응답을 기다리는 동안 다른 연결이 쓸 수 있다(§4.1의 4번)."""
    other = connect()

    def check(answer):
        def handler(request):
            assert not conn.in_transaction
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            return answer(request)

        return handler

    paths = online("github", check(github_api("o/a", "o/b")))
    online("huggingface", check(lambda r: httpx.Response(200, json=[])))
    assert run_sync(conn).status == "ok"
    assert len(paths) > 4
    other.close()


# --- README만 받고 멈춘 항목(Detail.checked_at = None) ---


def test_release_hits_the_limit_after_readme(conn, online, monkeypatch):
    """원문은 저장하고 릴리스와 조회 시각은 비운다. 다음 실행은 이 항목부터 조회한다."""
    online(
        "github",
        github_api("o/a", "o/b", release=lambda name: limited("2026-12-17T03:40:00Z")),
    )
    report = run_sync(conn)
    assert report.status == "partial"
    part = by_source(report)["github"]
    assert (part.state, part.limited, part.saved) == ("partial", True, 2)
    assert tuple(item(conn, "o/a"))[1:] == (None, "# o/a", None)
    assert tuple(item(conn, "o/b"))[1:] == (None, None, None)
    last, resume_at, _ = state(conn, "github")
    assert last == NOW
    assert resume_at >= "2026-12-17T03:40:00Z"
    assert "rate limited" in json.loads(run_row(conn)["errors"])["github"]

    at(monkeypatch, "2026-12-17T04:00:00Z")
    paths = online("github", github_api("o/c", "o/b", "o/a"))
    assert run_sync(conn).status == "ok"
    asked = [p for p in paths if p.endswith("/readme")]
    assert asked == [f"/repos/o/{n}/readme" for n in "abc"]
    assert tuple(item(conn, "o/a"))[1:] == ("2026-12-17T04:00:00Z", "# o/a", "v1.0.0")
    assert state(conn, "github")[1] is None


def test_release_fails_after_readme(conn, online, monkeypatch):
    """한도가 아닌 실패. 이 항목은 `details`와 `failed`에 모두 있다."""
    online(
        "github",
        github_api(
            "o/a", "o/b", release=lambda n: httpx.Response(500) if n == "o/a" else None
        ),
    )
    report = run_sync(conn)
    part = by_source(report)["github"]
    assert (report.status, part.state, part.limited) == ("partial", "partial", False)
    assert part.error == "github: HTTP 500"
    assert tuple(item(conn, "o/a"))[1:] == (None, "# o/a", None)
    assert tuple(item(conn, "o/b"))[1:] == (NOW, "# o/b", "v1.0.0")
    assert state(conn, "github")[:2] == (NOW, None)

    at(monkeypatch, "2026-12-17T04:00:00Z")
    paths = online("github", github_api("o/b", "o/a"))
    report = run_sync(conn)
    assert report.status == "ok"
    assert [p for p in paths if p.endswith("/readme")] == ["/repos/o/a/readme"]
    assert item(conn, "o/a")["tag"] == "v1.0.0"
    assert (
        by_source(report)["github"].new_versions == []
    )  # 처음 보는 릴리스는 알리지 않는다


def test_failing_items_do_not_starve_the_rest(conn, online):
    bad = [f"o/bad{i}" for i in range(4)]
    down = {name: httpx.Response(500) for name in bad}
    online("github", github_api(*bad, "o/good", readme=down.get))
    assert run_sync(conn).status == "partial"
    assert item(conn, "o/good")["detail_checked_at"] == NOW
    assert item(conn, "o/bad0")["detail_checked_at"] is None


@pytest.mark.parametrize("failing", [6, 20])
def test_many_failing_items_do_not_block_new_ones_forever(
    conn, online, monkeypatch, failing
):
    """늘 실패하는 항목이 많고 실행마다 새 항목이 하나씩 늘어도, 새 항목에 차례가 온다."""

    def readme(name):
        return httpx.Response(500) if name.startswith("o/bad") else None

    online("github", github_api(*(f"o/bad{i}" for i in range(failing)), readme=readme))
    run_sync(conn)
    for turn in range(20):
        at(monkeypatch, f"2026-12-18T{turn:02}:00:00Z")
        online("github", github_api(f"o/good{turn}", readme=readme))
        run_sync(conn)
    done = [bool(item(conn, f"o/good{n}")["detail_checked_at"]) for n in range(20)]
    assert all(done[:10]), done  # 막 들어온 것은 다음 실행으로 밀릴 수 있다


# --- 미뤄 둔 저장소는 상세 조회 전에 공개 여부를 다시 확인(기획서 §6.1, PR #9 리뷰) ---

LATER = "2026-12-17T04:00:00Z"


def half_done(conn, online):
    """README만 받고 릴리스에서 멈춘 저장소 o/a를 남긴다."""
    online("github", github_api("o/a", release=lambda name: httpx.Response(500)))
    run_sync(conn)
    assert tuple(item(conn, "o/a"))[1:] == (None, "# o/a", None)


def secret_api(*names, info):
    """o/a의 README와 릴리스를 요청하면 읽기 권한이 있는 토큰처럼 비공개 내용을 준다."""

    def only_a(answer):
        return lambda name: answer() if name == "o/a" else None

    return github_api(
        *names,
        info=lambda name: info if name == "o/a" else None,
        readme=only_a(lambda: httpx.Response(200, text="SECRET")),
        release=only_a(lambda: httpx.Response(200, json={"tag_name": "v9-secret"})),
    )


def detail_calls(paths, name="o/a"):
    return [p for p in paths if p.startswith(f"/repos/{name}/")]


def stored(conn):
    """GitHub 저장소마다 저장된 원문과 버전(이름순)."""
    rows = conn.execute(
        "SELECT external_id, body, tag FROM item "
        "LEFT JOIN document ON document.item_id = item.id "
        "LEFT JOIN item_version ON item_version.item_id = item.id "
        "WHERE source = 'github' ORDER BY external_id"
    )
    return [tuple(row) for row in rows]


def changed(**over):
    return httpx.Response(200, json={**repo("o/a"), **over})


@pytest.mark.parametrize(
    "info",
    [
        changed(private=True, visibility="private"),
        changed(private=True, visibility="internal"),
        changed(private=None),
        changed(archived=True),
        changed(fork=True),
        httpx.Response(404),
        httpx.Response(451),
    ],
    ids=["private", "internal", "unknown", "archived", "fork", "deleted", "blocked"],
)
def test_pending_repository_that_left_is_not_read(conn, online, monkeypatch, info):
    """미뤄 둔 저장소가 그 사이 수집 대상에서 빠졌으면 README와 릴리스를 요청하지 않는다."""
    half_done(conn, online)

    at(monkeypatch, LATER)
    paths = online("github", secret_api("o/b", info=info))
    report = run_sync(conn)
    assert "/repos/o/a" in paths and detail_calls(paths) == []
    assert tuple(item(conn, "o/a"))[1:] == (
        LATER,
        "# o/a",
        None,
    )  # 저장한 원문은 그대로
    assert tuple(item(conn, "o/b"))[1:] == (LATER, "# o/b", "v1.0.0")
    assert stored(conn) == [("o/a", "# o/a", None), ("o/b", "# o/b", "v1.0.0")]
    assert (report.status, by_source(report)["github"].error) == ("ok", None)

    # 조회를 마친 것으로 적었으므로 다음 실행의 상세 조회는 다시 묻지 않는다. 지표 갱신이
    # 저장소 정보를 볼 수는 있지만(§3.1), README와 릴리스는 끝내 요청하지 않는다.
    at(monkeypatch, "2026-12-17T05:00:00Z")
    paths = online("github", secret_api("o/b", info=info))
    run_sync(conn)
    assert detail_calls(paths) == []
    assert stored(conn) == [("o/a", "# o/a", None), ("o/b", "# o/b", "v1.0.0")]


def test_private_readme_is_not_stored_after_a_rate_limited_run(
    conn, online, monkeypatch
):
    """리뷰의 재현 절차: 첫 실행은 README에서 한도, 다음 실행의 검색에는 없고 비공개다."""
    online(
        "github",
        github_api("o/a", readme=lambda name: limited("2026-12-17T03:10:00Z")),
    )
    run_sync(conn)
    assert tuple(item(conn, "o/a"))[1:] == (None, None, None)

    at(monkeypatch, LATER)
    private = changed(private=True, visibility="private")
    paths = online("github", secret_api(info=private))
    report = run_sync(conn)
    assert detail_calls(paths) == []
    assert stored(conn) == [("o/a", None, None)]
    assert report.status == "ok"


def test_pending_repository_still_public_is_read_after_the_check(
    conn, online, monkeypatch
):
    half_done(conn, online)
    at(monkeypatch, LATER)
    paths = online("github", github_api("o/b"))
    report = run_sync(conn)
    # 확인이 먼저다. 그 뒤의 요청은 지표 갱신의 것이다(§3.1).
    assert [p for p in paths if p.startswith("/repos/o/a")][:3] == [
        "/repos/o/a",
        "/repos/o/a/readme",
        "/repos/o/a/releases/latest",
    ]
    assert tuple(item(conn, "o/a"))[1:] == (LATER, "# o/a", "v1.0.0")
    assert report.status == "ok"


def test_repository_seen_in_this_search_is_not_checked_twice(conn, online, monkeypatch):
    half_done(conn, online)
    at(monkeypatch, LATER)
    paths = online("github", github_api("o/a"))
    run_sync(conn)
    assert [p for p in paths if p.startswith("/repos/")] == [
        "/repos/o/a/readme",
        "/repos/o/a/releases/latest",
    ]
    assert item(conn, "o/a")["tag"] == "v1.0.0"


@pytest.mark.parametrize(
    ("info", "error"),
    [
        (httpx.Response(500), "github: HTTP 500"),
        (httpx.Response(401), "github: HTTP 401"),
        (httpx.Response(200, json=["odd"]), "github: unexpected response format"),
        (httpx.Response(200, text="<html>"), "github: invalid JSON response"),
    ],
    ids=["outage", "bad token", "odd json", "not json"],
)
def test_pending_repository_waits_when_the_check_fails(
    conn, online, monkeypatch, info, error
):
    """확인하지 못하면 README와 릴리스를 요청하지 않고, 다음 실행에서 다시 확인한다."""
    half_done(conn, online)
    at(monkeypatch, LATER)
    paths = online("github", secret_api("o/b", info=info))
    report = run_sync(conn)
    part = by_source(report)["github"]
    assert detail_calls(paths) == []
    assert tuple(item(conn, "o/a"))[1:] == (None, "# o/a", None)
    assert (report.status, part.state, part.error) == ("partial", "partial", error)
    assert item(conn, "o/b")["tag"] == "v1.0.0"

    at(monkeypatch, "2026-12-17T05:00:00Z")
    online("github", github_api("o/b"))
    assert run_sync(conn).status == "ok"
    assert tuple(item(conn, "o/a"))[1:] == ("2026-12-17T05:00:00Z", "# o/a", "v1.0.0")


def test_rate_limit_during_the_check_is_respected(conn, online, monkeypatch):
    half_done(conn, online)
    at(monkeypatch, LATER)
    reset = "2026-12-17T04:40:00Z"
    paths = online("github", secret_api("o/b", info=limited(reset)))
    report = run_sync(conn)
    part = by_source(report)["github"]
    assert [p for p in paths if p.startswith("/repos/")] == ["/repos/o/a"]
    assert (part.state, part.limited) == ("partial", True)
    assert state(conn, "github")[1] >= reset
    assert tuple(item(conn, "o/a"))[1:] == (None, "# o/a", None)
    assert item(conn, "o/b")["detail_checked_at"] is None  # 남은 조회도 멈춘다

    paths.clear()
    at(monkeypatch, "2026-12-17T04:30:00Z")
    assert by_source(run_sync(conn))["github"].state == "waiting"
    assert paths == []

    at(monkeypatch, "2026-12-17T04:41:00Z")
    paths = online("github", github_api("o/b"))
    assert run_sync(conn).status == "ok"
    assert "/repos/o/a" in paths and "/repos/o/b" not in paths
    assert item(conn, "o/a")["tag"] == item(conn, "o/b")["tag"] == "v1.0.0"


# --- 마지막 응답에서 한도를 다 쓴 실행(client.next_allowed_at()) ---


def test_limit_used_up_by_a_successful_run(conn, online, monkeypatch):
    """모두 받았으므로 상태는 ok지만, 재개 시각 전에는 그 출처를 부르지 않는다."""
    reset = "2026-12-17T03:40:00Z"
    last_one = httpx.Response(
        200, json={"tag_name": "v1.0.0"}, headers=limit_headers(reset)
    )
    paths = online("github", github_api("o/a", release=lambda name: last_one))
    report = run_sync(conn)
    part = by_source(report)["github"]
    assert (report.status, part.state, part.error) == ("ok", "ok", None)
    assert json.loads(run_row(conn)["errors"]) == {}
    assert item(conn, "o/a")["tag"] == "v1.0.0"
    last, resume_at, offset = state(conn, "github")
    assert last == NOW and resume_at >= reset

    paths.clear()
    at(monkeypatch, "2026-12-17T03:30:00Z")
    report = run_sync(conn)
    part = by_source(report)["github"]
    assert (report.status, part.state, part.resume_at) == (
        "partial",
        "waiting",
        resume_at,
    )
    assert paths == []
    assert state(conn, "github") == (last, resume_at, offset)

    at(monkeypatch, "2026-12-17T03:41:00Z")
    online("github", github_api("o/a"))
    assert run_sync(conn).status == "ok"
    assert state(conn, "github")[:2] == ("2026-12-17T03:41:00Z", None)


def test_later_of_the_two_resume_times_is_kept(conn, online):
    """검색 한도가 상세 조회 한도보다 늦게 풀리면 늦은 쪽을 적는다."""
    found = {"items": [repo("o/a")]}
    last_query = httpx.Response(
        200, json=found, headers=limit_headers("2026-12-17T03:50:00Z")
    )
    answers = iter([*(httpx.Response(200, json=found) for _ in range(4)), last_query])
    online(
        "github",
        github_api(
            search=lambda: next(answers),
            readme=lambda name: limited("2026-12-17T03:10:00Z"),
        ),
    )
    report = run_sync(conn)
    assert by_source(report)["github"].limited
    assert state(conn, "github")[1] >= "2026-12-17T03:50:00Z"
    assert item(conn, "o/a")["detail_checked_at"] is None


def test_failed_source_still_keeps_the_resume_time(conn, online):
    online(
        "arxiv",
        lambda r: httpx.Response(
            200, text="not xml", headers=limit_headers("2026-12-17T03:50:00Z")
        ),
    )
    report = run_sync(conn)
    assert by_source(report)["arxiv"].state == "failed"
    assert count(conn, "arxiv") == 0
    last, resume_at, _ = state(conn, "arxiv")
    assert last is None
    assert resume_at >= "2026-12-17T03:50:00Z"


def test_interrupted_source_still_keeps_the_resume_time(conn, online):
    """Ctrl+C로 멈춰도 서버가 이미 알려 준 재개 시각은 지킨다."""

    def stop(name):
        raise KeyboardInterrupt

    def search():
        headers = limit_headers("2026-12-17T03:50:00Z")
        return httpx.Response(200, json={"items": [repo("o/a")]}, headers=headers)

    answers = iter([httpx.Response(200, json={"items": []}) for _ in range(4)])
    online(
        "github",
        github_api(search=lambda: next(answers, None) or search(), readme=stop),
    )
    with pytest.raises(KeyboardInterrupt):
        run_sync(conn)
    last, resume_at, offset = state(conn, "github")
    assert (last, offset) == (None, 0)
    assert resume_at >= "2026-12-17T03:50:00Z"
    assert count(conn, "github") == 0


# --- 출처 장애 ---


@pytest.mark.parametrize("source", SOURCES)
def test_failed_source_writes_nothing_and_others_continue(
    conn, online, monkeypatch, source
):
    run_sync(conn)
    before = (state(conn, source), count(conn, source))
    if source in ("github", "huggingface"):
        # 검색 질의의 위치만 실패한 질의 하나를 지나간다. 다음 실행이 또 막히지 않게 한다.
        (last, resume_at, offset), saved = before
        total = len(COLLECTORS[source].build_queries(watch.search_terms(conn)))
        before = ((last, resume_at, (offset + 1) % total), saved)
    points = conn.execute(
        "SELECT count(*) FROM metric_snapshot JOIN item ON item.id = item_id "
        "WHERE source = ?",
        (source,),
    ).fetchone()[0]
    at(monkeypatch, "2026-12-18T03:00:00Z")
    monkeypatch.setenv("EXPANDRA_FIXTURE_SET", "day2")
    online(source, lambda r: httpx.Response(500))
    report = run_sync(conn)
    states = {s.source: s.state for s in report.sources}
    assert states == {s: "failed" if s == source else "ok" for s in SOURCES}
    assert by_source(report)[source].last_success_at == NOW
    assert (state(conn, source), count(conn, source)) == before
    assert (
        conn.execute(
            "SELECT count(*) FROM metric_snapshot JOIN item ON item.id = item_id "
            "WHERE source = ?",
            (source,),
        ).fetchone()[0]
        == points
    )
    row = run_row(conn)
    assert row["status"] == "partial"
    assert json.loads(row["errors"]) == {source: f"{source}: HTTP 500"}
    assert source not in json.loads(row["counts"])
    for other in set(SOURCES) - {source}:
        assert state(conn, other)[0] == "2026-12-18T03:00:00Z"


def test_every_source_failed(conn, online):
    for source in SOURCES:
        online(source, lambda r: httpx.Response(503))
    assert run_sync(conn).status == "failed"
    assert run_row(conn)["status"] == "failed"
    # 실패한 첫 질의의 다음 위치만 남는다. 질의를 돌려 쓰지 않는 출처는 행도 없다.
    assert {source: state(conn, source) for source in SOURCES} == {
        "github": (None, None, 1),
        "huggingface": (None, None, 1),
        "arxiv": None,
        "hackernews": None,
    }


def test_rejected_queries_move_on_without_counting_as_success(conn, online):
    online("github", lambda r: httpx.Response(422))
    report = run_sync(conn)
    assert by_source(report)["github"].state == "failed"
    last, resume_at, offset = state(conn, "github")
    assert (last, resume_at) == (None, None)
    assert offset > 0


def test_rejected_source_does_not_write_details(conn, online, monkeypatch):
    """질의가 모두 거절돼 실패한 출처는 미뤄 둔 상세 조회도 하지 않는다."""
    down = github_api("o/a", readme=lambda name: httpx.Response(500))
    online("github", down)
    run_sync(conn)
    at(monkeypatch, "2026-12-17T04:00:00Z")
    paths = online("github", github_api(search=lambda: httpx.Response(422)))
    report = run_sync(conn)
    assert by_source(report)["github"].state == "failed"
    assert set(paths) == {"/search/repositories"}
    assert item(conn, "o/a")["detail_checked_at"] is None


def test_run_fails_when_every_called_source_failed(conn, online, monkeypatch):
    """부르지 않은 arXiv(오늘 이미 받음)는 성공으로 치지 않는다."""
    run_sync(conn)
    at(monkeypatch, "2026-12-17T04:00:00Z")
    for source in ("github", "huggingface", "hackernews"):
        online(source, lambda r: httpx.Response(503))
    report = run_sync(conn)
    assert by_source(report)["arxiv"].state == "today"
    assert report.status == run_row(conn)["status"] == "failed"


def test_unexpected_error_text_is_not_logged(conn, monkeypatch, caplog):
    received = "text from a response"

    def broken(*args):
        raise RuntimeError(received)

    monkeypatch.setattr(watch, "save_items", broken)
    with caplog.at_level("DEBUG"):
        run_sync(conn)
    assert "in broken" in caplog.text  # 어디서 났는지는 남긴다
    assert received not in caplog.text


def test_one_source_is_saved_in_one_transaction(conn, monkeypatch):
    """저장하다 실패하면 항목과 출처 상태가 함께 되돌아간다."""
    real = watch.save_items

    def broken(conn, source, *rest):
        saved = real(conn, source, *rest)
        if source == "huggingface":
            raise RuntimeError("secret text from a response")
        return saved

    monkeypatch.setattr(watch, "save_items", broken)
    report = run_sync(conn)
    assert by_source(report)["huggingface"].state == "failed"
    assert count(conn, "huggingface") == 0
    assert state(conn, "huggingface") is None
    assert json.loads(run_row(conn)["errors"]) == {
        "huggingface": "huggingface: RuntimeError"
    }
    assert count(conn, "arxiv") > 0


@pytest.mark.parametrize("error", [sqlite3.OperationalError("disk full"), KeyError()])
def test_state_and_items_roll_back_together(conn, monkeypatch, error):
    """DB 오류는 출처 실패가 아니라 실행 전체의 오류다. 먼저 저장한 출처는 남는다."""
    real = watch.save_items

    def broken(conn, source, *rest):
        saved = real(conn, source, *rest)
        if source == "huggingface":
            raise error
        return saved

    monkeypatch.setattr(watch, "save_items", broken)
    if isinstance(error, sqlite3.Error):
        with pytest.raises(sqlite3.OperationalError):
            run_sync(conn)
        assert state(conn, "arxiv") is None  # 뒤의 출처는 하지 않았다
        assert run_row(conn)["finished_at"]
    else:
        run_sync(conn)
    assert run_row(conn)["status"] == "partial"
    assert count(conn, "huggingface") == 0
    assert state(conn, "github")[0] == NOW
    monkeypatch.setattr(watch, "save_items", real)
    assert run_sync(conn) is not None  # 잠금이 풀려 있다


def test_interrupted_run_is_recorded_and_lock_released(conn, online, tmp_path):
    def stop(request):
        raise KeyboardInterrupt

    online("arxiv", stop)
    with pytest.raises(KeyboardInterrupt):
        run_sync(conn)
    row = run_row(conn)
    assert row["status"] == "partial" and row["finished_at"]
    assert count(conn, "github") > 0
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


def test_run_left_by_a_killed_process_is_closed(conn):
    with conn:
        conn.execute(
            "INSERT INTO sync_run (started_at, status) VALUES (?, 'running')", (NOW,)
        )
    run_sync(conn)
    rows = conn.execute("SELECT status, finished_at FROM sync_run ORDER BY id")
    assert [tuple(r) for r in rows] == [("failed", NOW), ("ok", NOW)]


def test_token_and_search_terms_stay_out_of_records(conn, online, monkeypatch, caplog):
    monkeypatch.setenv("EXPANDRA_GITHUB_TOKEN", TOKEN)

    def handler(request):
        raise httpx.ConnectError(f"{request.url} {TOKEN}")

    online("github", handler)
    with caplog.at_level("DEBUG"):
        run_sync(conn)
    error = json.loads(run_row(conn)["errors"])["github"]
    for text in (error, caplog.text):
        assert TOKEN not in text
        assert "topic:" not in text and "topic%3A" not in text


# --- 주기와 하루 한 번 ---


def test_arxiv_is_not_called_twice_on_one_day(conn, online, monkeypatch):
    run_sync(conn)
    paths = online("arxiv", lambda r: httpx.Response(500))
    before = state(conn, "arxiv")
    at(monkeypatch, "2026-12-17T23:59:00Z")
    report = run_sync(conn)
    assert report.status == "ok"
    assert by_source(report)["arxiv"].state == "today"
    assert paths == []
    assert state(conn, "arxiv") == before
    row = run_row(conn)
    assert "arxiv" not in json.loads(row["counts"])
    at(monkeypatch, "2026-12-18T00:01:00Z")
    assert by_source(run_sync(conn))["arxiv"].state == "failed"
    assert paths


def last_success(conn):
    return {state(conn, source)[0] for source in ("github", "huggingface")}


def test_cycle_collects_only_due_sources(conn, monkeypatch):
    run_cycle(conn, interval_min=60)
    assert last_success(conn) == {NOW}
    at(monkeypatch, "2026-12-17T03:30:00Z")
    run_id = run_cycle(conn, interval_min=60)
    assert last_success(conn) == {NOW}
    row = run_row(conn)
    assert (row["id"], row["status"], row["counts"]) == (run_id, "ok", "{}")
    at(
        monkeypatch, "2026-12-17T03:59:58Z"
    )  # 몇 초 일찍 깨어나도 한 주기를 거르지 않는다
    run_cycle(conn, interval_min=60)
    assert last_success(conn) == {"2026-12-17T03:59:58Z"}


def test_cycle_reads_the_saved_interval(conn, monkeypatch, caplog):
    set_setting(conn, "interval.default", "60")
    run_cycle(conn)
    at(monkeypatch, "2026-12-17T03:30:00Z")
    run_cycle(conn)
    assert last_success(conn) == {NOW}
    run_cycle(conn, interval_min=30)  # 이번 실행에만 쓰는 값
    assert last_success(conn) == {"2026-12-17T03:30:00Z"}
    at(monkeypatch, "2026-12-17T03:31:00Z")
    set_setting(conn, "interval.default", "soon")
    run_cycle(conn)
    assert last_success(conn) == {"2026-12-17T03:31:00Z"}
    assert "탐색 주기" in caplog.text


def test_source_that_failed_is_due_again_at_once(conn, online):
    online("huggingface", lambda r: httpx.Response(500))
    run_cycle(conn, interval_min=60)
    online("huggingface", lambda r: httpx.Response(200, json=[]))
    run_cycle(conn, interval_min=60)
    assert state(conn, "huggingface")[0] == NOW


def test_clock_moved_back_does_not_stop_collection(conn, monkeypatch):
    run_cycle(conn, interval_min=60)
    at(monkeypatch, "2026-12-10T03:00:00Z")
    run_cycle(conn, interval_min=60)
    assert last_success(conn) == {"2026-12-10T03:00:00Z"}


# --- 화면 ---


def test_command_shows_each_source(conn):
    result = invoke("sync")
    assert result.exit_code == 0
    for name in ("GitHub", "Hugging Face", "arXiv", "Hacker News"):
        assert f"{name}: 수집 중" in result.output
    assert "수집을 마쳤습니다" in result.output
    assert run_row(conn)["status"] == "ok"


def test_command_while_another_collection_runs(conn, tmp_path):
    held = lock.acquire(tmp_path / "expandra.db")
    try:
        result = invoke("sync")
    finally:
        held.release()
    assert result.exit_code == 1
    assert "다른 수집이 실행 중" in result.output
    assert conn.execute("SELECT count(*) FROM sync_run").fetchone()[0] == 0


def test_command_shows_what_remains_of_a_failed_source(conn, online):
    run_sync(conn)
    kept = count(conn, "github")
    online("github", lambda r: httpx.Response(500))
    result = invoke("sync", lang="en")
    assert result.exit_code == 0
    local = f"{parse_utc(NOW).astimezone():%Y-%m-%d %H:%M}"
    assert "GitHub: could not collect. (github: HTTP 500)" in result.output
    assert f"Last success: {local}. The {kept} saved items" in result.output
    assert "only part of the sources" in result.output


def test_command_shows_the_resume_time(conn, online):
    online("github", lambda r: limited("2026-12-17T04:30:00Z"))
    first, second = invoke("sync"), invoke("sync")
    assert (first.exit_code, second.exit_code) == (0, 0)
    resume = f"{parse_utc('2026-12-17T04:30:00Z').astimezone():%Y-%m-%d %H:%M}"
    assert f"나머지는 {resume}" in first.output
    assert f"건너뜁니다. {resume}부터" in second.output
    assert "마지막 성공: 없음. 저장된 자료가 없습니다." in second.output


def test_resume_time_is_never_shown_early(conn, online):
    """화면은 분까지만 보이므로 올려서 보인다."""
    online("github", lambda r: limited("2026-12-17T04:30:20Z"))
    result = invoke("sync")
    shown = f"{parse_utc('2026-12-17T04:31:00Z').astimezone():%Y-%m-%d %H:%M}"
    assert f"나머지는 {shown}" in result.output


def test_command_when_everything_fails(online):
    for source in SOURCES:
        online(source, lambda r: httpx.Response(500))
    result = invoke("sync")
    assert result.exit_code == 2
    assert "네트워크 연결을 확인" in result.output
