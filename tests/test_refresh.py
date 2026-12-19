"""지표 순환 갱신(협업 문서 §3.1 "지표 기록과 갱신"): `refresh_source()`부터 DB까지.

실제 네트워크는 쓰지 않는다. 정해 둔 응답을 주거나 저장본(§4.8)을 읽는다.
"""

import sqlite3

import httpx
import make_api_fixtures as fixtures
import pytest

from expandra.collect import Candidate, Detail, Document, Release, github
from expandra.collect.http import SourceClient
from expandra.common.timeutil import now_utc, parse_utc
from expandra.monitor import refresh
from expandra.monitor.refresh import RefreshReport, refresh_source
from expandra.monitor.watch import run_sync
from expandra.refine.merge import save_items
from expandra.store.db import connect

OLD = "2026-12-16T03:00:00Z"  # 지난 실행
NOW = "2026-12-17T03:00:00Z"  # 이번 실행
HOUR = NOW[:13]


def at(monkeypatch, when):
    monkeypatch.setenv("EXPANDRA_NOW", when)


@pytest.fixture(autouse=True)
def assumed_relevant(monkeypatch):
    """수집기의 단위 시험에서는 주어진 가상 기술을 모두 관심 대상으로 가정한다."""
    monkeypatch.setattr(
        "expandra.monitor.refresh.filter_relevant", lambda conn, ids: ids
    )


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    at(monkeypatch, NOW)


@pytest.fixture
def conn():
    conn = connect()
    yield conn
    conn.close()


class Api:
    """가짜 GitHub · HF · HN API. `answers`는 항목 이름 → 응답(없으면 정상 응답).

    `release`는 저장소 이름 → 태그나 응답이다. `during`은 요청마다 부른다.
    """

    def __init__(
        self,
        source="github",
        answers=None,
        release=None,
        during=None,
        sleep=lambda sec: None,
    ):
        self.source = source
        self.answers = answers or {}
        self.release = release or {}
        self.during = during
        self.asked: list[str] = []  # 지표를 물어본 항목
        self.released: list[str] = []  # 릴리스를 물어본 저장소
        self.client = SourceClient(
            source,
            offline=False,
            transport=httpx.MockTransport(self.handle),
            sleep=sleep,
            clock=lambda: parse_utc(now_utc()).timestamp(),
        )

    def handle(self, request):
        if self.during is not None:
            self.during()
        path = request.url.path
        if self.source == "hackernews":
            name = path.removeprefix("/v0/item/").removesuffix(".json")
            body = {"type": "story", "title": "An LLM", "score": 9, "descendants": 4}
        elif self.source == "huggingface":
            name = path.removeprefix("/api/models/")
            body = {"id": name, "downloads": 5, "downloadsAllTime": 50, "likes": 2}
        else:
            name = "/".join(path.split("/")[2:4])
            if path.endswith("/releases/latest"):
                self.released.append(name)
                answer = self.release.get(name, httpx.Response(404))
                if isinstance(answer, httpx.Response):
                    return answer
                return httpx.Response(200, json={"tag_name": answer})
            body = repo(name)
        self.asked.append(name)
        answer = self.answers.get(name, body)
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=answer)

    def run(self, conn):
        return refresh_source(conn, self.client, self.source, now_utc())


def repo(name, stars=200, **over):
    data = {
        "full_name": name,
        "stargazers_count": stars,
        "forks_count": 20,
        "private": False,
        "visibility": "public",
    }
    return {**data, **over}


def exhausted(when):
    reset = str(int(parse_utc(when).timestamp()))
    return {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}


def limited(when="2026-12-17T03:30:00Z"):
    return httpx.Response(403, headers=exhausted(when))


def moved(name):
    return httpx.Response(301, headers={"location": f"https://api.github.com/{name}"})


METRICS = {
    "github": {"stars": 100, "forks": 10},
    "huggingface": {"likes": 1},
    "hackernews": {"points": 1},
}


