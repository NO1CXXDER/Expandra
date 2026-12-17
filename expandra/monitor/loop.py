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

from expandra.common.text import for_terminal
from expandra.common.timeutil import parse_utc
from expandra.i18n import t
from expandra.monitor.alerts import alert_lines, load_alerts
from expandra.monitor.watch import _saved_interval, run_cycle

# 한 번에 자는 최대 시간(초). 절전에서 깨어나거나 시계가 바뀐 것을 이 안에 알아챈다.
_NAP_SEC = 30.0
# 시계가 이만큼(초)까지 돌아간 것은 자동 시각 맞춤으로 보고 무시한다.
_CLOCK_SLACK_SEC = 60.0

# 한도에 걸린 출처의 `sync_run.errors`에 들어 있는 글(`watch.py`가 적는다)
_LIMITED = "rate limited until"

_NAMES = {
    "github": "GitHub",
    "huggingface": "Hugging Face",
    "arxiv": "arXiv",
    "hackernews": "Hacker News",
}


def watch_loop(
    conn: sqlite3.Connection,
    interval_min: int | None,
    echo: Callable[[str], None],
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """주기마다 수집하고 종료 코드를 돌려준다. Ctrl+C로 끝내면 0, 주기가 없으면 1이다.

    `interval_min`이 None이면 저장한 주기를 쓴다. 값이 있으면 이번 실행에만 쓰고 저장하지 않는다.
    주기는 시작할 때 한 번 정한다. `echo`는 Rich 마크업인 글 한 줄을 출력한다.

    다른 수집이 잠금을 잡고 있으면 그 주기만 건너뛴다. DB 오류(`sqlite3.Error`)와 잠금을 쓸 수
    없는 오류(`OSError`)는 그대로 던진다. CLI가 종료 코드 2로 끝낸다(`cli.run`).
    """
    if interval_min is None:
        interval_min = _saved_interval(conn)
    if interval_min is None:
        echo(t("collect.watch.no_interval"))
        return 1
    try:
        echo(t("collect.watch.started", interval=_interval_text(interval_min)))
        while True:
            started = clock()
            echo(t("collect.watch.collecting", time=_local(started)))
            run_id = run_cycle(conn, interval_min)
            if run_id is None:
                echo(t("collect.watch.locked"))
            else:
                for line in run_lines(conn, run_id):
                    echo(line)
                for line in alert_lines(load_alerts(conn, run_id)):
                    echo(line)
            _wait(started, interval_min * 60, echo, clock, sleep)
    except KeyboardInterrupt:
        # 수집 도중이었으면 `run_cycle()`이 기록을 마무리하고 잠금을 푼 뒤다.
        echo(t("collect.watch.stopped"))
        return 0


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
        echo(t("collect.watch.next", time=_local(until)))
    while started - _CLOCK_SLACK_SEC <= now < until:
        sleep(min(until - now, _NAP_SEC))
        now = clock()


def run_lines(conn: sqlite3.Connection, run_id: int) -> list[str]:
    """실행 하나의 결과. 다 받지 못한 출처는 재개 시각이나 마지막 성공과 기존 자료도 보인다(§3.1)."""
    run = conn.execute("SELECT * FROM sync_run WHERE id = ?", (run_id,)).fetchone()
    counts, errors = json.loads(run["counts"]), json.loads(run["errors"])
    lines = []
    for source, name in _NAMES.items():
        if source in errors:
            lines += _problem_lines(conn, source, counts.get(source), errors[source])
        elif source in counts:
            lines.append(t("collect.sync.source_ok", source=name, count=counts[source]))
        else:
            # 기록이 없으면 부르지 않은 것이다. 이번 주기에 할 일이 없었다는 것을 보인다.
            today = source == "arxiv" and _succeeded_on(conn, source, run["started_at"])
            key = "source_today" if today else "source_not_due"
            lines.append(t(f"collect.sync.{key}", source=name))
    lines.append(t(f"collect.watch.done_{run['status']}", count=sum(counts.values())))
    return lines


def _succeeded_on(conn: sqlite3.Connection, source: str, at: str) -> bool:
    """마지막 성공이 `at`과 같은 UTC 날짜인가. arXiv는 그날의 결과를 다시 쓴다(§3.1)."""
    row = conn.execute(
        "SELECT last_success_at FROM source_state WHERE source = ?", (source,)
    ).fetchone()
    return row is not None and (row[0] or "")[:10] == at[:10]


def _problem_lines(
    conn: sqlite3.Connection, source: str, saved: int | None, error: str
) -> list[str]:
    state = conn.execute(
        "SELECT last_success_at, resume_at FROM source_state WHERE source = ?",
        (source,),
    ).fetchone()
    last, resume = (None, None) if state is None else tuple(state)
    limited = _LIMITED in error
    values = {
        "source": _NAMES[source],
        "count": saved,
        "resume": _local_utc(resume),
        "error": for_terminal(error),
    }
    if saved is not None:
        key = "source_partial" if limited else "source_partial_error"
        return [t(f"collect.sync.{key}", **values)]
    kept = conn.execute(
        "SELECT count(*) FROM item WHERE source = ?", (source,)
    ).fetchone()[0]
    key = "source_waiting" if limited else "source_failed"
    return [
        t(f"collect.sync.{key}", **values),
        t("collect.sync.kept", last=_local_utc(last), count=kept),
    ]


# --- 화면 표시 ------------------------------------------------------------------


def _interval_text(minutes: int) -> str:
    """`--interval`에 쓰는 형식. 예: `30m`, `2h`."""
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def _local(timestamp: float) -> str:
    """현지 시각(협업 문서 §4.1의 5번)."""
    return f"{datetime.fromtimestamp(timestamp, UTC).astimezone():%Y-%m-%d %H:%M}"


def _local_utc(at: str | None) -> str:
    when = parse_utc(at) if at else None
    return t("collect.sync.never") if when is None else _local(when.timestamp())
