"""`sync`와 `watch` 명령을 끝까지 돌리는 시험(협업 문서 §3.1, §8.2의 2 · 3 · 7번).

저장본(§4.8)만 읽고, `watch`의 시계와 `sleep()`을 바꿔 넣으므로 실제로 기다리지 않는다.
`ko-asr`의 `v1.1.0`은 지표 순환 갱신이 릴리스를 다시 조회해야 나온다. 여기서는 저장 결과에 새
버전을 넣어 알림까지 이어지는지만 본다.
"""

import dataclasses
import json
import sqlite3
import sys
from datetime import UTC, datetime
from functools import partial

import pytest
from typer.testing import CliRunner

from expandra import cli
from expandra.cli import collect_cmds
from expandra.collect.http import SourceError
from expandra.common.timeutil import format_utc, parse_utc
from expandra.i18n import set_lang
from expandra.monitor import alerts, watch
from expandra.monitor.loop import watch_loop
from expandra.monitor.watch import run_cycle, run_sync
from expandra.store import lock
from expandra.store.db import connect
from expandra.store.settings import get_setting, set_setting

DAY1 = "2026-12-17T03:00:00Z"
DAY2 = "2026-12-18T03:00:00Z"
MIN, HOUR = 60, 3600


def day(monkeypatch, when):
    monkeypatch.setenv("EXPANDRA_NOW", when)
    monkeypatch.setenv("EXPANDRA_FIXTURE_SET", "day1" if when == DAY1 else "day2")


@pytest.fixture(autouse=True)
def first_day(monkeypatch):
    day(monkeypatch, DAY1)


@pytest.fixture
def conn():
    conn = connect()
    yield conn
    conn.close()


def invoke(*args, lang="ko"):
    set_lang(lang)
    app = cli.create_app()
    cli.register_commands(app)
    return CliRunner().invoke(app, list(args))


def run_main(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["expandra", *args])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    captured = capsys.readouterr()
    return exc.value.code, captured.out + captured.err


def recorded(conn):
    """알림의 (종류, 대표 이름, 태그)."""
    return [
        (row["kind"], row["name"], json.loads(row["detail"]).get("tag"))
        for row in conn.execute(
            "SELECT kind, name, detail FROM alert JOIN tech ON tech.id = tech_id "
            "ORDER BY alert.id"
        )
    ]


def tech_of(conn, name):
    return conn.execute(
        "SELECT tech_id FROM item WHERE external_id = ?", (f"expandra-fixture/{name}",)
    ).fetchone()[0]


def new_names(conn, source=None):
    """둘째 날 처음 생긴 기술."""
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM tech JOIN item ON item.tech_id = tech.id "
            "WHERE tech.first_seen = ? AND source = coalesce(?, source)",
            (DAY2, source),
        )
    }


@pytest.fixture
def new_release(monkeypatch):
    """둘째 날 GitHub 저장 결과에 `ko-asr`의 `v1.1.0`을 넣는다."""
    real = watch.save_items

    def save(conn, source, *rest):
        saved = real(conn, source, *rest)
        if source == "github" and watch.now_utc() == DAY2:
            found = [(tech_of(conn, "ko-asr"), "v1.1.0")]
            return dataclasses.replace(saved, new_versions=found)
        return saved

    monkeypatch.setattr(watch, "save_items", save)


# --- §8.2 2 · 3번: sync ---


def test_first_sync_has_no_alert(conn):
    result = invoke("sync")
    assert result.exit_code == 0
    assert "알림" not in result.output
    assert recorded(conn) == []


def test_second_day_alerts_new_techs(conn, monkeypatch):
    invoke("sync")
    day(monkeypatch, DAY2)
    result = invoke("sync")
    assert result.exit_code == 0
    names = new_names(conn)
    assert len(names) > 1
    assert {(kind, name) for kind, name, _ in recorded(conn)} == {
        ("new_tech", name) for name in names
    }
    assert f"알림 {len(names)}건" in result.output
    for name in names:
        assert f"새 기술: {name} (ID " in result.output
    # 결과 요약 뒤에 나온다.
    assert result.output.index("수집을 마쳤습니다") < result.output.index("알림 ")


