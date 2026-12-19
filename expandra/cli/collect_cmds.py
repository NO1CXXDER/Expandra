"""수집 명령(A): sync, watch."""

import sqlite3
from typing import Annotated

import typer
from rich.console import Console

from expandra.cli.layout import UserCommand
from expandra.cli.usage import BadValue
from expandra.common.timeutil import parse_interval
from expandra.i18n import t
from expandra.monitor.alerts import alert_lines, load_alerts
from expandra.monitor.loop import interrupted_lines, watch_loop
from expandra.monitor.screen import NAMES, source_lines
from expandra.monitor.watch import (
    RunReport,
    SourceReport,
    last_run_id,
    run_sync,
    saved_interval,
)
from expandra.store.db import connect

# Ctrl+C로 `sync`가 멈췄을 때의 종료 코드(128 + SIGINT)
_INTERRUPTED = 130


def _echo(line: str) -> None:
    """Rich 마크업인 줄을 출력한다. 줄을 접거나 글 속의 `:smile:` 등을 바꾸지 않는다."""
    Console().print(line, highlight=False, emoji=False, soft_wrap=True)


def _check_interval(value: str | None) -> str | None:
    if value is not None and parse_interval(value) is None:
        raise BadValue("collect.watch.bad_interval", value)
    return value


def _show_progress(
    conn: sqlite3.Connection, source: str, report: SourceReport | None
) -> None:
    """출처 하나를 시작할 때와 끝낼 때 보인다."""
    if report is None:
        key = "start_slow" if source == "hackernews" else "start"
        _echo(t(f"collect.sync.{key}", source=NAMES[source]))
        return
    for line in source_lines(conn, report):
        _echo(line)


def _show_summary(report: RunReport) -> None:
    _echo(
        t(
            f"collect.sync.done_{report.status}",
            count=sum(source.saved for source in report.sources),
            new=len(report.new_tech_ids),
        )
    )


def register(app: typer.Typer) -> None:
    @app.command("sync", cls=UserCommand, help=t("collect.sync.help"))
    def sync() -> None:
        conn = connect()
        try:
            before = last_run_id(conn)
            try:
                report = run_sync(conn, lambda *step: _show_progress(conn, *step))
            except KeyboardInterrupt:
                for line in interrupted_lines(conn, before):
                    _echo(line)
                typer.echo(t("collect.sync.stopped"), err=True)
                raise typer.Exit(_INTERRUPTED) from None
            if report is None:
                typer.echo(t("collect.sync.locked"), err=True)
                raise typer.Exit(1)
            _show_summary(report)
            for line in alert_lines(load_alerts(conn, report.run_id)):
                _echo(line)
        finally:
            conn.close()
        if report.status == "failed":
            raise typer.Exit(2)

    @app.command("watch", cls=UserCommand, help=t("collect.watch.help"))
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
        conn = connect()
        try:
            # --interval은 이번 실행에만 쓴다. 저장한 값은 바꾸지 않는다(§3.1).
            minutes = parse_interval(interval) if interval else saved_interval(conn)
            if minutes is None:
                typer.echo(t("collect.watch.no_interval"), err=True)
                raise typer.Exit(1)
            watch_loop(conn, minutes, _echo)
        finally:
            conn.close()
