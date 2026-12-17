"""`watch`의 반복(협업 문서 §3.1). 시계와 `sleep()`을 바꿔 넣으므로 실제로 기다리지 않는다."""

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from expandra import i18n
from expandra.common.timeutil import format_utc, parse_utc
from expandra.monitor import loop, watch
from expandra.monitor.loop import run_lines, watch_loop
from expandra.store import lock
from expandra.store.db import connect
from expandra.store.settings import get_setting, set_setting

START = parse_utc("2026-12-17T03:00:00Z").timestamp()
MIN, HOUR = 60, 3600

# 2단계에서 i18n/ko/collect.json으로 옮긴다.
TEXTS = {
    "collect.watch.no_interval": "탐색 주기가 없습니다. 먼저 expandra init을 실행해 주세요.",
    "collect.watch.started": "{interval}마다 새 기술을 찾습니다. Ctrl+C로 끝냅니다.",
    "collect.watch.collecting": "{time} 수집을 시작합니다.",
    "collect.watch.locked": "다른 수집이 실행 중이라 이번 주기는 건너뜁니다.",
    "collect.watch.next": "다음 수집: {time}",
    "collect.watch.stopped": "끝냈습니다. 저장한 자료는 그대로 있습니다.",
    "collect.watch.done_ok": "수집을 마쳤습니다. {count}건을 저장했습니다.",
    "collect.watch.done_partial": "일부만 수집했습니다. {count}건을 저장했습니다.",
    "collect.watch.done_failed": "수집하지 못했습니다.",
    "collect.alert.title": "알림 {count}건",
    "collect.alert.new_version": "새 버전: {name} {tag} (ID {id})",
}


@pytest.fixture(autouse=True)
def texts(monkeypatch):
    for key, text in TEXTS.items():
        monkeypatch.setitem(i18n._strings("ko"), key, text)


@pytest.fixture
def conn():
    conn = connect()
    yield conn
    conn.close()


def local(timestamp):
    return f"{datetime.fromtimestamp(timestamp, UTC).astimezone():%Y-%m-%d %H:%M}"


class World:
    """가짜 시계. `events`의 (실제로 흐른 시간, 할 일)을 자는 동안 차례로 일으킨다."""

    def __init__(self, stop_after):
        self.wall = START  # 벽시계. 사용자가 바꿀 수 있다
        self.real = 0.0  # 실제로 흐른 시간
        self.stop_after = stop_after
        self.events = []
        self.naps = []
        self.out = []

    def clock(self):
        return self.wall

    def pass_time(self, sec):
        self.wall += sec
        self.real += sec

    def sleep(self, sec):
        assert 0 < sec <= 30
        self.naps.append(sec)
        self.pass_time(sec)
        while self.events and self.events[0][0] <= self.real:
            self.events.pop(0)[1]()
        if self.real >= self.stop_after:
            raise KeyboardInterrupt

    def run(self, conn, interval_min):
        return watch_loop(
            conn, interval_min, self.out.append, clock=self.clock, sleep=self.sleep
        )


@pytest.fixture
def cycles(monkeypatch):
    """`run_cycle()`을 바꾼다. 부른 시각과 주기를 모으고, `takes`만큼 시간을 보낸다."""

    class Cycles:
        def __init__(self):
            self.calls = []
            self.takes = lambda count: (
                0
            )  # 몇 번째 수집인지 받아 걸린 시간(초)을 돌려준다
            self.answer = None
            self.world = None

        def __call__(self, conn, interval_min=None):
            self.calls.append((self.world.real, interval_min))
            self.world.pass_time(self.takes(len(self.calls)))
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer

        def times(self):
            return [when for when, _ in self.calls]

        def start(self, stop_after):
            self.world = World(stop_after)
            return self.world

    fake = Cycles()
    monkeypatch.setattr(loop, "run_cycle", fake)
    return fake


# --- 주기 ---


