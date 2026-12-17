"""수집 명령(A): sync, watch. `watch`는 아직 명령 자리와 옵션 검사만 있다."""

import sqlite3
from datetime import timedelta
from typing import Annotated

import typer

from expandra.common.timeutil import parse_interval, parse_utc
from expandra.i18n import t
from expandra.monitor.watch import RunReport, SourceReport, run_sync
from expandra.store.db import connect

_NAMES = {
    "github": "GitHub",
    "huggingface": "Hugging Face",
    "arxiv": "arXiv",
    "hackernews": "Hacker News",
}


def _check_interval(value: str | None) -> str | None:
    if value is not None and parse_interval(value) is None:
        raise typer.BadParameter(t("collect.watch.bad_interval", value=value))
    return value


def _local(at: str | None) -> str:
    """UTC 시각을 현지 시각으로 보인다(협업 문서 §4.1의 5번)."""
    when = parse_utc(at) if at else None
    if when is None:
        return t("collect.sync.never")
    return f"{when.astimezone():%Y-%m-%d %H:%M}"


def _local_resume(at: str | None) -> str:
    """재개 시각. 분까지만 보이므로, 이른 시각을 알리지 않게 올린다."""
    when = parse_utc(at) if at else None
    if when is None:
        return t("collect.sync.never")
    return f"{(when + timedelta(seconds=59)).astimezone():%Y-%m-%d %H:%M}"


def _show_progress(
    conn: sqlite3.Connection, source: str, report: SourceReport | None
) -> None:
    """출처 하나를 시작할 때와 끝낼 때 한 줄씩 보인다."""
    name = _NAMES[source]
    if report is None:
        key = "start_slow" if source == "hackernews" else "start"
        typer.echo(t(f"collect.sync.{key}", source=name))
        return
    key = f"collect.sync.source_{report.state}"
    if report.state == "partial" and not report.limited:
        key = "collect.sync.source_partial_error"
    typer.echo(
        t(
            key,
            source=name,
            count=report.saved,
            resume=_local_resume(report.resume_at),
            error=report.error,
        )
    )
    if report.state in ("failed", "waiting"):
        # 실패한 출처는 마지막 성공 시각과 기존 자료를 보인다(§3.1 "출처 장애").
        kept = conn.execute(
            "SELECT count(*) FROM item WHERE source = ?", (source,)
        ).fetchone()[0]
        key = "collect.sync.kept" if kept else "collect.sync.kept_none"
        typer.echo(t(key, last=_local(report.last_success_at), count=kept))


def _show_summary(report: RunReport) -> None:
    typer.echo(
        t(
            f"collect.sync.done_{report.status}",
            count=sum(source.saved for source in report.sources),
            new=len(report.new_tech_ids),
        )
    )


def register(app: typer.Typer) -> None:
    @app.command("sync", help=t("collect.sync.help"))
    def sync() -> None:
        conn = connect()
        try:
            report = run_sync(conn, lambda *step: _show_progress(conn, *step))
        finally:
            conn.close()
        if report is None:
            typer.echo(t("collect.sync.locked"), err=True)
            raise typer.Exit(1)
        _show_summary(report)
        if report.status == "failed":
            raise typer.Exit(2)

    @app.command("watch", help=t("collect.watch.help"))
    def watch(
        interval: Annotated[
            str | None,
            typer.Option(
                "--interval",
                metavar="15m|2h",
                help=t("collect.watch.interval_help"),
                callback=_check_interval,
            ),
        ] = None,
    ) -> None:
        typer.echo(t("collect.cli.not_ready", command="watch"))
