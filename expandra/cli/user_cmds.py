"""사용자 명령(B): init, trends, show. 부트스트랩에는 명령 자리만 있다."""

from typing import Annotated

import typer

from expandra.i18n import t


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
        typer.echo(t("ui.cli.not_ready", command="trends"))

    @app.command("show", help=t("ui.show.help"))
    def show(
        tech_id: Annotated[
            int, typer.Argument(metavar="ID", help=t("ui.show.id_help"))
        ],
    ) -> None:
        typer.echo(t("ui.cli.not_ready", command="show"))
