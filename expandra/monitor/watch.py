"""수집 실행(A). 협업 문서 §3.1 "호출 한도, 재시도, 장애"와 "sync, watch, 알림", §4.1의 4번.

- `run_sync()`: 네 출처를 한 번 수집한다. `sync` 명령이 부른다.
- `run_cycle()`: 주기가 된 출처만 수집한다. `watch`와 수용 시나리오가 부른다.

출처마다 네트워크에서 모두 받은 뒤, 항목과 출처 상태를 한 트랜잭션으로 저장한다. 한 출처가
실패해도 나머지는 계속하고, 실패한 출처의 자료는 쓰지 않는다.

새 후보를 저장한 출처는 이어서 기존 관심 항목의 지표를 갱신한다(`refresh.py`). 주기가 되지 않은
출처도 갱신은 한다.

모두 저장한 뒤 새 기술과 새 버전의 알림을 `alert`에 적는다(`alerts.py`). 화면에는 부르는 쪽이
`load_alerts()`로 읽어 보인다.
"""

import contextlib
import json
import logging
import random
import re
import sqlite3
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from expandra.collect import (
    DetailResult,
    SearchResult,
    arxiv,
    github,
    hackernews,
    huggingface,
)
from expandra.collect.http import SourceClient, SourceError
from expandra.common.limits import SOURCES
from expandra.common.timeutil import now_utc, parse_utc
from expandra.monitor.alerts import save_alerts
from expandra.monitor.refresh import RefreshReport, refresh_source
from expandra.recommend.profile import search_terms
from expandra.refine.merge import SaveResult, current_tech_id, save_items
from expandra.store import lock
from expandra.store.settings import get_setting

log = logging.getLogger(__name__)

_COLLECTORS = {
    "github": github,
    "huggingface": huggingface,
    "arxiv": arxiv,
    "hackernews": hackernews,
}

# 주기를 잴 때 봐주는 차이. 시각을 초 단위로 적으므로 1초 차이로 한 주기를 거르지 않게 한다.
_DUE_SLACK = timedelta(seconds=5)

# 상세 조회를 시도하는 최대 횟수. 실패가 이어져 멈추면, 실패한 것을 뺀 나머지로 한 번 더 한다.
# 이때는 순서를 실행마다 다르게 섞는다. 늘 실패하는 항목이 앞에 많아도 뒤의 항목까지 차례가
# 오게 하기 위해서다.
_DETAIL_ROUNDS = 2

# 알림을 적지 못한 실행은 `sync_run.errors`의 이 키에 이유를 적는다. 나머지 키는 출처 이름이다.
ALERTS_KEY = "alerts"
_ALERT_ERROR_MAX = 200


# --- 결과 --------------------------------------------------------------------


@dataclass(frozen=True)
class SourceReport:
    """출처 하나의 결과.

    `state`는 새 후보 검색의 결과다. 지표 갱신의 문제는 `refresh_*`에 따로 있다.
    - "ok": 모두 받았다
    - "partial": 받은 것은 저장했고 일부를 다음 실행으로 미뤘다
    - "failed": 저장한 자료가 없다
    - "waiting": 한도 재개 시각 전이라 부르지 않았다
    - "today": arXiv를 오늘(UTC) 이미 받아 저장된 결과를 쓴다
    - "not_due": 탐색 주기가 되지 않았다
    """

    source: str
    state: str
    saved: int = 0
    error: str | None = None  # 검색에서 받지 못한 것의 이유
    resume_at: str | None = None  # 다음에 부를 수 있는 시각. 모두 받았어도 있을 수 있다
    last_success_at: str | None = None  # 이번 실행 전의 마지막 성공
    limited: bool = False  # 한도 때문에 남은 조회를 미뤘다
    new_tech_ids: list[int] = field(default_factory=list)
    new_versions: list[tuple[int, str]] = field(default_factory=list)
    refreshed: int = 0  # 지표를 갱신한 기존 항목 수
    refresh_limited: bool = False  # 한도 때문에 남은 갱신을 미뤘다
    refresh_error: str | None = (
        None  # 한도가 아닌 이유로 갱신하지 못한 것이 있으면 그 이유
    )

    @property
    def stored(self) -> bool:
        """이번 실행에서 받아 저장한 것이 있다."""
        return self.state in ("ok", "partial") or self.refreshed > 0