def test_runs_at_once_and_then_every_interval(conn, cycles):
    world = cycles.start(95 * MIN)
    assert world.run(conn, 30) == 0
    assert cycles.calls == [(0, 30), (30 * MIN, 30), (60 * MIN, 30), (90 * MIN, 30)]
    assert f"다음 수집: {local(START + 30 * MIN)}" in world.out
    assert world.out[0] == "30m마다 새 기술을 찾습니다. Ctrl+C로 끝냅니다."


def test_saved_interval_is_used_without_the_option(conn, cycles):
    set_setting(conn, "interval.default", "120")
    world = cycles.start(5 * HOUR)
    world.run(conn, None)
    assert cycles.calls == [(0, 120), (2 * HOUR, 120), (4 * HOUR, 120)]
    assert world.out[0].startswith("2h마다")


def test_option_wins_and_is_not_saved(conn, cycles):
    """§8.2 7번: `--interval 30m`으로 끝낸 뒤 다시 실행하면 저장한 2시간이 적용된다."""
    set_setting(conn, "interval.default", "120")
    cycles.start(45 * MIN).run(conn, 30)
    assert cycles.times() == [0, 30 * MIN]
    assert get_setting(conn, "interval.default") == "120"
    cycles.calls.clear()
    cycles.start(3 * HOUR).run(conn, None)
    assert cycles.calls == [(0, 120), (2 * HOUR, 120)]


@pytest.mark.parametrize("saved", [None, "0", "abc"])
def test_no_interval_points_to_init(conn, cycles, saved):
    if saved is not None:
        set_setting(conn, "interval.default", saved)
    world = cycles.start(0)
    assert world.run(conn, None) == 1
    assert cycles.calls == []
    assert len(world.out) == 1 and "expandra init" in world.out[0]


# --- 기다리는 시간 ---


def test_time_spent_collecting_does_not_shift_the_schedule(conn, cycles):
    cycles.takes = lambda count: 10 * MIN
    cycles.start(70 * MIN).run(conn, 30)
    assert cycles.times() == [0, 30 * MIN, 60 * MIN]


def test_cycle_longer_than_the_interval_runs_once_not_in_a_burst(conn, cycles):
    """네 주기를 놓쳐도 밀린 만큼 몰아서 하지 않는다."""
    cycles.takes = lambda count: 130 * MIN if count == 1 else 0
    cycles.start(200 * MIN).run(conn, 30)
    assert cycles.times() == [0, 130 * MIN, 160 * MIN, 190 * MIN]


def test_pc_sleep_is_noticed_soon_after_waking(conn, cycles):
    """절전 동안 `sleep()`은 멈추고 벽시계만 8시간 간다. 깨어나면 바로 한 번만 한다."""
    world = cycles.start(5 * HOUR)

    def suspend():
        world.wall += 8 * HOUR

    world.events = [(10 * MIN, suspend)]
    world.run(conn, 120)
    assert cycles.times() == [0, 10 * MIN, 10 * MIN + 2 * HOUR, 10 * MIN + 4 * HOUR]


def test_clock_moved_back_before_the_start_collects_at_once(conn, cycles):
    world = cycles.start(100 * MIN)

    def back():
        world.wall -= 24 * HOUR

    world.events = [(10 * MIN, back)]
    world.run(conn, 60)
    assert cycles.times() == [0, 10 * MIN, 70 * MIN]


def test_clock_moved_back_a_little_waits_at_most_one_more_interval(conn, cycles):
    """시작 시각까지 돌아가지 않았으면 돌아간 만큼만 더 기다린다. 그때 주기가 된다."""
    world = cycles.start(100 * MIN)

    def back():
        world.wall -= 20 * MIN

    world.events = [(30 * MIN, back)]
    world.run(conn, 60)
    assert cycles.times() == [0, 80 * MIN]


def test_small_clock_correction_does_not_collect_again(conn, cycles):
    world = cycles.start(70 * MIN)

    def back():
        world.wall -= 31

    world.events = [(30, back)]
    world.run(conn, 60)
    assert cycles.times() == [0, 60 * MIN + 31]


