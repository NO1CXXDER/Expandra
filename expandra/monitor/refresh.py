"""기존 관심 항목의 지표 순환 갱신(A). 협업 문서 §3.1 "지표 기록과 갱신".

`refresh_source()` 하나를 부른다. 출처 하나의 새 후보 검색과 저장이 끝난 뒤, 같은 클라이언트로
부른다. 검색에서 본 항목을 DB의 `item.last_seen`으로 알아보기 때문이다.

- 출처마다 한 시간(UTC)에 `REFRESH_PER_HOUR`건까지 조회한다. 실패했거나 더는 공개가 아닌
  항목도 요청을 보냈으므로 센다. 한도에 걸려 거절된 항목은 세지 않는다.
- `filter_relevant()`가 돌려준 기술의 항목을 마지막 관측이 오래된 것부터 고른다.
- 네트워크에서 모두 받은 뒤 한 트랜잭션으로 저장한다. 관측하지 못한 값은 쓰지 않는다.
"""

import contextlib
import logging
import random
import sqlite3
from dataclasses import dataclass, field, replace

from expandra.collect import (
    Candidate,
    Detail,
    Refresh,
    RefreshResult,
    github,
    hackernews,
    huggingface,
)
from expandra.collect.http import SourceClient
from expandra.common.limits import REFRESH_PER_HOUR
from expandra.common.timeutil import now_utc
from expandra.recommend.relevance import filter_relevant
from expandra.refine.merge import save_items

log = logging.getLogger(__name__)

# arXiv는 인기 지표가 없어 갱신하지 않는다(§3.1).
_COLLECTORS = {
    "github": github,
    "huggingface": huggingface,
    "hackernews": hackernews,
}


@dataclass(frozen=True)
class RefreshReport:
    """출처 하나의 갱신 결과. 조회할 것이 없었으면 모두 기본값이다."""

    source: str
    refreshed: int = 0  # 새로 관측해 저장한 항목 수
    new_versions: list[tuple[int, str]] = field(default_factory=list)  # (기술 ID, 태그)
    resume_at: str | None = None  # 다음에 부를 수 있는 시각. 모두 받았어도 있을 수 있다
    limited: bool = False  # 한도 때문에 남은 갱신을 미뤘다
    error: str | None = None  # 한도가 아닌 이유로 못 받은 것이 있으면 마지막 오류


@dataclass(frozen=True)
class _Target:
    """갱신할 항목 하나."""

    item_id: int
    external_id: str
    release_only: bool  # 지표는 이번 실행의 검색에서 이미 봤다(GitHub)
    detail_checked: bool  # 상세 조회를 한 적이 있다
    alerts: bool  # 새 릴리스를 '새 버전'으로 알릴 수 있다


def refresh_source(
    conn: sqlite3.Connection, client: SourceClient, source: str, started_at: str
) -> RefreshReport:
    """출처 하나의 기존 항목을 갱신하고 저장한다.

    `started_at`은 이번 실행을 시작한 시각(`sync_run.started_at`)이다. 그 뒤에 관측한 항목은 이번
    실행의 검색에서 본 것으로 본다. 트랜잭션을 열어 둔 채 부르지 않는다(§4.1의 4번).

    재개 시각과 갱신 건수는 `source_state`에 직접 적는다. 출처 조회 실패는 예외로 나오지 않고
    `error`로 알린다. DB 오류(`sqlite3.Error`)는 그대로 던지고, 이때는 아무것도 쓰지 않는다.
    """
    if source not in _COLLECTORS:
        return RefreshReport(source)
    now = now_utc()
    hour = now[:13]
    used, blocked_until = _read_state(conn, source, hour)
    budget = REFRESH_PER_HOUR - used
    if budget <= 0:
        return RefreshReport(source)
    targets = _targets(conn, source, started_at, now)
    if not targets:
        return RefreshReport(source)
    if blocked_until is not None and now < blocked_until:
        return RefreshReport(source, resume_at=blocked_until, limited=True)

    asked: list[str] = []
    try:
        result = _fetch(client, source, targets, budget, asked, seed=started_at)
    except BaseException:
        # Ctrl+C로 멈춰도 재개 시각과 시간당 건수는 지킨다. 몇 건까지 보냈는지는 몰라 묶음을 다
        # 보낸 것으로 센다. 적지 못해도 멈추는 것이 먼저다.
        with contextlib.suppress(sqlite3.Error), conn:
            count = used + len(asked)
            _write_state(conn, source, client.next_allowed_at(), hour, count)
        raise
    # 모두 성공했어도 마지막 응답에서 한도를 다 썼으면 클라이언트가 재개 시각을 안다.
    resume_at = max(
        (t for t in (result.resume_at, client.next_allowed_at()) if t), default=None
    )
    tried = len(result.refreshed.keys() | set(result.failed))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        saved, new_versions = _save(conn, source, targets, result.refreshed)
        _write_state(conn, source, resume_at, hour, used + tried)
    return RefreshReport(
        source,
        saved,
        new_versions,
        resume_at,
        limited=result.resume_at is not None,
        error=result.error,
    )


