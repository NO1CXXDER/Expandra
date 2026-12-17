"""수집 명령(A): sync, watch. 부트스트랩에는 명령 자리와 옵션 검사만 있다."""

from typing import Annotated

import typer

from expandra.common.timeutil import parse_interval
from expandra.i18n import t


def _check_interval(value: str | None) -> str | None:
    if value is not None and parse_interval(value) is None:
        raise typer.BadParameter(t("collect.watch.bad_interval", value=value))
    return value


def register(app: typer.Typer) -> None:
    @app.command("sync", help=t("collect.sync.help"))
    def sync() -> None:
        typer.echo(t("collect.cli.not_ready", command="sync"))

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
