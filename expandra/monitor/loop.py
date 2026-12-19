"""`watch`의 반복(A). 협업 문서 §3.1 "`sync`, `watch`, 알림".

시작하자마자 한 번 수집하고, 그 뒤로 주기마다 `run_cycle()`을 부른다.

기다리는 방법:
- 다음 시각은 수집을 시작한 시각에서 잰다. 수집에 걸린 시간만큼 주기가 밀리지 않는다.
- 수집이 주기보다 오래 걸렸거나 PC가 절전에서 깨어났으면 바로 한 번만 한다. 놓친 횟수만큼 몰아서
  하지 않는다.
- 짧게 나눠 자면서 벽시계를 본다. 절전 중에는 `sleep()`의 시간이 흐르지 않는 OS가 있어, 한 번에
  길게 자면 깨어난 뒤에도 그만큼 더 기다린다.
- 시계가 수집을 시작한 시각보다 앞으로 돌아갔으면 바로 수집한다. 그대로 두면 돌아간 만큼 더
  기다린다. `run_cycle()`도 마지막 성공이 미래면 주기가 된 것으로 본다.
"""

import json
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime

from expandra.common.limits import SOURCES
from expandra.common.timeutil import format_utc
from expandra.i18n import t
from expandra.monitor.alerts import alert_lines, load_alerts
from expandra.monitor.screen import local_time, source_lines
from expandra.monitor.watch import (
    SourceReport,
    last_run_id,
    limit_error,
    run_cycle,
    split_errors,
)

# 한 번에 자는 최대 시간(초). 절전에서 깨어나거나 시계가 바뀐 것을 이 안에 알아챈다.
_NAP_SEC = 30.0
# 시계가 이만큼(초)까지 돌아간 것은 자동 시각 맞춤으로 보고 무시한다.
_CLOCK_SLACK_SEC = 60.0


def watch_loop(
    conn: sqlite3.Connection,
    interval_min: int,
    echo: Callable[[str], None],
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Ctrl+C를 누를 때까지 주기마다 수집한다. `echo`는 Rich 마크업인 글 한 줄을 출력한다.

    다른 수집이 잠금을 잡고 있으면 그 주기만 건너뛴다. DB 오류(`sqlite3.Error`)와 잠금을 쓸 수
    없는 오류(`OSError`)는 그대로 던진다. CLI가 종료 코드 2로 끝낸다(`cli.run`).
    """
    before = None  # 수집하는 동안만 있다. 그 전의 마지막 실행 ID
    try:
        echo(t("collect.watch.started", interval=_interval_text(interval_min)))
        while True:
            started = clock()
            echo(t("collect.watch.collecting", time=_local(started)))
            before = last_run_id(conn)
            run_id = run_cycle(conn, interval_min)
            if run_id is None:
                echo(t("collect.watch.locked"))
            else:
                for line in run_lines(conn, run_id):
                    echo(line)
            # 출력하다 멈추면 알림을 한 번 더 보인다. 못 보고 놓치는 것보다 낫다.
            before = None
            _wait(started, interval_min * 60, echo, clock, sleep)
    except KeyboardInterrupt:
        # 수집 도중이었으면 `run_cycle()`이 기록을 마무리하고 잠금을 푼 뒤다.
        if before is not None:
            for line in interrupted_lines(conn, before):
                echo(line)
        echo(t("collect.watch.stopped"))


def _wait(
    started: float,
    interval_sec: float,
    echo: Callable[[str], None],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    """수집을 시작한 시각에서 한 주기가 지날 때까지 기다린다."""
    until = started + interval_sec
    now = clock()
    if started - _CLOCK_SLACK_SEC <= now < until:
        echo(t("collect.watch.next", time=_local(until, round_up=True)))
    while started - _CLOCK_SLACK_SEC <= now < until:
        sleep(min(until - now, _NAP_SEC))
        now = clock()


def run_lines(conn: sqlite3.Connection, run_id: int) -> list[str]:
    """실행 하나의 결과와 알림. `run_cycle()`은 실행 ID만 돌려주므로 DB의 기록에서 읽는다."""
    run = conn.execute("SELECT * FROM sync_run WHERE id = ?", (run_id,)).fetchone()
    counts, errors = json.loads(run["counts"]), json.loads(run["errors"])
    lines = []
    for source in SOURCES:
        report = _source_report(
            conn, source, run["started_at"], counts.get(source), errors.get(source)
        )
        lines += source_lines(conn, report)
    lines.append(t(f"collect.watch.done_{run['status']}", count=sum(counts.values())))
    return lines + alert_lines(load_alerts(conn, run_id))


def interrupted_lines(conn: sqlite3.Connection, before: int) -> list[str]:
    """수집 도중 멈춘 실행의 알림. 다음 실행에서는 다시 나오지 않으므로 멈출 때 보인다.

    `before`는 수집하기 전의 마지막 실행 ID다. 실행을 기록하기 전에 멈췄으면 보일 것이 없다.
    """
    run_id = last_run_id(conn)
    return alert_lines(load_alerts(conn, run_id)) if run_id > before else []


def _source_report(
    conn: sqlite3.Connection,
    source: str,
    started_at: str,
    saved: int | None,
    error: str | None,
) -> SourceReport:
    """`sync_run`과 `source_state`의 기록에서 출처 하나의 결과를 되살린다.

    갱신한 건수는 기록에 없어 화면에도 없다(`sync_run.counts`는 검색에서 저장한 건수다).
    """
    row = conn.execute(
        "SELECT last_success_at, resume_at FROM source_state WHERE source = ?",
        (source,),
    ).fetchone()
    last, resume = (None, None) if row is None else tuple(row)
    error, refresh_error, refresh_limited = split_errors(source, error or "")
    limited = error is not None and limit_error(source, "") in error
    if saved is not None:
        state = "ok" if error is None else "partial"
    elif error is not None:
        state = "waiting" if limited else "failed"
    else:
        # 검색한 기록이 없으면 검색하지 않은 것이다. arXiv는 같은 UTC 날짜의 결과를 다시 쓴다(§3.1).
        same_day = last is not None and last[:10] == started_at[:10]
        state = "today" if source == "arxiv" and same_day else "not_due"
    return SourceReport(
        source,
        state,
        saved or 0,
        error,
        resume,
        last,
        limited,
        refresh_limited=refresh_limited,
        refresh_error=refresh_error,
    )


def _interval_text(minutes: int) -> str:
    """`--interval`에 쓰는 형식. 예: `30m`, `2h`."""
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def _local(timestamp: float, *, round_up: bool = False) -> str:
    at = format_utc(datetime.fromtimestamp(timestamp, UTC))
    return local_time(at, round_up=round_up)