def add(conn, *names, source="github", seen=OLD, checked=OLD, release=None):
    """저장된 항목. `checked`가 None이면 상세 조회를 아직 못 했다."""
    found = [
        Candidate(
            source, n, f"https://x.test/{n}", n, seen, metrics=dict(METRICS[source])
        )
        for n in names
    ]
    details = {}
    if checked is not None and source != "hackernews":
        tag = Release(release, None, None) if release else None
        details = {n: Detail(checked, Document("readme", n), tag) for n in names}
    with conn:
        save_items(conn, source, found, details)


def numbered(count, start=0):
    return [f"o/r{i:02}" for i in range(start, start + count)]


def row(conn, name):
    return conn.execute("SELECT * FROM item WHERE external_id = ?", (name,)).fetchone()


def history(conn, name, column="stars"):
    return [
        tuple(r)
        for r in conn.execute(
            f"SELECT captured_at, {column} FROM metric_snapshot WHERE item_id = ? "
            "ORDER BY captured_at",
            (row(conn, name)["id"],),
        )
    ]


def tags(conn, name):
    return [
        r["tag"]
        for r in conn.execute(
            "SELECT tag FROM item_version WHERE item_id = ?", (row(conn, name)["id"],)
        )
    ]


def state(conn, source="github"):
    found = conn.execute(
        "SELECT refresh_hour, refresh_count, resume_at FROM source_state "
        "WHERE source = ?",
        (source,),
    ).fetchone()
    return None if found is None else tuple(found)


def dump(conn):
    return "\n".join(conn.iterdump())


# --- 저장 ---


def test_github_metrics_and_release_are_saved(conn):
    add(conn, "o/r", release="v1.0.0")
    report = Api(release={"o/r": "v1.1.0"}).run(conn)
    tech_id = row(conn, "o/r")["tech_id"]
    assert report == RefreshReport("github", 1, [(tech_id, "v1.1.0")])
    assert history(conn, "o/r") == [(OLD, 100), (NOW, 200)]
    assert tags(conn, "o/r") == ["v1.0.0", "v1.1.0"]
    assert row(conn, "o/r")["last_seen"] == row(conn, "o/r")["detail_checked_at"] == NOW
    body = conn.execute("SELECT body, fetched_at FROM document").fetchone()
    assert tuple(body) == ("o/r", OLD)  # README는 다시 받지 않고, 지우지도 않는다
    assert state(conn) == (HOUR, 1, None)
    assert not conn.in_transaction


@pytest.mark.parametrize(
    ("source", "name", "column", "expected"),
    [
        ("huggingface", "o/m", "downloads_total", [(OLD, None), (NOW, 50)]),
        ("hackernews", "41", "points", [(OLD, 1), (NOW, 9)]),
    ],
)
def test_other_sources(conn, source, name, column, expected):
    add(conn, name, source=source)
    assert Api(source).run(conn) == RefreshReport(source, 1)
    assert history(conn, name, column) == expected
    assert state(conn, source) == (HOUR, 1, None)


def test_arxiv_is_never_refreshed(conn):
    paper = Candidate("arxiv", "2612.00001", "https://x.test", "T", OLD)
    with conn:
        save_items(conn, "arxiv", [paper])
    before = dump(conn)
    with SourceClient("arxiv", offline=True) as client:
        assert refresh_source(conn, client, "arxiv", NOW) == RefreshReport("arxiv")
    assert dump(conn) == before


def test_unobserved_values_are_not_written(conn):
    add(conn, "o/some", "o/none", "o/fail")
    some, none = repo("o/some"), repo("o/none")
    del some["forks_count"], none["forks_count"], none["stargazers_count"]
    failure = httpx.Response(500)
    report = Api(answers={"o/some": some, "o/none": none, "o/fail": failure}).run(conn)
    assert history(conn, "o/some", "forks") == [(OLD, 10), (NOW, None)]
    # 값이 하나도 없거나 실패하면 이전 값을 새 관측으로 다시 쓰지 않는다.
    assert history(conn, "o/none") == history(conn, "o/fail") == [(OLD, 100)]
    assert report.error == "github: HTTP 500" and report.refreshed == 2


