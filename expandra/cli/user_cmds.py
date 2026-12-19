"""사용자 명령(B): init, trends, show."""

from typing import Annotated

import typer

from expandra.i18n import t


def register(app: typer.Typer) -> None:
    from expandra.cli.setup import register_init

    register_init(app)

    @app.command("trends", help=t("ui.trends.help"))
    def trends(
        limit: Annotated[
            int, typer.Option("--limit", min=1, help=t("ui.trends.limit_help"))
        ] = 5,
    ) -> None:
        typer.echo(t("ui.cli.not_ready", command="trends"))

    @app.command("show", help=t("ui.show.help"))
    def show(
        tech_id: Annotated[
            int, typer.Argument(metavar="ID", help=t("ui.show.id_help"))
        ],
    ) -> None:
        typer.echo(t("ui.cli.not_ready", command="show"))
