"""수집 실행이 지표 갱신(`refresh.py`)을 부르는 규칙(협업 문서 §3.1 "지표 기록과 갱신").

무엇을 몇 건 갱신하는지는 `test_refresh.py`가 본다. 여기서는 언제 부르고, 결과와 실패를 어떻게
기록하고 보이는지를 본다.
"""

import json
import sqlite3

import pytest
from typer.testing import CliRunner

from expandra import cli
from expandra.collect import DetailResult, SearchResult, github
from expandra.collect.http import SourceError
from expandra.common.limits import SOURCES
from expandra.common.timeutil import parse_utc
from expandra.i18n import set_lang
from expandra.monitor import refresh as refresh_module
from expandra.monitor import watch
from expandra.monitor.loop import run_lines
from expandra.monitor.refresh import RefreshReport
from expandra.monitor.screen import source_lines
from expandra.monitor.watch import (
    SourceReport,
    join_errors,
    run_cycle,
    run_sync,
    split_errors,
)
from expandra.store import lock
from expandra.store.db import connect

DAY1 = "2026-12-17T03:00:00Z"
DAY2 = "2026-12-18T03:00:00Z"
RESUME = "2026-12-18T04:00:00Z"


def day(monkeypatch, when):
    monkeypatch.setenv("EXPANDRA_NOW", when)
    monkeypatch.setenv("EXPANDRA_FIXTURE_SET", "day1" if when == DAY1 else "day2")


@pytest.fixture(autouse=True)
def assumed_relevant(monkeypatch):
    """수집기의 단위 시험에서는 주어진 가상 기술을 모두 관심 대상으로 가정한다."""
    monkeypatch.setattr(
        "expandra.monitor.alerts.filter_relevant", lambda conn, ids: ids
    )
    monkeypatch.setattr(
        "expandra.monitor.refresh.filter_relevant", lambda conn, ids: ids
    )


@pytest.fixture
def conn(monkeypatch):
    """첫날 수집을 마친 DB. 시각은 둘째 날이다."""
    day(monkeypatch, DAY1)
    conn = connect()
    run_sync(conn)
    day(monkeypatch, DAY2)
    yield conn
    conn.close()


@pytest.fixture
def refresh(monkeypatch):
    """`refresh_source()`를 바꾼다. 출처별 답(결과나 예외)을 정하고, 부른 출처를 모은다."""

    class Fake:
        def __init__(self):
            self.calls = []
            self.answers = {}
            self.check = None

        def __call__(self, conn, client, source, started_at):
            self.calls.append(source)
            if self.check is not None:
                self.check(conn, client, source, started_at)
            answer = self.answers.get(source, RefreshReport(source))
            if isinstance(answer, BaseException):
                raise answer
            return answer

    fake = Fake()
    monkeypatch.setattr(watch, "refresh_source", fake)
    return fake


def run_row(conn):
    row = conn.execute("SELECT * FROM sync_run ORDER BY id DESC LIMIT 1").fetchone()
    return row["status"], json.loads(row["counts"]), json.loads(row["errors"])


def alerts(conn):
    return [tuple(r) for r in conn.execute("SELECT kind, detail FROM alert")]


def resume_at(conn, source):
    return conn.execute(
        "SELECT resume_at FROM source_state WHERE source = ?", (source,)
    ).fetchone()[0]


def invoke(*args):
    set_lang("ko")
    app = cli.create_app()
    cli.register_commands(app)
    return CliRunner().invoke(app, list(args))


def local(when):
    return f"{parse_utc(when).astimezone():%Y-%m-%d %H:%M}"


# --- 언제 부르나 ---


def test_called_after_the_save_with_the_open_client(conn, refresh):
    seen = {}

    def check(conn, client, source, started_at):
        assert not conn.in_transaction
        assert client.source == source
        client.next_allowed_at()
        row = conn.execute(
            "SELECT last_success_at FROM source_state WHERE source = ?", (source,)
        ).fetchone()
        seen[source] = (started_at, row[0])

    refresh.check = check
    run_sync(conn)
    assert seen == {source: (DAY2, DAY2) for source in SOURCES}