def test_nothing_to_refresh_writes_nothing(conn):
    before = dump(conn)
    api = Api()
    assert api.run(conn) == RefreshReport("github")
    assert dump(conn) == before and api.asked == []


# --- 새 버전 ---


def test_release_of_a_never_checked_repository_is_not_new(conn):
    """§3.1 "미룬 조회": 처음 받은 릴리스는 알리지 않고, README 조회는 여전히 남아 있다."""
    add(conn, "o/r", checked=None)
    report = Api(release={"o/r": "v1.0.0"}).run(conn)
    assert report.new_versions == [] and tags(conn, "o/r") == ["v1.0.0"]
    assert row(conn, "o/r")["detail_checked_at"] is None


def test_release_first_checked_in_this_run_is_not_new(conn):
    # 지난 실행에서 미룬 상세 조회를 이번 실행이 마쳤다. 검색에는 나오지 않았다.
    add(conn, "o/late", checked=NOW, release="v1.0.0")
    add(conn, "o/known", release="v1.0.0")
    report = Api(release={"o/late": "v1.1.0", "o/known": "v1.1.0"}).run(conn)
    assert report.new_versions == [(row(conn, "o/known")["tech_id"], "v1.1.0")]
    assert tags(conn, "o/late") == ["v1.0.0", "v1.1.0"]


def test_known_release_is_not_new_again(conn, monkeypatch):
    add(conn, "o/r", release="v1.0.0")
    assert Api(release={"o/r": "v1.0.0"}).run(conn).new_versions == []
    at(monkeypatch, "2026-12-17T04:00:00Z")
    assert len(Api(release={"o/r": "v1.1.0"}).run(conn).new_versions) == 1
    at(monkeypatch, "2026-12-17T05:00:00Z")
    assert Api(release={"o/r": "v1.1.0"}).run(conn).new_versions == []


# --- 고르기 ---


def test_oldest_observation_first(conn):
    for name, when in (
        ("o/new", "2026-12-16T09:00:00Z"),
        ("o/old", "2026-12-14T09:00:00Z"),
        ("o/mid", "2026-12-15T09:00:00Z"),
    ):
        add(conn, name, seen=when, checked=when)
    api = Api()
    api.run(conn)
    assert api.asked == ["o/old", "o/mid", "o/new"]


def test_popular_repository_still_gets_its_release_checked(conn):
    """검색에 자주 나와 지표가 최신이어도, 릴리스를 확인한 지 오래면 앞에 온다."""
    add(conn, "o/a")
    add(conn, "o/popular", seen="2026-12-16T23:00:00Z", checked="2026-12-10T00:00:00Z")
    api = Api()
    api.run(conn)
    assert api.asked == ["o/popular", "o/a"]


def test_repositories_with_releases_come_first_among_equals(conn):
    add(conn, "o/a", "o/b")
    add(conn, "o/c", release="v1")
    api = Api()
    api.run(conn)
    assert api.asked == ["o/c", "o/a", "o/b"]


@pytest.mark.parametrize(
    ("source", "found", "other"),
    [("huggingface", "o/1", "o/2"), ("hackernews", "1", "2")],
)
def test_items_found_in_this_run_are_skipped(conn, source, found, other):
    add(conn, found, source=source, seen=NOW)
    add(conn, other, source=source)
    api = Api(source)
    assert api.run(conn).refreshed == 1 and api.asked == [other]


def test_repository_found_in_this_run_only_gets_its_release(conn):
    """§8.2 3번: 검색에 다시 나온 저장소의 새 릴리스도 찾는다. 지표는 또 묻지 않는다."""
    add(conn, "o/found", seen=NOW, release="v1.0.0")
    api = Api(release={"o/found": "v1.1.0"})
    report = api.run(conn)
    assert api.asked == [] and api.released == ["o/found"]
    assert report.new_versions == [(row(conn, "o/found")["tech_id"], "v1.1.0")]
    assert history(conn, "o/found") == [(NOW, 100)]
    assert row(conn, "o/found")["detail_checked_at"] == NOW
    # 같은 실행에서 다시 불러도 할 일이 없다
    assert api.run(conn) == RefreshReport("github")