def test_new_version_reaches_the_screen_and_the_table(conn, monkeypatch, new_release):
    invoke("sync")
    day(monkeypatch, DAY2)
    tech = tech_of(conn, "ko-asr")
    monkeypatch.setattr(alerts, "filter_relevant", lambda conn, ids: [tech])
    result = invoke("sync", lang="en")
    assert "Alerts: 1\n" in result.output
    assert f"  New version: ko-asr v1.1.0 (ID {tech})\n" in result.output
    assert "    https://github.com/expandra-fixture/ko-asr\n" in result.output
    assert recorded(conn) == [("new_version", "ko-asr", "v1.1.0")]


@pytest.mark.parametrize("source", ["github", "huggingface", "arxiv", "hackernews"])
def test_source_that_first_succeeds_on_day2_is_silent(conn, monkeypatch, source):
    """첫날 실패한 출처는 둘째 날이 첫 수집이다. 다른 출처의 새 기술은 알린다."""

    def down(*args):
        raise SourceError(f"{source}: HTTP 500")

    with monkeypatch.context() as patch:
        patch.setattr(watch._COLLECTORS[source], "search", down)
        invoke("sync")
    day(monkeypatch, DAY2)
    invoke("sync")
    first_time = new_names(conn, source)
    assert first_time
    assert {name for _, name, _ in recorded(conn)} == new_names(conn) - first_time


def test_db_error_while_alerting_keeps_the_collection(conn, monkeypatch, capsys):
    run_sync(conn)
    before = conn.execute("SELECT count(*) FROM tech").fetchone()[0]
    with conn:
        conn.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON alert "
            "BEGIN SELECT RAISE(ABORT, 'disk'); END"
        )
    day(monkeypatch, DAY2)
    code, out = run_main(monkeypatch, capsys, "sync")
    assert code == 2 and "DB 오류" in out
    assert conn.execute("SELECT count(*) FROM tech").fetchone()[0] > before
    row = conn.execute("SELECT status FROM sync_run ORDER BY id DESC").fetchone()
    assert row["status"] == "ok"


# --- §8.2 7번: run_cycle()과 watch ---


def test_cycles_leave_the_same_alerts_as_sync(conn, monkeypatch, new_release):
    set_setting(conn, "interval.default", "120")
    run_cycle(conn)
    assert recorded(conn) == []
    day(monkeypatch, DAY2)
    run_id = run_cycle(conn)
    found = recorded(conn)
    assert found[0] == ("new_version", "ko-asr", "v1.1.0")
    assert {name for kind, name, _ in found[1:]} == new_names(conn)
    assert {r[0] for r in conn.execute("SELECT run_id FROM alert")} == {run_id}


@pytest.fixture
def clock(monkeypatch):
    """`watch` 명령에 가짜 시계를 넣는다. `stop_after`초가 지나면 Ctrl+C를 누른다."""

    class Clock:
        now = parse_utc(DAY1).timestamp()
        stop_after = 0
        waited = 0

        def sleep(self, sec):
            self.now += sec
            self.waited += sec
            monkeypatch.setenv(
                "EXPANDRA_NOW", format_utc(datetime.fromtimestamp(self.now, UTC))
            )
            if self.waited >= self.stop_after:
                self.waited = 0
                raise KeyboardInterrupt

    fake = Clock()
    loop = partial(watch_loop, clock=lambda: fake.now, sleep=fake.sleep)
    monkeypatch.setattr(collect_cmds, "watch_loop", loop)
    return fake


def starts(conn):
    first = parse_utc(DAY1)
    return [
        (parse_utc(row[0]) - first).total_seconds()
        for row in conn.execute("SELECT started_at FROM sync_run ORDER BY id")
    ]


def test_interval_option_is_for_one_run_only(conn, clock):
    set_setting(conn, "interval.default", "120")
    clock.stop_after = 45 * MIN
    first = invoke("watch", "--interval", "30m")
    assert first.exit_code == 0
    assert first.output.startswith("30m마다 ")
    assert first.output.endswith("끝냈습니다. 저장한 자료는 그대로 있습니다.\n")
    assert starts(conn) == [0, 30 * MIN]
    assert get_setting(conn, "interval.default") == "120"

    clock.stop_after = 130 * MIN
    second = invoke("watch")
    assert second.exit_code == 0
    assert second.output.startswith("2h마다 ")
    assert starts(conn)[2:] == [45 * MIN, 165 * MIN]