# --- 고르기 --------------------------------------------------------------------


def _targets(
    conn: sqlite3.Connection, source: str, started_at: str, now: str
) -> list[_Target]:
    """갱신할 항목을 마지막 관측이 오래된 순서로 돌려준다.

    `last_seen`은 검색이나 갱신에서 항목을 관측한 마지막 시각이고, GitHub의 `detail_checked_at`은
    릴리스를 확인한 마지막 시각이다. 저장소는 둘 가운데 오래된 쪽으로 줄을 세운다. 지표만 보면
    검색에 늘 나오는 인기 저장소의 새 릴리스를 확인할 차례가 오지 않는다.

    이번 실행의 검색에서 본 항목은 건너뛴다. 저장소는 릴리스를 아직 확인하지 않았을 때만 남기고,
    그때도 지표는 다시 조회하지 않는다.

    지금보다 뒤의 시각은 시계가 바뀌어 남은 것이다. 언제 봤는지 모르므로 맨 앞에 세우고, 이번
    실행에서 본 것으로 치지 않는다(공개 여부를 확인하지 않은 채 릴리스를 읽지 않게 한다).
    """

    def in_this_run(at: str) -> bool:
        return started_at <= at <= now

    rows = conn.execute(
        "SELECT id, tech_id, external_id, last_seen, detail_checked_at, EXISTS("
        "SELECT 1 FROM item_version WHERE item_id = item.id) AS has_version "
        "FROM item WHERE source = ?",
        (source,),
    ).fetchall()
    queue = []
    for row in rows:
        checked_at = row["detail_checked_at"]
        checked_before = checked_at is not None and not in_this_run(checked_at)
        seen_now = in_this_run(row["last_seen"])
        if seen_now and not (source == "github" and checked_before):
            continue
        times = [row["last_seen"]]
        if source == "github" and checked_at is not None:
            times.append(checked_at)
        observed = min("" if at > now else at for at in times)
        target = _Target(
            row["id"],
            row["external_id"],
            seen_now,
            checked_at is not None,
            checked_before,
        )
        # 한 질의에서 찾은 항목은 관측 시각이 같다. 그 가운데서는 릴리스를 낸 적이 있는 저장소를
        # 먼저 본다.
        queue.append((observed, not row["has_version"], row["tech_id"], target))
    relevant = set(
        filter_relevant(conn, sorted({tech_id for _, _, tech_id, _ in queue}))
    )
    queue = [entry for entry in queue if entry[2] in relevant]
    queue.sort(key=lambda entry: (entry[0], entry[1], entry[3].item_id))
    return [target for *_, target in queue]


# --- 조회 ---------------------------------------------------------------------