@pytest.mark.parametrize("checked", [NOW, None])
def test_found_and_checked_or_deferred_in_this_run_is_skipped(conn, checked):
    add(conn, "o/new", seen=NOW, checked=checked)
    api = Api()
    assert api.run(conn) == RefreshReport("github")
    assert api.asked == api.released == []


def test_only_relevant_technologies(conn, monkeypatch):
    add(conn, "o/yes", "o/no")
    add(conn, "o/found", seen=NOW, checked=NOW)
    wanted = row(conn, "o/yes")["tech_id"]
    given = []

    def only_one(conn, tech_ids):
        given.extend(tech_ids)
        return [wanted, 9999]

    monkeypatch.setattr(refresh, "filter_relevant", only_one)
    api = Api()
    assert api.run(conn).refreshed == 1 and api.asked == ["o/yes"]
    assert given == sorted([wanted, row(conn, "o/no")["tech_id"]])
    # 프로필이 없거나 실패하면 []가 온다(§4.4)
    monkeypatch.setattr(refresh, "filter_relevant", lambda conn, ids: [])
    assert api.run(conn) == RefreshReport("github")


# --- 시간당 10건 ---


def test_hourly_limit_across_runs_and_the_next_hour(conn, monkeypatch):
    names = numbered(25)
    add(conn, *names)
    first = Api()
    assert first.run(conn).refreshed == 10 and first.asked == names[:10]
    assert state(conn) == (HOUR, 10, None)
    at(monkeypatch, "2026-12-17T03:59:59Z")
    second = Api()
    assert second.run(conn) == RefreshReport("github") and second.asked == []
    at(monkeypatch, "2026-12-17T04:00:00Z")
    third = Api()
    assert third.run(conn).refreshed == 10 and third.asked == names[10:20]
    assert state(conn) == ("2026-12-17T04", 10, None)


def test_second_run_uses_what_is_left_of_the_hour(conn, monkeypatch):
    add(conn, *numbered(4))
    assert Api().run(conn).refreshed == 4
    at(monkeypatch, "2026-12-17T03:30:00Z")
    add(conn, *numbered(10, start=4))
    api = Api()
    assert api.run(conn).refreshed == 6 and state(conn) == (HOUR, 10, None)
    assert api.asked == numbered(6, start=4)


def test_each_source_has_its_own_limit(conn):
    add(conn, *numbered(12))
    add(conn, *numbered(12), source="huggingface")
    assert Api().run(conn).refreshed == 10
    assert Api("huggingface").run(conn).refreshed == 10


def test_requests_that_gave_nothing_count_too(conn):
    names = numbered(12)
    add(conn, *names)
    broken = {names[0]: httpx.Response(404), names[1]: httpx.Response(500)}
    api = Api(answers=broken)
    assert api.run(conn).refreshed == 8
    assert set(api.asked) == set(names[:10])
    assert state(conn) == (HOUR, 10, None)


def test_search_state_is_kept(conn):
    with conn:
        conn.execute(
            "INSERT INTO source_state (source, last_success_at, query_offset) "
            "VALUES ('github', ?, 5)",
            (OLD,),
        )
    add(conn, "o/r")
    Api().run(conn)
    saved = conn.execute("SELECT last_success_at, query_offset FROM source_state")
    assert tuple(saved.fetchone()) == (OLD, 5) and state(conn) == (HOUR, 1, None)


# --- 늘 실패하는 항목 ---