@dataclass(frozen=True)
class RunReport:
    run_id: int
    status: str  # sync_run.status: "ok", "partial", "failed"
    sources: list[SourceReport]
    new_tech_ids: list[int]  # 실행이 끝난 때 남아 있는 새 기술
    new_versions: list[tuple[int, str]]  # (기술 ID, 릴리스 태그)


# 출처 수집을 시작할 때(None)와 끝낼 때(결과) 부른다. 화면 표시용이다.
Progress = Callable[[str, SourceReport | None], None]


@dataclass(frozen=True)
class _State:
    """`source_state` 한 행. 행이 없으면 기본값이다."""

    last_success_at: str | None = None
    resume_at: str | None = None
    query_offset: int = 0


# --- 부르는 함수 ----------------------------------------------------------------


def run_sync(
    conn: sqlite3.Connection, progress: Progress | None = None
) -> RunReport | None:
    """네 출처를 한 번 수집한다. 다른 수집이 잠금을 잡고 있으면 None.

    탐색 주기는 보지 않는다. 한도 재개 시각 전인 출처와 오늘 이미 받은 arXiv는 건너뛴다.
    오류는 `run_cycle()`과 같다.
    """
    return _locked_run(conn, None, progress)


def run_cycle(conn: sqlite3.Connection, interval_min: int | None = None) -> int | None:
    """주기가 된 출처를 수집 · 갱신 · 알림하고 sync_run id를 돌려준다.

    interval_min이 None이면 interval.default를 읽고, 값이 있으면 이번 실행에만 쓴다. 저장된
    주기도 없으면 모든 출처를 수집한다(`watch`는 부르기 전에 `init`을 안내한다).
    다른 수집이 잠금을 잡고 있으면 None. None은 잠금 경합에만 쓴다.

    DB 오류(`sqlite3.Error`)와 잠금을 쓸 수 없는 오류(`OSError`)는 경고를 남기고 그대로 던진다.
    부르는 쪽은 잠금 경합(None)이면 그 주기만 건너뛰고, 오류면 멈춘다. CLI는 이 오류를
    종료 코드 2로 끝낸다(`cli.run`). 잡은 잠금은 오류가 나도 푼다.
    """
    if interval_min is None:
        interval_min = saved_interval(conn)
    report = _locked_run(conn, interval_min, None)
    return None if report is None else report.run_id


def saved_interval(conn: sqlite3.Connection) -> int | None:
    """설정 `interval.default`(분). 없거나 잘못됐으면 None."""
    value = get_setting(conn, "interval.default").strip()
    if not value:
        return None
    # `parse_interval()`의 최댓값(999999h)이 8자리다.
    if not re.fullmatch(r"0*[1-9][0-9]{0,7}", value):
        log.warning("저장된 탐색 주기를 읽지 못했습니다.")
        return None
    return int(value)


def last_run_id(conn: sqlite3.Connection) -> int:
    """마지막 실행의 ID. 없으면 0. 멈춘 실행의 알림을 찾을 때 쓴다."""
    return conn.execute("SELECT coalesce(max(id), 0) FROM sync_run").fetchone()[0]


_LIMITED = "rate limited until "


def limit_error(source: str, resume_at: str) -> str:
    """한도에 걸린 출처의 `sync_run.errors`에 적는 글. `loop.py`가 이것으로 한도를 알아본다."""
    return f"{source}: {_LIMITED}{resume_at}"


def join_errors(report: SourceReport) -> str | None:
    """`sync_run.errors`에 적는 글. 검색의 이유 뒤에 갱신의 이유를 잇는다."""
    limit = f"{_LIMITED}{report.resume_at}" if report.refresh_limited else None
    refresh = "; ".join(e for e in (report.refresh_error, limit) if e)
    if refresh:
        refresh = _refresh_mark(report.source) + refresh
    return "; ".join(e for e in (report.error, refresh) if e) or None


def split_errors(source: str, text: str) -> tuple[str | None, str | None, bool]:
    """`join_errors()`가 이은 글을 `SourceReport`의 (error, refresh_error, refresh_limited)로 나눈다."""
    search, _, refresh = text.partition(_refresh_mark(source))
    error, limited, _ = refresh.partition(_LIMITED)
    return (
        search.removesuffix("; ") or None,
        error.removesuffix("; ") or None,
        bool(limited),
    )


def _refresh_mark(source: str) -> str:
    return f"{source} refresh: "


# --- 실행 하나 ------------------------------------------------------------------