def test_given_the_start_of_the_run(conn, refresh, monkeypatch):
    """검색에 시간이 걸려도 `sync_run.started_at`을 넘긴다. 이번 실행에서 본 항목을 이것으로 안다."""
    real, seen = github.search, []

    def slow(*args):
        monkeypatch.setenv("EXPANDRA_NOW", "2026-12-18T03:02:00Z")
        return real(*args)

    monkeypatch.setattr(github, "search", slow)
    refresh.check = lambda conn, client, source, started_at: seen.append(started_at)
    run_sync(conn)
    assert set(seen) == {DAY2}


def test_client_is_still_open(conn, refresh, monkeypatch):
    closed = []
    real = github.SourceClient.close
    monkeypatch.setattr(
        github.SourceClient,
        "close",
        lambda self: (closed.append(self.source), real(self))[1],
    )
    refresh.check = lambda conn, client, source, at: closed.append(f"{source} refresh")
    run_sync(conn)
    assert closed[:2] == ["github refresh", "github"]


def test_source_that_is_not_due_is_refreshed(conn, refresh, monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", "2026-12-17T03:30:00Z")

    def search(*args):
        raise AssertionError("주기가 되지 않은 출처는 검색하지 않는다")

    monkeypatch.setattr(github, "search", search)
    refresh.answers["github"] = RefreshReport("github", 3)
    run_id = run_cycle(conn, 60)
    assert refresh.calls == list(SOURCES)
    assert run_row(conn) == ("ok", {}, {})
    assert run_lines(conn, run_id)[0] == "GitHub: 아직 탐색 주기가 되지 않았습니다."


def found(resume=None, error=None, succeeded=1):
    return SearchResult([], 0, resume, error, succeeded)


@pytest.mark.parametrize(
    ("search", "detail", "state"),
    [
        (found(resume=RESUME), None, "partial"),
        (found(), DetailResult({}, RESUME), "partial"),
        (found(error="github: HTTP 422", succeeded=0), None, "failed"),
        (SourceError("github: HTTP 401"), None, "failed"),
    ],
    ids=["search-limited", "detail-limited", "all-rejected", "failed"],
)
def test_stopped_source_is_not_refreshed(
    conn, refresh, monkeypatch, search, detail, state
):
    def answer(*args):
        if isinstance(search, Exception):
            raise search
        return search

    monkeypatch.setattr(github, "search", answer)
    if detail is not None:
        monkeypatch.setattr(watch, "_detail_targets", lambda *args: ["o/a"])
        monkeypatch.setattr(github, "fetch_details", lambda *args, **kw: detail)
    report = run_sync(conn)
    assert report.sources[0].state == state
    assert refresh.calls == ["huggingface", "arxiv", "hackernews"]


def test_source_before_its_resume_time_is_not_refreshed(conn, refresh):
    with conn:
        conn.execute("UPDATE source_state SET resume_at = ?", (RESUME,))
    run_sync(conn)
    assert refresh.calls == []


def test_partly_failed_search_is_still_refreshed(conn, refresh, monkeypatch):
    monkeypatch.setattr(github, "search", lambda *a: found(error="github: HTTP 500"))
    run_sync(conn)
    assert refresh.calls == list(SOURCES)


# --- 갱신의 문제는 검색 결과를 바꾸지 않는다 ---


def test_refresh_error_is_recorded_and_shown(conn, refresh):
    refresh.answers["github"] = RefreshReport("github", 4, error="github: HTTP 500")
    result = invoke("sync")
    assert result.exit_code == 0
    status, counts, errors = run_row(conn)
    assert status == "partial"
    assert set(counts) == set(SOURCES)
    assert errors == {"github": "github refresh: HTTP 500"}
    assert f"GitHub: {counts['github']}건 저장\n" in result.output
    assert "  기존 항목 4건의 지표를 갱신했습니다.\n" in result.output
    problem = "  기존 항목 일부의 지표를 갱신하지 못했습니다. (HTTP 500)"
    assert problem in result.output
    run_id = conn.execute("SELECT max(id) FROM sync_run").fetchone()[0]
    assert run_lines(conn, run_id)[:2] == [
        f"GitHub: {counts['github']}건 저장",
        problem,
    ]


def test_refresh_limit_keeps_the_time_it_wrote(conn, refresh, monkeypatch):
    """`refresh_source()`가 적은 재개 시각을 뒤에서 덮어쓰지 않는다. 검색이 알아낸 시각이 있어도."""
    early = "2026-12-18T03:10:00Z"
    monkeypatch.setattr(
        github.SourceClient,
        "next_allowed_at",
        lambda self: early if self.source == "github" else None,
    )

    def write(conn, client, source, started_at):
        if source == "github":
            with conn:
                conn.execute(
                    "UPDATE source_state SET resume_at = ? WHERE source = 'github'",
                    (RESUME,),
                )

    refresh.check = write
    refresh.answers["github"] = RefreshReport(
        "github", 1, resume_at=RESUME, limited=True
    )
    result = invoke("sync")
    assert resume_at(conn, "github") == RESUME
    status, counts, errors = run_row(conn)
    assert status == "partial" and "github" in counts
    assert errors == {"github": f"github refresh: rate limited until {RESUME}"}
    line = (
        "  호출 한도 때문에 기존 항목의 나머지 지표는 "
        f"{local(RESUME)} 이후에 갱신합니다."
    )
    assert line + "\n" in result.output
    run_id = conn.execute("SELECT max(id) FROM sync_run").fetchone()[0]
    shown = run_lines(conn, run_id)
    assert shown[0] == f"GitHub: {counts['github']}건 저장"
    assert shown[1] == line
    # 다음 실행은 그 시각 전까지 이 출처를 부르지 않는다.
    assert run_sync(conn).sources[0].state == "waiting"


def test_unexpected_refresh_error_is_recorded_without_its_text(conn, refresh, caplog):
    refresh.answers["huggingface"] = RuntimeError("secret text from a response")
    with caplog.at_level("DEBUG"):
        report = run_sync(conn)
    assert report.sources[1].state == "ok"
    status, counts, errors = run_row(conn)
    assert status == "partial" and "huggingface" in counts
    assert errors == {"huggingface": "huggingface refresh: RuntimeError"}
    assert "secret text" not in caplog.text
    assert refresh.calls == list(SOURCES)


def test_search_and_refresh_problems_together(conn, refresh, monkeypatch):
    monkeypatch.setattr(github, "search", lambda *a: found(error="github: HTTP 502"))
    refresh.answers["github"] = RefreshReport("github", error="github: HTTP 500")
    report = run_sync(conn)
    assert run_row(conn)[2] == {"github": "github: HTTP 502; github refresh: HTTP 500"}
    assert run_lines(conn, report.run_id)[:2] == [
        "GitHub: 0건 저장. 일부는 받지 못했습니다. (github: HTTP 502)",
        "  기존 항목 일부의 지표를 갱신하지 못했습니다. (HTTP 500)",
    ]


@pytest.mark.parametrize("error", [None, "github: HTTP 502; github: HTTP 500"])
@pytest.mark.parametrize("refresh_error", [None, "HTTP 500"])
@pytest.mark.parametrize("limited", [False, True])
def test_errors_can_be_split_again(error, refresh_error, limited):
    report = SourceReport(
        "github",
        "ok",
        error=error,
        resume_at=RESUME,
        refresh_limited=limited,
        refresh_error=refresh_error,
    )
    again = split_errors("github", join_errors(report) or "")
    assert again == (error, refresh_error, limited)


def test_refresh_limit_and_error_look_the_same_in_both_commands(conn, refresh):
    """오류와 한도가 함께 있으면 둘 다 보인다."""

    def write(conn, client, source, started_at):
        if source == "github":
            with conn:
                conn.execute("UPDATE source_state SET resume_at = ?", (RESUME,))

    refresh.check = write
    refresh.answers["github"] = RefreshReport(
        "github", 0, resume_at=RESUME, limited=True, error="github: HTTP 500"
    )
    report = run_sync(conn)
    text = f"github refresh: HTTP 500; rate limited until {RESUME}"
    assert run_row(conn)[2]["github"] == text
    lines = source_lines(conn, report.sources[0])
    assert len(lines) == 3
    assert local(RESUME) in lines[1] and "(HTTP 500)" in lines[2]
    assert run_lines(conn, report.run_id)[:3] == lines


def test_status_when_only_the_refresh_worked_or_failed(conn, refresh, monkeypatch):
    """검색할 것이 없던 실행의 갱신 실패는 "failed"가 아니다. 갱신이 되면 저장한 것이 있다."""
    monkeypatch.setenv("EXPANDRA_NOW", "2026-12-17T03:30:00Z")
    refresh.answers["github"] = RefreshReport("github", error="github: HTTP 500")
    run_id = run_cycle(conn, 60)
    assert run_row(conn)[0] == "partial"
    assert run_lines(conn, run_id)[:2] == [
        "GitHub: 아직 탐색 주기가 되지 않았습니다.",
        "  기존 항목 일부의 지표를 갱신하지 못했습니다. (HTTP 500)",
    ]

    def down(*args):
        raise SourceError("github: HTTP 500")

    with conn:
        conn.execute("DELETE FROM source_state WHERE source = 'github'")
    monkeypatch.setattr(github, "search", down)
    run_cycle(conn, 60)
    assert run_row(conn)[0] == "failed"
    refresh.answers["huggingface"] = RefreshReport("huggingface", 2)
    run_cycle(conn, 60)
    assert run_row(conn)[0] == "partial"


# --- 새 버전 ---


def test_same_version_from_save_and_refresh_is_one(conn, refresh, monkeypatch):
    tech = conn.execute("SELECT min(id) FROM tech").fetchone()[0]
    real = watch.save_items

    def save(conn, source, *rest):
        saved = real(conn, source, *rest)
        if source == "github":
            saved.new_versions.append((tech, "v2"))
        return saved

    monkeypatch.setattr(watch, "save_items", save)
    refresh.answers["github"] = RefreshReport("github", 1, [(tech, "v2"), (tech, "v3")])
    assert run_sync(conn).new_versions == [(tech, "v2"), (tech, "v3")]
    assert [detail for kind, detail in alerts(conn) if kind == "new_version"] == [
        '{"tag": "v2"}',
        '{"tag": "v3"}',
    ]


# --- 갱신하다 멈춤 ---


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("disk"), KeyboardInterrupt()]
)
def test_stopping_in_the_refresh_keeps_the_search(conn, refresh, tmp_path, error):
    """이미 저장한 검색 결과는 자료뿐 아니라 건수와 알림도 남는다."""
    refresh.answers["huggingface"] = error
    with pytest.raises(type(error)):
        run_sync(conn)
    assert refresh.calls == ["github", "huggingface"]
    status, counts, errors = run_row(conn)
    assert (status, set(counts), errors) == ("partial", {"github", "huggingface"}, {})
    new = conn.execute(
        "SELECT count(*) FROM tech WHERE first_seen = ?", (DAY2,)
    ).fetchone()[0]
    assert new > 0
    assert [kind for kind, _ in alerts(conn)] == ["new_tech"] * new
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