@pytest.mark.parametrize("status", [404, 500])
@pytest.mark.parametrize("bad", [3, 12])
def test_items_that_never_work_do_not_block_the_rest(conn, monkeypatch, status, bad):
    """맨 앞에 시간당 건수보다 많이 쌓여도 뒤의 항목이 모두 갱신된다."""
    broken = numbered(bad)
    good = [f"z/g{i:02}" for i in range(15)]
    add(conn, *broken, *good)
    answers = {name: httpx.Response(status) for name in broken}
    for hour in range(4, 24):
        at(monkeypatch, f"2026-12-17T{hour:02}:00:00Z")
        api = Api(answers=answers)
        api.run(conn)
        assert len(set(api.asked)) <= 10
    assert all(len(history(conn, name)) > 1 for name in good)
    assert all(history(conn, name) == [(OLD, 100)] for name in broken)


def test_old_names_do_not_block_the_rest(conn, monkeypatch):
    old = numbered(12)
    add(conn, *old, "new/title", "z/good")
    for hour in range(4, 24):
        at(monkeypatch, f"2026-12-17T{hour:02}:00:00Z")
        Api(answers={name: moved("repos/new/title") for name in old}).run(conn)
    assert len(history(conn, "z/good")) > 1 and len(history(conn, "new/title")) > 1


def test_outage_stops_soon(conn):
    names = numbered(20)
    add(conn, *names)
    api = Api(answers={name: httpx.Response(502) for name in names})
    report = api.run(conn)
    # 연달아 3번 실패하면 멈추고, 남은 것으로 한 번만 더 해 본다(상세 조회와 같은 규칙).
    assert len(set(api.asked)) == 6
    assert report == RefreshReport("github", error="github: HTTP 502")
    assert state(conn) == (HOUR, 6, None)


def test_unexpected_error_is_reported_without_its_text(conn, monkeypatch, caplog):
    add(conn, "o/r")

    def broken(*args, **kwargs):
        raise KeyError("secret body")

    monkeypatch.setattr(github, "refresh", broken)
    assert Api().run(conn) == RefreshReport("github", error="github: KeyError")
    assert "secret body" not in caplog.text
    assert state(conn) == (HOUR, 1, None)


# --- 한도 ---


def test_rate_limit_halfway_keeps_what_was_received(conn):
    names = numbered(5)
    add(conn, *names, release="v1.0.0")
    report = Api(
        answers={names[2]: limited()}, release={n: "v1.1.0" for n in names}
    ).run(conn)
    assert report.refreshed == 2 and len(report.new_versions) == 2
    assert report.limited and report.resume_at == "2026-12-17T03:30:00Z"
    assert report.error is None
    assert [len(history(conn, n)) for n in names] == [2, 2, 1, 1, 1]
    assert state(conn) == (HOUR, 2, "2026-12-17T03:30:00Z")


def test_rate_limit_at_the_release_keeps_the_metrics(conn, monkeypatch):
    add(conn, "o/a", "o/b", release="v1.0.0")
    api = Api(release={"o/a": limited()})
    report = api.run(conn)
    assert report.refreshed == 1 and report.limited and api.asked == ["o/a"]
    assert history(conn, "o/a") == [(OLD, 100), (NOW, 200)]
    assert row(conn, "o/a")["detail_checked_at"] == OLD
    # 릴리스를 확인하지 못했으므로 다음에도 앞에 온다. 새 버전을 한 바퀴 늦게 알지 않는다.
    at(monkeypatch, "2026-12-17T04:00:00Z")
    api = Api(release={"o/a": "v1.1.0"})
    assert len(api.run(conn).new_versions) == 1 and api.asked[0] == "o/a"


def test_source_is_not_called_before_the_resume_time(conn, monkeypatch):
    add(conn, "o/r")
    resume_at = "2026-12-17T03:30:00Z"
    with conn:
        conn.execute(
            "INSERT INTO source_state (source, resume_at) VALUES ('github', ?)",
            (resume_at,),
        )
    api = Api()
    before = dump(conn)
    assert api.run(conn) == RefreshReport("github", resume_at=resume_at, limited=True)
    assert api.asked == [] and dump(conn) == before
    at(monkeypatch, resume_at)
    assert api.run(conn).refreshed == 1