def test_clock_moved_back_while_collecting(conn, cycles):
    world = cycles.start(100 * MIN)

    def collect(count):
        if count == 1:
            world.wall -= 2 * HOUR
        return 0

    cycles.takes = collect
    world.run(conn, 60)
    assert cycles.times() == [0, 0, 60 * MIN]
    # 바로 다시 수집하므로 '다음 수집'은 두 번째와 세 번째 뒤에만 보인다.
    assert sum(line.startswith("다음 수집") for line in world.out) == 2


@pytest.mark.parametrize(
    ("back", "expected"),
    [(0, [0, HOUR, 2 * HOUR]), (24 * HOUR, [0, 10 * MIN, 70 * MIN])],
)
def test_sources_are_due_whenever_the_loop_calls(conn, monkeypatch, back, expected):
    """진짜 `run_cycle()`이 부를 때마다 실제로 수집한다. 주기가 안 됐다고 거르지 않는다."""
    world = World(125 * MIN)
    collected = []
    real = watch._collect_source

    def collect(conn, source, *rest):
        result = real(conn, source, *rest)
        if source == "github":
            collected.append((world.real, result.state))
        return result

    def move_back():
        world.wall -= back

    monkeypatch.setattr(watch, "now_utc", lambda: utc(world.wall))
    monkeypatch.setattr(watch, "_collect_source", collect)
    world.events = [(10 * MIN, move_back)]
    world.run(conn, 60)
    assert collected == [(when, "ok") for when in expected]


# --- 잠금 경합과 오류 ---


def test_locked_cycle_is_skipped(conn, tmp_path, monkeypatch):
    """진짜 `run_cycle()`로 본다. 다른 수집이 끝나면 다음 주기에 수집한다."""
    world = World(70 * MIN)
    monkeypatch.setattr(watch, "now_utc", lambda: utc(world.wall))
    held = lock.acquire(tmp_path / "expandra.db")
    world.events = [(10 * MIN, held.release)]
    assert world.run(conn, 60) == 0
    assert sum("건너뜁니다" in line for line in world.out) == 1
    runs = conn.execute("SELECT started_at FROM sync_run").fetchall()
    assert [r[0] for r in runs] == [utc(START + HOUR)]


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("disk full"), PermissionError("guard")]
)
def test_db_and_lock_errors_stop_the_loop(conn, cycles, error):
    cycles.answer = error
    with pytest.raises(type(error)):
        cycles.start(HOUR).run(conn, 30)
    assert len(cycles.calls) == 1


# --- Ctrl+C ---


def test_ctrl_c_while_waiting_ends_cleanly(conn, cycles):
    world = cycles.start(60)
    assert world.run(conn, 30) == 0
    assert world.out[-1] == TEXTS["collect.watch.stopped"]


def test_ctrl_c_while_collecting_closes_the_run_and_the_lock(
    conn, tmp_path, monkeypatch
):
    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(watch.arxiv, "search", stop)
    world = World(0)
    assert world.run(conn, 30) == 0
    assert world.naps == []
    assert world.out[-1] == TEXTS["collect.watch.stopped"]
    row = conn.execute("SELECT status, finished_at FROM sync_run").fetchone()
    assert row["status"] == "partial" and row["finished_at"]
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


# --- 화면 ---


def utc(timestamp):
    return format_utc(datetime.fromtimestamp(timestamp, UTC))


def add_run(conn, status, counts, errors):
    with conn:
        return conn.execute(
            "INSERT INTO sync_run (started_at, finished_at, status, counts, errors) "
            "VALUES (?, ?, ?, ?, ?)",
            (utc(START), utc(START), status, json.dumps(counts), json.dumps(errors)),
        ).lastrowid