def test_stopping_after_only_refreshes_is_partial(conn, refresh, monkeypatch):
    """검색할 것이 없던 실행도 갱신한 것이 있으면 저장한 것이 있다."""
    monkeypatch.setenv("EXPANDRA_NOW", "2026-12-17T03:30:00Z")
    refresh.answers["github"] = RefreshReport("github", 2)
    refresh.answers["huggingface"] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        run_cycle(conn, 60)
    assert run_row(conn) == ("partial", {}, {})


def test_real_refresh_rolls_back_alone(conn, monkeypatch):
    """갱신을 저장하다 DB 오류가 나면 갱신만 되돌아가고, 다음 실행이 새 버전을 다시 찾는다."""

    def broken(*args):
        raise sqlite3.OperationalError("disk")

    def versions():
        query = "SELECT count(*) FROM item_version WHERE tag = 'v1.1.0'"
        return conn.execute(query).fetchone()[0]

    with monkeypatch.context() as patch:
        patch.setattr(refresh_module, "_write_state", broken)
        with pytest.raises(sqlite3.OperationalError):
            run_sync(conn)
    assert versions() == 0
    last = conn.execute(
        "SELECT last_success_at FROM source_state WHERE source = 'github'"
    ).fetchone()[0]
    assert last == DAY2
    assert [tag for _, tag in run_sync(conn).new_versions] == ["v1.1.0"]
    assert versions() == 1