def test_limit_used_up_by_the_last_answer(conn):
    add(conn, "o/r")
    last = httpx.Response(404, headers=exhausted("2026-12-17T03:40:00Z"))
    report = Api(release={"o/r": last}).run(conn)
    assert (report.refreshed, report.limited) == (1, False)
    assert report.resume_at == state(conn)[2] == "2026-12-17T03:40:00Z"


def test_interrupt_keeps_the_resume_time(conn):
    """한도 재개를 기다리는 동안(60초 이하) Ctrl+C를 눌렀다."""

    def stop(sec):
        raise KeyboardInterrupt

    names = numbered(2)
    add(conn, *names)
    last = httpx.Response(404, headers=exhausted("2026-12-17T03:00:40Z"))
    with pytest.raises(KeyboardInterrupt):
        Api(release={names[0]: last}, sleep=stop).run(conn)
    # 절반(5건)까지만 맡긴 때다. 여기서는 두 건뿐이었다.
    assert state(conn) == (HOUR, 2, "2026-12-17T03:00:40Z")
    assert history(conn, names[0]) == [(OLD, 100)] and not conn.in_transaction


# --- 비공개, 삭제, 이름 변경 ---


def test_publicity_is_checked_after_the_clock_moved_back(conn):
    """시계가 뒤로 가면 예전 관측이 이번 실행보다 뒤다. 검색에서 본 것으로 치면 안 된다."""
    later = "2026-12-18T03:00:00Z"
    add(conn, "o/hidden", "o/r", seen=later, release="v1.0.0")
    api = Api(
        answers={"o/hidden": repo("o/hidden", private=True)},
        release={"o/hidden": "v2.0.0", "o/r": "v2.0.0"},
    )
    report = api.run(conn)
    assert api.asked == ["o/hidden", "o/r"] and api.released == ["o/r"]
    assert tags(conn, "o/hidden") == ["v1.0.0"]
    assert report.new_versions == [(row(conn, "o/r")["tech_id"], "v2.0.0")]
    assert row(conn, "o/r")["last_seen"] == NOW  # 다음부터는 제 순서로 돈다


@pytest.mark.parametrize(
    "answer",
    [
        repo("o/r", stars=999, private=True, visibility="private", description="비밀"),
        repo("o/r", stars=999, archived=True),
        httpx.Response(404),
    ],
)
def test_repository_no_longer_public(conn, answer):
    """아무것도 새로 저장하지 않고, 릴리스도 묻지 않는다. 예전 자료는 그대로다."""
    add(conn, "o/r", release="v1.0.0")
    before = dump(conn)
    api = Api(answers={"o/r": answer}, release={"o/r": "v2.0.0"})
    assert api.run(conn) == RefreshReport("github") and api.released == []
    with conn:
        conn.execute("DELETE FROM source_state")  # 조회한 건수만 남는다
    assert dump(conn) == before


def test_renamed_repository_stays_the_same_technology(conn):
    add(conn, "old/name", release="v1.0.0")
    tech_id = row(conn, "old/name")["tech_id"]
    report = Api(
        answers={"old/name": moved("repos/new/title")},
        release={"new/title": "v1.1.0"},
    ).run(conn)
    assert report == RefreshReport("github", 1, [(tech_id, "v1.1.0")])
    assert row(conn, "old/name") is None
    item = row(conn, "new/title")
    assert (item["tech_id"], item["url"]) == (tech_id, "https://github.com/new/title")
    assert [stars for _, stars in history(conn, "new/title")] == [100, 200]
    tech = conn.execute("SELECT name, canonical_url FROM tech").fetchall()
    assert [tuple(t) for t in tech] == [("title", "https://github.com/new/title")]