def test_result_and_alerts_of_the_cycle_are_shown(conn, cycles):
    run_id = add_run(conn, "ok", {"github": 3, "arxiv": 2}, {})
    with conn:
        conn.execute(
            "INSERT INTO tech (id, name, canonical_url, first_seen) "
            "VALUES (7, 'ko-asr', 'https://github.com/o/ko-asr', ?)",
            (utc(START),),
        )
        conn.execute(
            "INSERT INTO alert (run_id, tech_id, kind, detail, created_at) "
            "VALUES (?, 7, 'new_version', ?, ?)",
            (run_id, '{"tag": "v1.1.0"}', utc(START)),
        )
    cycles.answer = run_id
    world = cycles.start(60)
    world.run(conn, 30)
    assert world.out[1:] == [
        f"{local(START)} 수집을 시작합니다.",
        "GitHub: 3건 저장",
        "Hugging Face: 아직 탐색 주기가 되지 않았습니다.",
        "arXiv: 2건 저장",
        "Hacker News: 아직 탐색 주기가 되지 않았습니다.",
        "수집을 마쳤습니다. 5건을 저장했습니다.",
        "알림 1건",
        "  새 버전: ko-asr v1.1.0 (ID 7)",
        "    https://github.com/o/ko-asr",
        f"다음 수집: {local(START + 30 * MIN)}",
        TEXTS["collect.watch.stopped"],
    ]


def test_problems_show_resume_time_and_kept_data(conn):
    resume, last = utc(START + HOUR), utc(START - HOUR)
    wait = "rate limited until " + resume
    with conn:
        conn.executemany(
            "INSERT INTO source_state (source, last_success_at, resume_at) "
            "VALUES (?, ?, ?)",
            [("github", utc(START), resume), ("huggingface", last, resume)],
        )
    run_id = add_run(
        conn,
        "partial",
        {"github": 4, "hackernews": 1},
        {
            "github": f"github: {wait}",
            "huggingface": f"huggingface: {wait}",
            "arxiv": "arxiv: [bold]HTTP 500",
            "hackernews": "hackernews: HTTP 503",
        },
    )
    assert run_lines(conn, run_id) == [
        f"GitHub: 4건 저장. 호출 한도 때문에 나머지는 {local(START + HOUR)} 이후의 "
        "수집에서 이어서 합니다.",
        f"Hugging Face: 호출 한도 때문에 건너뜁니다. {local(START + HOUR)}부터 다시 "
        "수집할 수 있습니다.",
        f"  마지막 성공: {local(START - HOUR)}. 저장된 자료 0건은 그대로 볼 수 있습니다.",
        "arXiv: 수집하지 못했습니다. (arxiv: \\[bold]HTTP 500)",
        "  마지막 성공: 없음. 저장된 자료 0건은 그대로 볼 수 있습니다.",
        "Hacker News: 1건 저장. 일부를 받지 못해 다음 수집에서 다시 시도합니다. "
        "(hackernews: HTTP 503)",
        "일부만 수집했습니다. 5건을 저장했습니다.",
    ]


def test_skipped_sources_say_why(conn, monkeypatch):
    """한 시간 뒤의 실행. arXiv는 오늘 받은 것을 쓰고, 주기를 2시간으로 보면 모두 아직이다."""
    monkeypatch.setenv("EXPANDRA_NOW", utc(START))
    watch.run_cycle(conn, 60)
    monkeypatch.setenv("EXPANDRA_NOW", utc(START + HOUR))
    today = "arXiv: 오늘(UTC) 이미 받은 결과를 씁니다."
    skipped = run_lines(conn, watch.run_cycle(conn, 120))
    assert skipped[:4] == [
        "GitHub: 아직 탐색 주기가 되지 않았습니다.",
        "Hugging Face: 아직 탐색 주기가 되지 않았습니다.",
        today,
        "Hacker News: 아직 탐색 주기가 되지 않았습니다.",
    ]
    lines = run_lines(conn, watch.run_cycle(conn, 60))
    assert lines[2] == today
    assert "건 저장" in lines[0] and "건 저장" in lines[3]


def test_run_cycle_writes_the_text_the_screen_looks_for(conn, monkeypatch):
    """`watch.py`가 한도에 적는 글이 바뀌면 화면이 한도를 알아보지 못한다."""
    monkeypatch.setenv("EXPANDRA_NOW", utc(START))
    with conn:
        conn.execute(
            "INSERT INTO source_state (source, resume_at) VALUES ('github', ?)",
            (utc(START + HOUR),),
        )
    lines = run_lines(conn, watch.run_cycle(conn, 60))
    assert lines[0].startswith("GitHub: 호출 한도 때문에 건너뜁니다.")
    assert lines[-1].startswith("일부만 수집했습니다.")
