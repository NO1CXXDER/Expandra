"""CLI 진입점(A). 협업 문서 §4.6의 순서로만 일한다. 기능 코드는 넣지 않는다.

1. 언어 결정  2. 앱 생성  3. 표준 출력 · 오류를 UTF-8로  4. 명령 등록 뒤 실행

종료 코드(§4.6): 성공 0, 사용자가 고칠 수 있는 문제 1(각 명령이 typer.Exit(1)로 낸다),
그 밖의 오류 2(아래 run()이 한곳에서 바꾼다).
"""

import logging
import sqlite3
import sys
from typing import Annotated

import typer
from rich.console import Console

from expandra.cli import collect_cmds, user_cmds
from expandra.cli.usage import BadValue, LocalizedGroup
from expandra.common.text import for_terminal
from expandra.i18n import LANGS, set_lang, t
from expandra.store.db import SchemaVersionError, connect, db_path
from expandra.store.lock import ReservedPathError
from expandra.store.settings import get_setting

log = logging.getLogger(__name__)


def _lang_from_argv(argv: list[str]) -> str | None:
    """명령 이름 앞에 준 `--lang` 값을 찾는다. 예: `expandra --lang en trends`."""
    for i, arg in enumerate(argv):
        if arg == "--lang":
            return argv[i + 1] if i + 1 < len(argv) else None
        if arg.startswith("--lang="):
            return arg.split("=", 1)[1]
        if not arg.startswith("-"):
            return None
    return None


def _lang_from_settings() -> str:
    """설정의 lang. DB가 없거나 열다 실패하면 ko다(--help까지 막히지 않게)."""
    try:
        if not db_path().exists():
            return "ko"
        conn = connect()
        try:
            return get_setting(conn, "lang") or "ko"
        finally:
            conn.close()
    except Exception:
        return "ko"


def decide_lang(argv: list[str]) -> str:
    """명령줄의 --lang, 설정의 lang, 기본값 ko 순서로 정한다(협업 문서 §3.2).

    명령줄 값이 ko · en이 아니면 무시한다. 그 값은 Typer가 사용법 오류로 거절한다.
    """
    lang = _lang_from_argv(argv)
    if lang in LANGS:
        return lang
    return _lang_from_settings()


def _check_lang(value: str | None) -> str | None:
    if value is not None and value not in LANGS:
        raise BadValue("collect.cli.bad_lang", value)
    return value


def _interactive() -> bool:
    # 콘솔 없이 시작하면 표준 스트림이 없거나 터미널 여부를 확인할 수 없다.
    if sys.stdin is None or sys.stdout is None:
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (OSError, ValueError):
        return False


def create_app() -> typer.Typer:
    app = typer.Typer(
        cls=LocalizedGroup, add_completion=False, pretty_exceptions_show_locals=False
    )

    @app.callback(invoke_without_command=True, help=t("collect.cli.app_help"))
    def root(
        ctx: typer.Context,
        lang: Annotated[
            str | None,
            typer.Option(
                "--lang",
                metavar="ko|en",
                help=t("collect.cli.lang_help"),
                callback=_check_lang,
            ),
        ] = None,
    ) -> None:
        # --lang 값은 명령을 등록하기 전에 decide_lang()이 이미 읽었다.
        if ctx.invoked_subcommand is None:
            if _interactive():
                from expandra.cli.menu import run_menu

                run_menu(ctx)
            elif sys.stdout is not None and not getattr(sys.stdout, "closed", False):
                typer.echo(ctx.get_help())
            raise typer.Exit(0)

    return app


def _use_utf8_output() -> None:
    """Windows에서 출력을 파일로 보내도 깨지지 않게 한다(협업 문서 §7.3)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


def register_commands(app: typer.Typer) -> None:
    collect_cmds.register(app)
    user_cmds.register(app)


def run(app: typer.Typer) -> None:
    """앱을 실행하고, 처리하지 못한 오류를 한 줄로 알린 뒤 종료 코드 2로 끝낸다."""
    try:
        app()
    except SchemaVersionError as exc:
        _fail(t("collect.cli.schema_error", error=for_terminal(str(exc))))
    except ReservedPathError as exc:
        _fail(t("collect.cli.db_path_error", error=for_terminal(str(exc))))
    except sqlite3.Error as exc:
        _fail(t("collect.cli.db_error", error=for_terminal(str(exc))))
    except Exception as exc:
        log.debug("처리하지 못한 오류", exc_info=True)
        error = for_terminal(f"{type(exc).__name__}: {exc}")
        _fail(t("collect.cli.unexpected_error", error=error))


def _fail(message: str) -> None:
    Console(stderr=True).print(message)
    raise SystemExit(2)


def main() -> None:
    """pyproject의 진입점."""
    set_lang(decide_lang(sys.argv[1:]))
    app = create_app()
    _use_utf8_output()
    register_commands(app)
    run(app)
