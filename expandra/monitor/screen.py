"""출처별 결과를 화면에 보일 글로 바꾼다(A). `sync`와 `watch`가 함께 쓴다.

돌려주는 줄은 Rich 마크업이다. 밖에서 온 글은 `for_terminal()`을 거친다.
"""

import sqlite3
from datetime import timedelta

from expandra.common.text import for_terminal
from expandra.common.timeutil import parse_utc
from expandra.i18n import t
from expandra.monitor.watch import SourceReport

NAMES = {
    "github": "GitHub",
    "huggingface": "Hugging Face",
    "arxiv": "arXiv",
    "hackernews": "Hacker News",
}


def local_time(at: str | None, *, round_up: bool = False) -> str:
    """UTC 시각을 현지 시각으로 보인다(협업 문서 §4.1의 5번).

    분까지만 보이므로, 재개 시각처럼 이른 시각을 알리면 안 되는 것은 `round_up`으로 올린다.
    """
    when = parse_utc(at) if at else None
    if when is None:
        return t("collect.sync.never")
    if round_up:
        when += timedelta(seconds=59)
    return f"{when.astimezone():%Y-%m-%d %H:%M}"


def source_lines(conn: sqlite3.Connection, report: SourceReport) -> list[str]:
    """출처 하나의 결과. 실패한 출처는 마지막 성공 시각과 기존 자료도 보인다(§3.1 "출처 장애")."""
    key = f"collect.sync.source_{report.state}"
    if report.state == "partial" and not report.limited:
        key = "collect.sync.source_partial_error"
    lines = [
        t(
            key,
            source=NAMES[report.source],
            count=report.saved,
            resume=local_time(report.resume_at, round_up=True),
            error=for_terminal(report.error or ""),
        )
    ]
    if report.state in ("failed", "waiting"):
        kept = conn.execute(
            "SELECT count(*) FROM item WHERE source = ?", (report.source,)
        ).fetchone()[0]
        key = "collect.sync.kept" if kept else "collect.sync.kept_none"
        lines.append(t(key, last=local_time(report.last_success_at), count=kept))
    if report.refreshed:
        lines.append(t("collect.sync.refreshed", count=report.refreshed))
    if report.refresh_limited:
        resume = local_time(report.resume_at, round_up=True)
        lines.append(t("collect.sync.refresh_limited", resume=resume))
    if report.refresh_error is not None:
        error = for_terminal(report.refresh_error)
        lines.append(t("collect.sync.refresh_error", error=error))
    return lines