def _fetch(
    client: SourceClient,
    source: str,
    targets: list[_Target],
    budget: int,
    asked: list[str],
    *,
    seed: str,
) -> RefreshResult:
    """최대 `budget`건을 두 번에 나눠 조회한다. 조회를 맡긴 이름은 `asked`에 남긴다.

    늘 실패하거나, 더는 공개가 아니거나, 새 이름이 따로 저장된 항목은 관측 시각이 그대로라 줄 맨 앞에 쌓인다. 앞 절반에서
    하나도 갱신하지 못했으면, 나머지 절반은 순서를 실행마다 다르게 섞어 뒤의 항목에도 차례가 오게
    한다. 그 밖에는 오래된 순서 그대로다.

    그런 항목은 시간당 건수의 절반까지 계속 쓴다. 조회를 시도한 시각을 적을 열이 없어(§4.2) 줄
    뒤로 보내지 못하기 때문이다.
    """
    refreshed: dict[str, Refresh] = {}
    failed: list[str] = []
    error = None
    waiting = list(targets)
    for total in ((budget + 1) // 2, budget):
        tried = refreshed.keys() | set(failed)
        batch = waiting[: total - len(tried)]
        if not batch:
            break
        asked += [target.external_id for target in batch]
        result = _ask(client, source, batch)
        refreshed |= result.refreshed
        failed += result.failed
        error = result.error or error
        if result.resume_at is not None:
            return RefreshResult(refreshed, result.resume_at, error, failed)
        tried = refreshed.keys() | set(failed)
        waiting = [t for t in waiting if t.external_id not in tried]
        if not any(
            name not in failed and _moves_back(name, got)
            for name, got in refreshed.items()
        ):
            random.Random(seed).shuffle(waiting)
    return RefreshResult(refreshed, None, error, failed)


def _moves_back(name: str, got: Refresh) -> bool:
    """저장하면 관측 시각이 새로워져 줄 뒤로 가는 결과인지 본다.

    이름이 바뀐 항목은 새 이름이 이미 저장돼 있으면 그대로 남으므로(`_follow_rename()`) 아닌
    것으로 본다.
    """
    return not got.gone and (got.item is None or got.item.external_id == name)


def _ask(client: SourceClient, source: str, batch: list[_Target]) -> RefreshResult:
    names = [target.external_id for target in batch]
    try:
        if source == "github":
            release_only = {t.external_id for t in batch if t.release_only}
            return github.refresh(client, names, release_only=release_only)
        return _COLLECTORS[source].refresh(client, names)
    except Exception as exc:
        # 예상하지 못한 오류의 글에는 응답 내용이 있을 수 있어 종류만 적는다(watch.py와 같다).
        error = f"{source}: {type(exc).__name__}"
        log.warning("%s 지표 갱신에 실패했습니다: %s", source, error)
        return RefreshResult({}, None, error, names)


# --- 저장 ---------------------------------------------------------------------


def _save(
    conn: sqlite3.Connection,
    source: str,
    targets: list[_Target],
    refreshed: dict[str, Refresh],
) -> tuple[int, list[tuple[int, str]]]:
    """관측한 것을 저장한다. (저장한 항목 수, 새 버전)

    상세 조회를 한 적이 없거나 이번 실행에서 처음 한 저장소의 릴리스는 적기만 하고 '새 버전'으로
    돌려주지 않는다(§3.1 "미룬 조회"). `save_items()`는 앞의 경우만 알아보므로 나눠서 부른다.
    """
    by_name = {target.external_id: target for target in targets}
    groups: dict[bool, tuple[list[Candidate], dict[str, Detail]]] = {
        False: ([], {}),
        True: ([], {}),
    }
    saved = 0
    for asked, got in refreshed.items():
        target = by_name[asked]
        if got.gone or not _follow_rename(conn, source, target, got.item):
            continue
        saved += 1
        items, details = groups[target.alerts]
        if got.item is not None:
            items.append(got.item)
        if got.detail is not None:
            name = asked if got.item is None else got.item.external_id
            # README를 아직 받지 않은 저장소는 detail_checked_at을 비워 둔다. 채우면 상세 조회를
            # 마친 것이 되어 README를 받을 기회가 없어진다.
            details[name] = (
                got.detail
                if target.detail_checked
                else replace(got.detail, checked_at=None)
            )
    if saved < len(refreshed):
        log.info("%s: %d개는 더 수집할 수 없습니다.", source, len(refreshed) - saved)
    save_items(conn, source, *groups[False])
    return saved, save_items(conn, source, *groups[True]).new_versions


def _follow_rename(
    conn: sqlite3.Connection, source: str, target: _Target, item: Candidate | None
) -> bool:
    """이름이 바뀐 저장소나 모델이면 저장된 항목의 이름을 먼저 고친다. 저장해도 되면 True.

    고치지 않으면 `save_items()`가 새 기술로 저장한다. 새 이름의 항목이 이미 따로 있으면(검색에서
    먼저 찾은 경우) 그 항목이 제 차례에 갱신되므로, 옛 항목에는 아무것도 쓰지 않는다.
    """
    if item is None or item.external_id == target.external_id:
        return True
    taken = conn.execute(
        "SELECT 1 FROM item WHERE source = ? AND lower(external_id) = lower(?) "
        "AND id <> ?",
        (source, item.external_id, target.item_id),
    ).fetchone()
    if taken is not None:
        return False
    conn.execute(
        "UPDATE item SET external_id = ? WHERE id = ?",
        (item.external_id, target.item_id),
    )
    return True


# --- source_state -------------------------------------------------------------


def _read_state(
    conn: sqlite3.Connection, source: str, hour: str
) -> tuple[int, str | None]:
    """(이번 시에 이미 조회한 건수, 한도 재개 시각)"""
    row = conn.execute(
        "SELECT refresh_hour, refresh_count, resume_at FROM source_state "
        "WHERE source = ?",
        (source,),
    ).fetchone()
    if row is None:
        return 0, None
    used = row["refresh_count"] if row["refresh_hour"] == hour else 0
    return used, row["resume_at"]


def _write_state(
    conn: sqlite3.Connection, source: str, resume_at: str | None, hour: str, count: int
) -> None:
    """갱신 건수를 적는다. 재개 시각은 새로 알게 됐을 때만 고친다."""
    conn.execute(
        "INSERT INTO source_state (source, resume_at, refresh_hour, refresh_count) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(source) DO UPDATE SET "
        "resume_at = coalesce(excluded.resume_at, resume_at), "
        "refresh_hour = excluded.refresh_hour, refresh_count = excluded.refresh_count",
        (source, resume_at, hour, count),
    )
