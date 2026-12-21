"""init의 대화형 입력과 옵션 입력에 같은 검사 규칙을 적용한다(§3.2)."""

import platform
import sqlite3
from contextlib import closing
from typing import Annotated

import psutil
import typer

from expandra.cli import _interactive
from expandra.cli.init_input import (
    ask,
    choice,
    interests,
    language_code,
    memory_gb,
    path_input,
)
from expandra.cli.layout import UserCommand
from expandra.collect.http import safe_query
from expandra.common.timeutil import parse_interval
from expandra.data.fields import load_fields
from expandra.i18n import LANGS, get_lang, set_lang, t
from expandra.llm.registration import model_settings, server_setting
from expandra.recommend.profile import Profile, save_profile
from expandra.store.db import connect
from expandra.store.settings import get_setting


def _detected_memory() -> str:
    try:
        return str(max(1, round(psutil.virtual_memory().total / 2**30)))
    except (OSError, NotImplementedError, psutil.Error):
        return ""


def _save(conn, profile, settings):
    try:
        save_profile(conn, profile, settings)
    except sqlite3.Error:
        typer.echo(t("ui.init.failed"), err=True)
        raise typer.Exit(2) from None
    typer.echo(t("ui.init.saved", minutes=settings["interval.default"]))
    if not profile.fields and not profile.keywords:
        typer.echo(t("ui.init.empty"))


def register_init(app: typer.Typer) -> None:
    @app.command("init", cls=UserCommand, help=t("ui.init.help"))
    def init(
        ctx: typer.Context,
        field: Annotated[
            list[str] | None, typer.Option("--field", help=t("ui.init.field"))
        ] = None,
        keyword: Annotated[
            list[str] | None, typer.Option("--keyword", help=t("ui.init.keyword"))
        ] = None,
        language: Annotated[
            list[str] | None, typer.Option("--language", help=t("ui.init.language"))
        ] = None,
        os_name: Annotated[
            str | None, typer.Option("--os", help=t("ui.init.os"))
        ] = None,
        memory: Annotated[
            str | None, typer.Option("--memory", help=t("ui.init.memory"))
        ] = None,
        accelerator: Annotated[
            str | None, typer.Option("--accelerator", help=t("ui.init.accelerator"))
        ] = None,
        allow_remote_api: Annotated[
            bool | None,
            typer.Option(
                "--allow-remote-api/--no-allow-remote-api", help=t("ui.init.remote")
            ),
        ] = None,
        ui_lang: Annotated[
            str | None, typer.Option("--ui-lang", help=t("ui.init.ui"))
        ] = None,
        interval: Annotated[
            str | None, typer.Option("--interval", help=t("ui.init.interval"))
        ] = None,
        server_path: Annotated[
            str | None, typer.Option("--server-path", help=t("ui.init.server"))
        ] = None,
        model_path: Annotated[
            str | None, typer.Option("--model-path", help=t("ui.init.model"))
        ] = None,
        yes: Annotated[bool, typer.Option("--yes", help=t("ui.init.yes"))] = False,
    ) -> None:
        with closing(connect()) as conn:
            previous = conn.execute("SELECT * FROM profile WHERE id=1").fetchone()
            old = dict(previous) if previous else {}
            # 옵션, 스크립트와 리디렉션에서는 기존 질문과 종료 코드를 유지한다.
            if (
                all(
                    ctx.get_parameter_source(key).name == "DEFAULT"
                    for key in ctx.params
                )
                and _interactive()
            ):
                from expandra.cli.wizard import Setup

                original = get_lang()
                try:
                    profile, settings = Setup(
                        conn,
                        old,
                        _detected_memory(),
                        bool(ctx.parent and ctx.parent.params.get("lang")),
                    ).run()
                    _save(conn, profile, settings)
                except (typer.Exit, typer.Abort, KeyboardInterrupt, EOFError):
                    set_lang(original)
                    raise
                return

            lang = ask("ui", ui_lang, yes, choice(LANGS), get_setting(conn, "lang"))
            if ctx.parent is None or not ctx.parent.params.get("lang"):
                set_lang(lang)
            catalog = load_fields()["fields"]
            if not yes:
                typer.echo(t("ui.init.hint"))
                if not field:
                    for key, info in catalog.items():
                        typer.echo(f"  {key} · {info['name'][get_lang()]}")
            fields = interests(
                "field", field, yes, old.get("fields", "[]"), choice(catalog)
            )
            keywords = interests(
                "keyword", keyword, yes, old.get("keywords", "[]"), safe_query
            )
            languages = interests(
                "language",
                language,
                yes,
                old.get("languages", "[]"),
                language_code,
            )

            detected = platform.system().lower()
            system = ask(
                "os",
                os_name,
                yes,
                choice(("macos", "windows", "linux")),
                old.get("os", "macos" if detected == "darwin" else detected),
            )
            ram = ask(
                "memory",
                memory,
                yes,
                memory_gb,
                str(old.get("memory_gb") or ("" if memory else _detected_memory())),
            )
            device = ask(
                "accelerator",
                accelerator,
                yes,
                choice(("none", "apple", "nvidia")),
                old.get("accelerator", "none"),
            )
            remote = allow_remote_api
            if remote is None:
                remote = bool(old.get("allow_remote_api", False))
                if not yes:
                    remote = typer.confirm(t("ui.init.remote"), default=remote)

            minutes = ask("interval", interval, yes, parse_interval)
            settings = {"lang": lang, "interval.default": str(minutes)}
            server = path_input(server_setting, {"llama.server_path": ""})
            model = path_input(model_settings, {"model.path": "", "model.checked": ""})
            settings.update(ask("server", server_path, yes, server))
            settings.update(ask("model", model_path, yes, model))
            profile = Profile(fields, keywords, languages, system, ram, device, remote)
            _save(conn, profile, settings)
