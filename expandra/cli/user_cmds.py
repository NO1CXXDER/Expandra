"""사용자 명령(B): init, trends, show."""

from contextlib import closing
from typing import Annotated

import typer

from expandra.cli import results
from expandra.cli.layout import UserCommand
from expandra.i18n import t
from expandra.store.db import connect


def _display(command, argument, **options):
    try:
        with closing(connect()) as conn:
            command(conn, argument, **options)
    except ModuleNotFoundError as exc:
        if exc.name not in {
            "expandra.recommend.rank",
            "expandra.recommend.requirements",
        }:
            raise
        typer.echo(t("ui.result.unavailable"), err=True)
        raise typer.Exit(2) from None


def register(app: typer.Typer) -> None:
    from expandra.cli.setup import register_init

    register_init(app)

    @app.command("trends", cls=UserCommand, help=t("ui.trends.help"))
    def trends(
        limit: Annotated[
            int, typer.Option("--limit", min=1, help=t("ui.trends.limit_help"))
        ] = 5,
    ) -> None:
        _display(results.trends, limit)

    @app.command("show", cls=UserCommand, help=t("ui.show.help"))
    def show(
        tech_id: Annotated[
            int, typer.Argument(metavar="ID", help=t("ui.show.id_help"))
        ],
        retry_summary: Annotated[
            bool, typer.Option("--retry-summary", help=t("ui.show.retry_help"))
        ] = False,
    ) -> None:
        _display(results.show, tech_id, retry_summary=retry_summary)