def _db_file(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main" and row[2]:
            return Path(row[2])
    return None


def _locked_run(
    conn: sqlite3.Connection, interval_min: int | None, progress: Progress | None
) -> RunReport | None:
    try:
        path = _db_file(conn)
        held = lock.acquire(path) if path is not None else None
        if path is not None and held is None:
            return None
        try:
            return _run(conn, interval_min, progress)
        finally:
            if held is not None:
                held.release()
    except (sqlite3.Error, OSError) as exc:
        log.warning("수집을 실행하지 못했습니다: %s", exc)
        raise


def _run(
    conn: sqlite3.Connection, interval_min: int | None, progress: Progress | None
) -> RunReport:
    started_at = now_utc()
    with conn:
        # 잠금을 쥐고 있으므로 '실행 중'으로 남은 기록은 중간에 꺼진 수집이다.
        conn.execute(
            "UPDATE sync_run SET status = 'failed', finished_at = ? "
            "WHERE status = 'running'",
            (started_at,),
        )
        run_id = conn.execute(
            "INSERT INTO sync_run (started_at, status) VALUES (?, 'running')",
            (started_at,),
        ).lastrowid
    reports: list[SourceReport] = []
    try:
        terms = search_terms(conn)
        for source in SOURCES:
            _collect_source(
                conn, source, terms, run_id, started_at, interval_min, progress, reports
            )
            if progress is not None:
                progress(source, reports[-1])
        status = _run_status(reports)
    except BaseException:
        # Ctrl+C나 DB 오류. 이미 저장한 출처는 남아 있다.
        _finish_interrupted(conn, run_id, reports)
        raise
    try:
        return _close(conn, run_id, status, reports)
    except KeyboardInterrupt:
        # 적던 알림은 되돌아갔다. 다음 실행에서는 새것이 아니므로 다시 적고 닫은 뒤 멈춘다.
        with contextlib.suppress(sqlite3.Error):
            _close(conn, run_id, status, reports)
        raise


def _close(
    conn: sqlite3.Connection, run_id: int, status: str, reports: list[SourceReport]
) -> RunReport:
    """알림을 적고 실행을 닫는다. 알림까지 적은 뒤에야 실행의 상태를 확정한다.

    알림을 적지 못하면(DB 오류) 그 실행의 알림은 하나도 남지 않는다. 수집한 자료는 이미 저장돼
    있으므로 그대로 두고, 실행을 성공으로 남기지 않는다. "ok"였으면 "partial"로 닫고 이유를
    `sync_run.errors`의 "alerts"에 적은 뒤, 오류를 그대로 던진다(§4.4). 실행을 닫는 것도
    실패하면 '실행 중'으로 남고 다음 실행이 "failed"로 정리한다.
    """
    try:
        report = _run_report(conn, run_id, status, reports)
        save_alerts(
            conn, report
        )  # 적는 것만 한다. 읽기 오류를 '알림을 못 적었다'로 남기지 않는다
    except sqlite3.Error as exc:
        log.warning("알림을 적지 못했습니다: %s", type(exc).__name__)
        closed = "failed" if status == "failed" else "partial"
        with contextlib.suppress(sqlite3.Error):  # 알림의 오류를 알리는 것이 먼저다
            _finish(conn, run_id, closed, reports, alert_error=_alert_error(exc))
        raise
    _finish(conn, run_id, status, reports)
    return report


def _alert_error(exc: sqlite3.Error) -> str:
    """`sync_run.errors`의 "alerts"에 적는 글. SQLite가 만든 오류 글(표 · 열 · 제약 이름)만 적는다."""
    text = " ".join(str(exc).split())[:_ALERT_ERROR_MAX]
    return ": ".join(part for part in ("alerts", type(exc).__name__, text) if part)


def _run_report(
    conn: sqlite3.Connection, run_id: int, status: str, reports: list[SourceReport]
) -> RunReport:
    return RunReport(
        run_id,
        status,
        reports,
        new_tech_ids=_alive(conn, (i for r in reports for i in r.new_tech_ids)),
        new_versions=[
            (tech_id, tag)
            for report in reports
            for old_id, tag in report.new_versions
            if (tech_id := current_tech_id(conn, old_id)) is not None
        ],
    )


def _alive(conn: sqlite3.Connection, tech_ids) -> list[int]:
    """같은 실행에서 다른 기술에 합쳐진 것을 뺀다. 합쳐진 쪽은 원래 있던 기술이거나 목록에 있다."""
    return [i for i in tech_ids if current_tech_id(conn, i) == i]


def _run_status(reports: list[SourceReport]) -> str:
    """부른 출처가 모두 실패했으면 "failed". 부르지 않은 출처는 성공으로 치지 않는다.

    지표 갱신만 못 했으면 "failed"가 아니라 "partial"이다.
    """
    states = {report.state for report in reports}
    if not states & {"partial", "failed", "waiting"}:
        missed = any(r.refresh_limited or r.refresh_error for r in reports)
        return "partial" if missed else "ok"
    if "failed" in states and not any(report.stored for report in reports):
        return "failed"
    return "partial"


def _finish(
    conn: sqlite3.Connection,
    run_id: int,
    status: str,
    reports: list[SourceReport],
    alert_error: str | None = None,
) -> None:
    counts = {r.source: r.saved for r in reports if r.state in ("ok", "partial")}
    errors = {r.source: text for r in reports if (text := join_errors(r))}
    if alert_error is not None:
        errors[ALERTS_KEY] = alert_error  # 출처 이름이 아닌 키는 이것뿐이다
    with conn:
        conn.execute(
            "UPDATE sync_run SET finished_at = ?, status = ?, counts = ?, errors = ? "
            "WHERE id = ?",
            (now_utc(), status, json.dumps(counts), json.dumps(errors), run_id),
        )


def _finish_interrupted(
    conn: sqlite3.Connection, run_id: int, reports: list[SourceReport]
) -> None:
    """멈춘 실행을 기록한다. 먼저 저장한 출처의 알림도 적는다. 다음 실행에서는 새것이 아니다."""
    saved = any(report.stored for report in reports)
    status = "partial" if saved else "failed"
    # 원래 오류를 알리는 것이 먼저다. 알림을 못 적었으면 `_close()`가 이유를 남긴다. 여기서 난
    # 다른 오류가 원래 오류를 가리지 않게 모두 삼킨다. 닫지 못한 실행은 다음 실행이 정리한다.
    try:
        _close(conn, run_id, status, reports)
    except Exception as exc:
        log.warning("멈춘 실행을 닫지 못했습니다: %s", type(exc).__name__)


# --- 출처 하나 ------------------------------------------------------------------


def _collect_source(
    conn: sqlite3.Connection,
    source: str,
    terms: dict[str, list[str]],
    run_id: int,
    started_at: str,
    interval_min: int | None,
    progress: Progress | None,
    reports: list[SourceReport],
) -> None:
    """출처 하나를 검색해 저장하고, 같은 클라이언트로 기존 항목의 지표를 갱신한다.

    결과는 `reports`에 넣는다. 검색을 저장하면 바로 넣고 갱신한 뒤 고친다. 갱신하다 DB 오류나
    Ctrl+C로 멈춰도, 이미 저장한 것의 기록과 알림이 남게 하기 위해서다.
    """
    state = _read_state(conn, source)
    last = state.last_success_at
    now = parse_utc(started_at)
    resume = _time(state.resume_at)
    if resume is not None and now < resume:
        error = limit_error(source, state.resume_at)
        reports.append(
            SourceReport(
                source, "waiting", 0, error, state.resume_at, last_success_at=last
            )
        )
        return
    due = _is_due(_time(last), now, interval_min)
    if due and progress is not None:
        progress(source, None)
    try:
        opened = _COLLECTORS[source].open_client()
    except Exception as exc:
        reports.append(_failed(conn, source, exc, None, last))
        return
    with opened as client:
        if due:
            report = _search(conn, client, source, terms, state, run_id, started_at)
        else:
            report = SourceReport(source, "not_due", last_success_at=last)
        reports.append(report)
        # 한도에 걸렸거나 실패한 출처의 남은 조회를 멈춘다(§3.1). 주기가 되지 않았어도 갱신은 한다.
        if report.state != "failed" and not report.limited:
            reports[-1] = _refresh(conn, client, report, started_at)


def _search(
    conn: sqlite3.Connection,
    client: SourceClient,
    source: str,
    terms: dict[str, list[str]],
    state: _State,
    run_id: int,
    started_at: str,
) -> SourceReport:
    """새 후보를 찾아 저장한다. 출처의 실패는 예외가 아니라 결과로 돌려준다."""
    last = state.last_success_at
    blocked_until = None
    try:
        try:
            fetched = _fetch(conn, client, source, terms, state, run_id)
        finally:
            # 실패했더라도 한도를 다 썼으면 재개 시각은 지켜야 한다.
            blocked_until = client.next_allowed_at()
        if fetched is None:
            return SourceReport(source, "today", last_success_at=last)
        found, detail = fetched
        resume_at = _latest(found.resume_at, detail.resume_at, blocked_until)
        saved = _save(conn, source, found, detail, started_at, resume_at)
    except sqlite3.Error:
        raise
    except Exception as exc:
        return _failed(conn, source, exc, blocked_until, last)
    except BaseException:
        # Ctrl+C로 멈춰도 재개 시각은 지킨다. 적지 못해도 멈추는 것이 먼저다.
        if blocked_until is not None:
            with contextlib.suppress(sqlite3.Error):
                _save_resume(conn, source, blocked_until)
        raise

    deferred_until = _latest(found.resume_at, detail.resume_at)
    problems = [found.error, detail.error]
    if deferred_until is not None:
        problems.append(limit_error(source, deferred_until))
    error = "; ".join(p for p in problems if p) or None
    if error is None:
        outcome = "ok"
    elif found.succeeded or deferred_until is not None:
        outcome = "partial"
    else:
        outcome = "failed"  # 성공한 질의가 없다. 다음 실행은 이어지는 질의를 쓴다
    return SourceReport(
        source,
        outcome,
        saved.saved,
        error,
        resume_at,
        last,
        limited=deferred_until is not None,
        new_tech_ids=saved.new_tech_ids,
        new_versions=saved.new_versions,
    )


def _failed(
    conn: sqlite3.Connection,
    source: str,
    exc: Exception,
    blocked_until: str | None,
    last: str | None,
) -> SourceReport:
    """한 출처의 실패로 나머지를 멈추지 않는다(§3.1).

    SourceError의 글에는 토큰과 검색어가 없다. 예상하지 못한 오류의 글에는 응답 내용이 있을 수
    있어 종류만 적는다.
    """
    error = str(exc) if isinstance(exc, SourceError) else _unexpected(source, exc)
    log.warning("%s 수집에 실패했습니다: %s", source, error)
    if blocked_until is not None:
        _save_resume(conn, source, blocked_until)
    return SourceReport(source, "failed", 0, error, blocked_until, last_success_at=last)


def _unexpected(source: str, exc: Exception) -> str:
    where = traceback.format_tb(exc.__traceback__)  # 오류의 글은 넣지 않는다
    log.debug("예상하지 못한 오류\n%s", "".join(where))
    return f"{source}: {type(exc).__name__}"


def _refresh(
    conn: sqlite3.Connection,
    client: SourceClient,
    report: SourceReport,
    started_at: str,
) -> SourceReport:
    """기존 항목의 지표를 갱신하고 결과를 더한다(§3.1 "지표 기록과 갱신").

    갱신의 문제로 검색 결과(`state`, `error`)를 바꾸지 않고 `refresh_*`에 따로 적는다.
    재개 시각은 `refresh_source()`가 직접 저장하므로 여기서 다시 쓰지 않는다.
    """
    source = report.source
    try:
        done = refresh_source(conn, client, source, started_at)
    except sqlite3.Error:
        raise
    except Exception as exc:
        done = RefreshReport(source, error=_unexpected(source, exc))
        log.warning("%s 지표 갱신에 실패했습니다: %s", source, done.error)
    versions = dict.fromkeys([*report.new_versions, *done.new_versions])
    return replace(
        report,
        resume_at=_latest(report.resume_at, done.resume_at),
        new_versions=list(versions),
        refreshed=done.refreshed,
        refresh_limited=done.limited,
        refresh_error=done.error and done.error.removeprefix(f"{source}: "),
    )


def _fetch(
    conn: sqlite3.Connection,
    client: SourceClient,
    source: str,
    terms: dict[str, list[str]],
    state: _State,
    run_id: int,
) -> tuple[SearchResult, DetailResult] | None:
    """네트워크에서 모두 받는다. DB는 읽기만 하고, 그동안 트랜잭션을 열어 두지 않는다."""
    nothing = DetailResult({})
    if source == "arxiv":
        found = arxiv.search(client, state.last_success_at)
        return None if found is None else (found, nothing)
    if source == "hackernews":
        return hackernews.search(client, terms), nothing
    collector = _COLLECTORS[source]
    found = collector.search(client, terms, state.query_offset)
    if found.resume_at is not None:
        return found, nothing  # 한도에 걸린 출처의 남은 조회를 멈춘다(§3.1)
    if found.error is not None and not found.succeeded:
        return found, nothing  # 질의가 모두 거절됐다. 실패한 출처의 자료는 쓰지 않는다
    wanted = _detail_targets(conn, source, found)
    # 미뤄 둔 항목 가운데 이번 검색에 다시 나오지 않은 것은, 수집기가 지금도 수집 대상인지
    # 확인한 뒤에 받는다(기획서 §6.1).
    confirmed = frozenset(item.external_id for item in found.items)
    return found, _fetch_details(collector, client, wanted, run_id, confirmed)


def _fetch_details(
    collector,
    client: SourceClient,
    wanted: list[str],
    run_id: int,
    confirmed: frozenset[str],
) -> DetailResult:
    details: dict = {}
    failed: list[str] = []
    error = None
    for _ in range(_DETAIL_ROUNDS):
        if not wanted:
            break
        result = collector.fetch_details(client, wanted, confirmed=confirmed)
        details |= result.details
        failed += result.failed
        error = result.error or error
        if result.resume_at is not None:
            return DetailResult(details, result.resume_at, error, failed)
        wanted = [i for i in wanted if i not in details and i not in failed]
        random.Random(run_id).shuffle(wanted)
    return DetailResult(details, None, error, failed)


def _detail_targets(
    conn: sqlite3.Connection, source: str, found: SearchResult
) -> list[str]:
    """상세 조회할 항목: 지난 실행에서 미룬 것(원문만 받다 멈춘 것이 맨 앞), 그다음 새로 찾은 것."""
    rows = conn.execute(
        "SELECT external_id, detail_checked_at FROM item "
        "LEFT JOIN document ON document.item_id = item.id WHERE source = ? "
        "ORDER BY document.item_id IS NULL, item.id",
        (source,),
    ).fetchall()
    pending = [row["external_id"] for row in rows if row["detail_checked_at"] is None]
    known = {row["external_id"].lower() for row in rows}
    new = [i.external_id for i in found.items if i.external_id.lower() not in known]
    return pending + new


# --- source_state -------------------------------------------------------------


def _read_state(conn: sqlite3.Connection, source: str) -> _State:
    row = conn.execute(
        "SELECT last_success_at, resume_at, query_offset FROM source_state "
        "WHERE source = ?",
        (source,),
    ).fetchone()
    return _State() if row is None else _State(*row)


def _save(
    conn: sqlite3.Connection,
    source: str,
    found: SearchResult,
    detail: DetailResult,
    started_at: str,
    resume_at: str | None,
) -> SaveResult:
    """항목과 출처 상태를 한 트랜잭션으로 저장한다(§4.1의 4번).

    `last_success_at`은 실행을 시작한 시각이다. 끝난 시각을 적으면 수집에 걸린 시간만큼 다음
    주기가 밀려, 같은 간격으로 부르는 `watch`가 한 주기씩 거르게 된다.
    """
    success = started_at if found.succeeded else None
    with conn:
        saved = save_items(conn, source, found.items, detail.details)
        conn.execute(
            "INSERT INTO source_state (source, last_success_at, resume_at, query_offset) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(source) DO UPDATE SET "
            "last_success_at = coalesce(excluded.last_success_at, last_success_at), "
            "resume_at = excluded.resume_at, query_offset = excluded.query_offset",
            (source, success, resume_at, found.next_offset),
        )
    return saved


def _save_resume(conn: sqlite3.Connection, source: str, resume_at: str) -> None:
    """실패한 출처는 자료를 쓰지 않지만, 서버가 알려 준 재개 시각은 지킨다."""
    with conn:
        conn.execute(
            "INSERT INTO source_state (source, resume_at) VALUES (?, ?) "
            "ON CONFLICT(source) DO UPDATE SET resume_at = excluded.resume_at",
            (source, resume_at),
        )


# --- 시각 --------------------------------------------------------------------


def _time(text: str | None) -> datetime | None:
    return parse_utc(text) if text else None


def _latest(*times: str | None) -> str | None:
    """가장 늦은 시각. 형식이 같아(`YYYY-MM-DDTHH:MM:SSZ`) 글자 순서가 시각 순서다."""
    return max((t for t in times if t), default=None)


def _is_due(last: datetime | None, now: datetime, interval_min: int | None) -> bool:
    if last is None or interval_min is None or last > now:
        return True  # 마지막 성공이 미래면 시계가 바뀐 것이다
    return now - last >= timedelta(minutes=interval_min) - _DUE_SLACK