def test_renamed_to_a_repository_that_is_already_stored(conn):
    """검색이 새 이름을 먼저 찾았다. 새 이름의 항목만 갱신하고, 옛 항목에는 쓰지 않는다."""
    add(conn, "old/name", "New/Title", release="v1.0.0")
    report = Api(answers={"old/name": moved("repos/new/title")}).run(conn)
    assert report.refreshed == 1
    assert history(conn, "old/name") == [(OLD, 100)]
    assert row(conn, "old/name")["last_seen"] == OLD
    assert row(conn, "New/Title")["last_seen"] == NOW
    assert conn.execute("SELECT count(*) FROM tech").fetchone()[0] == 2


def test_two_old_names_of_one_repository(conn):
    add(conn, "old/a", "old/b")
    target = moved("repos/new/title")
    report = Api(answers={"old/a": target, "old/b": target}).run(conn)
    assert report.refreshed == 1
    names = conn.execute("SELECT external_id FROM item ORDER BY id").fetchall()
    assert [n[0] for n in names] == ["new/title", "old/b"]


# --- 트랜잭션 ---


def test_no_transaction_is_open_during_requests(conn):
    add(conn, *numbered(3), release="v1.0.0")
    open_during = []
    Api(during=lambda: open_during.append(conn.in_transaction)).run(conn)
    assert open_during == [False] * 6


def test_everything_is_saved_in_one_transaction(conn, monkeypatch):
    add(conn, *numbered(3), release="v1.0.0")
    before = dump(conn)

    def broken(*args):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(refresh, "_write_state", broken)
    with pytest.raises(sqlite3.OperationalError):
        Api(release={"o/r00": "v1.1.0"}).run(conn)
    assert dump(conn) == before and not conn.in_transaction


# --- 저장본(§4.8, §8.2 3번) ---


def use_day(monkeypatch, set_name):
    started_at = fixtures.DAYS[set_name].strftime("%Y-%m-%dT%H:%M:%SZ")
    at(monkeypatch, started_at)
    monkeypatch.setenv("EXPANDRA_FIXTURE_SET", set_name)
    return started_at


def test_day2_finds_the_new_release(conn, monkeypatch):
    """`run_sync()`가 검색을 저장한 뒤 갱신하면서 ko-asr의 v1.1.0을 새 버전으로 찾는다."""
    reports = {}
    for set_name in fixtures.DAYS:
        use_day(monkeypatch, set_name)
        reports[set_name] = run_sync(conn).sources[0]
    first = reports["day1"]  # 모두 방금 찾은 것이다
    assert (first.refreshed, first.refresh_error, first.new_versions) == (0, None, [])
    tech_id = row(conn, "expandra-fixture/ko-asr")["tech_id"]
    assert reports["day2"].new_versions == [(tech_id, "v1.1.0")]
    assert reports["day2"].refreshed > 0
    assert reports["day2"].refresh_error is None


@pytest.mark.parametrize(
    ("source", "name", "column", "numbers"),
    [
        ("github", "expandra-fixture/ko-asr", "stars", [860, 1012]),
        (
            "huggingface",
            "expandra-fixture/ko-asr-model",
            "downloads_total",
            [41200, 43900],
        ),
        ("hackernews", "990000001", "points", [214, 287]),
    ],
)
def test_refresh_fixtures(conn, monkeypatch, source, name, column, numbers):
    """검색을 거치지 않고 저장본만으로 하루 뒤의 값을 읽는다."""
    add(conn, name, source=source, checked=None)
    for set_name in fixtures.DAYS:
        started_at = use_day(monkeypatch, set_name)
        with refresh._COLLECTORS[source].open_client() as client:
            assert refresh_source(conn, client, source, started_at).refreshed == 1
    assert [value for _, value in history(conn, name, column)][-2:] == numbers


def test_private_repository_in_the_fixtures(conn):
    name = f"{fixtures.OWNER}/{fixtures.PRIVATE}"
    add(conn, name)
    with github.open_client() as client:
        assert refresh_source(conn, client, "github", NOW) == RefreshReport("github")
    assert history(conn, name) == [(OLD, 100)]