def test_watch_shows_alerts_of_the_next_day(conn, clock, monkeypatch):
    clock.stop_after = 25 * HOUR
    real = watch.now_utc
    monkeypatch.setattr(
        watch,
        "now_utc",
        lambda: (
            monkeypatch.setenv(
                "EXPANDRA_FIXTURE_SET", "day2" if real() >= DAY2 else "day1"
            )
            or real()
        ),
    )
    result = invoke("watch", "--interval", "24h")
    assert result.exit_code == 0
    names = new_names(conn)
    assert names and result.output.count("알림 ") == 1
    assert f"알림 {len(names)}건" in result.output


@pytest.mark.parametrize("saved", [None, "0", "abc"])
def test_watch_without_an_interval_points_to_init(conn, clock, saved):
    if saved is not None:
        set_setting(conn, "interval.default", saved)
    result = invoke("watch")
    assert result.exit_code == 1
    assert "expandra init" in result.output
    assert starts(conn) == []


def test_longest_interval_that_init_can_save(conn):
    set_setting(conn, "interval.default", str(999_999 * 60))
    assert watch.saved_interval(conn) == 999_999 * 60


@pytest.mark.parametrize("command", [["sync"], ["watch", "--interval", "30m"]])
@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("disk full"), PermissionError("guard")]
)
def test_db_and_lock_errors_exit_2(monkeypatch, capsys, clock, command, error):
    def fail(path):
        raise error

    monkeypatch.setattr(lock, "acquire", fail)
    code, out = run_main(monkeypatch, capsys, *command)
    assert code == 2
    assert str(error) in out and "Traceback" not in out


# --- Ctrl+C ---


@pytest.mark.parametrize(
    ("command", "code", "message"),
    [
        (["sync"], 130, "수집을 멈췄습니다."),
        (["watch", "--interval", "30m"], 0, "끝냈습니다."),
    ],
)
def test_ctrl_c_while_collecting(
    conn, monkeypatch, clock, new_release, command, code, message
):
    """먼저 저장한 출처의 알림은 다음 실행에서 새것이 아니므로 멈출 때 적고 보인다."""

    def stop(*args):
        raise KeyboardInterrupt

    run_sync(conn)
    clock.now = parse_utc(DAY2).timestamp()
    day(monkeypatch, DAY2)
    monkeypatch.setattr(watch.arxiv, "search", stop)
    result = invoke(*command)
    assert result.exit_code == code
    assert message in result.output
    assert "새 버전: ko-asr v1.1.0" in result.output
    assert recorded(conn)[0] == ("new_version", "ko-asr", "v1.1.0")
    row = conn.execute("SELECT * FROM sync_run ORDER BY id DESC").fetchone()
    assert row["status"] == "partial" and row["finished_at"]


@pytest.mark.parametrize(
    ("module", "name", "status"),
    [(watch, "_finish", "partial"), (alerts, "filter_relevant", "ok")],
)
def test_ctrl_c_after_the_last_source(
    conn, monkeypatch, new_release, module, name, status
):
    """모두 저장한 뒤 실행이나 알림을 적다가 멈춰도 실행을 닫고 알림을 남긴다."""
    run_sync(conn)
    day(monkeypatch, DAY2)
    real, calls = getattr(module, name), []

    def once(*args):
        calls.append(args)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return real(*args)

    monkeypatch.setattr(module, name, once)
    result = invoke("sync")
    assert result.exit_code == 130
    assert "새 버전: ko-asr v1.1.0" in result.output
    assert {name for _, name, _ in recorded(conn)} == new_names(conn) | {"ko-asr"}
    row = conn.execute("SELECT * FROM sync_run ORDER BY id DESC").fetchone()
    assert (row["status"], row["finished_at"]) == (status, DAY2)


def test_ctrl_c_while_waiting_does_not_repeat_alerts(conn, monkeypatch, clock):
    """기다리는 동안 다른 창의 `sync`가 낸 알림이나 이미 보인 알림을 다시 보이지 않는다."""
    run_sync(conn)
    clock.now = parse_utc(DAY2).timestamp()
    day(monkeypatch, DAY2)
    result = invoke("watch", "--interval", "30m")
    assert recorded(conn)
    assert result.output.count("알림 ") == 1


def test_ctrl_c_before_the_run_is_recorded_shows_no_old_alerts(
    conn, monkeypatch, clock
):
    run_sync(conn)
    day(monkeypatch, DAY2)
    run_sync(conn)
    assert recorded(conn)

    def stop(path):
        raise KeyboardInterrupt

    monkeypatch.setattr(lock, "acquire", stop)
    for command in (["sync"], ["watch", "--interval", "30m"]):
        assert "알림 " not in invoke(*command).output
