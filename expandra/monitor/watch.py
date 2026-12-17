"""수집 실행(A). 협업 문서 §3.1 "호출 한도, 재시도, 장애"와 "sync, watch, 알림", §4.1의 4번.

- `run_sync()`: 네 출처를 한 번 수집한다. `sync` 명령이 부른다.
- `run_cycle()`: 주기가 된 출처만 수집한다. `watch`와 수용 시나리오가 부른다.

출처마다 네트워크에서 모두 받은 뒤, 항목과 출처 상태를 한 트랜잭션으로 저장한다. 한 출처가
실패해도 나머지는 계속하고, 실패한 출처의 자료는 쓰지 않는다.

모두 저장한 뒤 새 기술과 새 버전의 알림을 `alert`에 적는다(`alerts.py`). 화면에는 부르는 쪽이
`load_alerts()`로 읽어 보인다.

아직 없는 것(12/19): 기존 관심 항목의 지표 순환 갱신.
"""

import contextlib
import json
import logging
import random
import re
import sqlite3
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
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
from expandra.monitor.alerts import record_alerts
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


# --- 결과 --------------------------------------------------------------------


@dataclass(frozen=True)
class SourceReport:
    """출처 하나의 결과.

    `state`:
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
    error: str | None = None  # sync_run.errors에 적는 글
    resume_at: str | None = None  # 다음에 부를 수 있는 시각. 모두 받았어도 있을 수 있다
    last_success_at: str | None = None  # 이번 실행 전의 마지막 성공
    limited: bool = False  # 한도 때문에 남은 조회를 미뤘다
    new_tech_ids: list[int] = field(default_factory=list)
    new_versions: list[tuple[int, str]] = field(default_factory=list)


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


def limit_error(source: str, resume_at: str) -> str:
    """한도에 걸린 출처의 `sync_run.errors`에 적는 글. `loop.py`가 이것으로 한도를 알아본다."""
    return f"{source}: rate limited until {resume_at}"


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
            report = _collect_source(
                conn, source, terms, run_id, started_at, interval_min, progress
            )
            reports.append(report)
            if progress is not None:
                progress(source, report)
        status = _run_status(reports)
        _finish(conn, run_id, status, reports)
    except BaseException:
        # Ctrl+C나 DB 오류. 이미 저장한 출처는 남아 있다.
        _finish_interrupted(conn, run_id, reports)
        raise
    report = _run_report(conn, run_id, status, reports)
    try:
        record_alerts(conn, report)
    except KeyboardInterrupt:
        # 적던 것은 되돌아갔다. 다음 실행에서는 새것이 아니므로 다시 적고 멈춘다.
        with contextlib.suppress(sqlite3.Error):
            record_alerts(conn, report)
        raise
    return report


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
    """부른 출처가 모두 실패했으면 "failed". 부르지 않은 출처는 성공으로 치지 않는다."""
    states = {report.state for report in reports}
    if not states & {"partial", "failed", "waiting"}:
        return "ok"
    if "failed" in states and not states & {"ok", "partial"}:
        return "failed"
    return "partial"


def _finish(
    conn: sqlite3.Connection, run_id: int, status: str, reports: list[SourceReport]
) -> None:
    counts = {r.source: r.saved for r in reports if r.state in ("ok", "partial")}
    errors = {r.source: r.error for r in reports if r.error}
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
    saved = any(report.state in ("ok", "partial") for report in reports)
    status = "partial" if saved else "failed"
    try:
        _finish(conn, run_id, status, reports)
        record_alerts(conn, _run_report(conn, run_id, status, reports))
    except sqlite3.Error:
        pass  # 원래 오류를 알리는 것이 먼저다. 남은 기록은 다음 실행이 정리한다.


# --- 출처 하나 ------------------------------------------------------------------


def _collect_source(
    conn: sqlite3.Connection,
    source: str,
    terms: dict[str, list[str]],
    run_id: int,
    started_at: str,
    interval_min: int | None,
    progress: Progress | None,
) -> SourceReport:
    state = _read_state(conn, source)
    last = state.last_success_at
    now = parse_utc(started_at)
    resume = _time(state.resume_at)
    if resume is not None and now < resume:
        error = limit_error(source, state.resume_at)
        return SourceReport(
            source, "waiting", 0, error, state.resume_at, last_success_at=last
        )
    if not _is_due(_time(last), now, interval_min):
        return SourceReport(source, "not_due", last_success_at=last)

    if progress is not None:
        progress(source, None)
    blocked_until = None
    try:
        with _COLLECTORS[source].open_client() as client:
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
        # 한 출처의 실패로 나머지를 멈추지 않는다(§3.1). SourceError의 글에는 토큰과 검색어가
        # 없다. 예상하지 못한 오류의 글에는 응답 내용이 있을 수 있어 종류만 적는다.
        known = isinstance(exc, SourceError)
        error = str(exc) if known else f"{source}: {type(exc).__name__}"
        log.warning("%s 수집에 실패했습니다: %s", source, error)
        if not known:
            where = traceback.format_tb(exc.__traceback__)  # 오류의 글은 넣지 않는다
            log.debug("예상하지 못한 오류\n%s", "".join(where))
        if blocked_until is not None:
            _save_resume(conn, source, blocked_until)
        return SourceReport(
            source, "failed", 0, error, blocked_until, last_success_at=last
        )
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
        outcome = "failed"  # 모든 질의가 거절됐다. 다음 실행은 이어지는 질의를 쓴다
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
    return found, _fetch_details(collector, client, wanted, run_id)


def _fetch_details(
    collector, client: SourceClient, wanted: list[str], run_id: int
) -> DetailResult:
    details: dict = {}
    failed: list[str] = []
    error = None
    for _ in range(_DETAIL_ROUNDS):
        if not wanted:
            break
        result = collector.fetch_details(client, wanted)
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
