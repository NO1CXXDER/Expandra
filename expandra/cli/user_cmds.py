"""사용자 명령(B): init, trends, show. init은 별도 단계에서 구현한다."""

from contextlib import closing
from typing import Annotated

import typer

from expandra.cli import results
from expandra.i18n import t
from expandra.store.db import connect


def _display(command, argument):
    try:
        with closing(connect()) as conn:
            command(conn, argument)
    except ModuleNotFoundError as exc:
        if exc.name not in {
            "expandra.recommend.rank",
            "expandra.recommend.requirements",
        }:
            raise
        typer.echo(t("ui.result.unavailable"), err=True)
        raise typer.Exit(2) from None


def register(app: typer.Typer) -> None:
    @app.command("init", help=t("ui.init.help"))
    def init() -> None:
        typer.echo(t("ui.cli.not_ready", command="init"))

    @app.command("trends", help=t("ui.trends.help"))
    def trends(
        limit: Annotated[
            int, typer.Option("--limit", min=1, help=t("ui.trends.limit_help"))
        ] = 5,
    ) -> None:
        _display(results.trends, limit)

    @app.command("show", help=t("ui.show.help"))
    def show(
        tech_id: Annotated[
            int, typer.Argument(metavar="ID", help=t("ui.show.id_help"))
        ],
    ) -> None:
        _display(results.show, tech_id)
