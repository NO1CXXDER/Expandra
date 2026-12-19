"""init의 대화형 입력과 옵션 입력에 같은 검사 규칙을 적용한다(§3.2)."""

import json
import platform
import re
import sqlite3
from contextlib import closing
from typing import Annotated

import psutil
import typer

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


def _memory(value: str) -> int | None:
    if re.fullmatch(r"[0-9]{1,18}", value):
        return int(value) or None
    return None


def _choice(options):
    def parse(value):
        return value.lower() if value.lower() in options else None

    return parse


def _list(values, parse):
    result = {}
    for value in values:
        item = parse(value.strip())
        if not item:
            return None
        result[item.lower()] = None
    return list(result)


def _ask(name, supplied, yes, parse, default=""):
    """사용자가 직접 입력한 값만 다시 묻는다. 옵션 오류에는 원문을 노출하지 않는다."""
    interactive = not yes and supplied is None
    while True:
        if interactive:
            raw = typer.prompt(
                t("ui.init." + name), default=default, show_default=bool(default)
            )
        else:
            raw = default if supplied is None else supplied
        result = parse(raw.strip() if isinstance(raw, str) else raw)
        if result is not None:
            return result
        typer.echo(t("ui.init.invalid_" + name), err=True)
        if not interactive:
            raise typer.Exit(1 if supplied is None else 2)


def _interests(name, supplied, yes, old, parse):
    def read(raw):
        if isinstance(raw, str):
            if raw == "-":
                return []
            try:
                raw = raw.split(",") if raw else json.loads(old)
            except (TypeError, ValueError):
                return None
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            return None
        return _list(raw, parse)

    return _ask(name, supplied or None, yes, read)


def _path(verify, clear):
    def register(raw):
        if not raw:
            return {}
        if raw == "-":
            return clear
        try:
            return verify(raw)
        except (OSError, ValueError, RuntimeError):
            # 경로 오류에 홈 디렉터리 등 개인 정보가 들어 있을 수 있다.
            return None

    return register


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
            lang = _ask("ui", ui_lang, yes, _choice(LANGS), get_setting(conn, "lang"))
            if ctx.parent is None or not ctx.parent.params.get("lang"):
                set_lang(lang)
            catalog = load_fields()["fields"]
            if not yes:
                typer.echo(t("ui.init.hint"))
                if not field:
                    for key, info in catalog.items():
                        typer.echo(f"  {key} · {info['name'][get_lang()]}")
            fields = _interests(
                "field", field, yes, old.get("fields", "[]"), _choice(catalog)
            )
            keywords = _interests(
                "keyword", keyword, yes, old.get("keywords", "[]"), safe_query
            )
            languages = _interests(
                "language",
                language,
                yes,
                old.get("languages", "[]"),
                lambda s: s if re.fullmatch("[a-zA-Z]{2,3}", s) else None,
            )

            detected = platform.system().lower()
            system = _ask(
                "os",
                os_name,
                yes,
                _choice(("macos", "windows", "linux")),
                old.get("os", "macos" if detected == "darwin" else detected),
            )
            ram = _ask(
                "memory",
                memory,
                yes,
                _memory,
                str(old.get("memory_gb") or ("" if memory else _detected_memory())),
            )
            device = _ask(
                "accelerator",
                accelerator,
                yes,
                _choice(("none", "apple", "nvidia")),
                old.get("accelerator", "none"),
            )
            remote = allow_remote_api
            if remote is None:
                remote = bool(old.get("allow_remote_api", False))
                if not yes:
                    remote = typer.confirm(t("ui.init.remote"), default=remote)

            minutes = _ask("interval", interval, yes, parse_interval)
            settings = {"lang": lang, "interval.default": str(minutes)}
            server = _path(server_setting, {"llama.server_path": ""})
            model = _path(model_settings, {"model.path": "", "model.checked": ""})
            settings.update(_ask("server", server_path, yes, server))
            settings.update(_ask("model", model_path, yes, model))
            profile = Profile(fields, keywords, languages, system, ram, device, remote)
            try:
                save_profile(conn, profile, settings)
            except sqlite3.Error:
                typer.echo(t("ui.init.failed"), err=True)
                raise typer.Exit(2) from None
            typer.echo(t("ui.init.saved", minutes=minutes))
            if not fields and not keywords:
                typer.echo(t("ui.init.empty"))
