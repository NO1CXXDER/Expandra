"""터미널용 기능 선택기. 기존 Typer 명령을 같은 프로세스에서 실행한다."""

import re
from collections.abc import Iterator
from contextlib import closing

import typer
from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from expandra.i18n import get_lang, set_lang, t
from expandra.store.db import connect, db_path

_ACTIONS = ("trends", "show", "sync", "watch", "init", "quit")


def _status() -> tuple[bool, int]:
    # 메뉴만 열었다 닫을 때 새 DB를 만들지 않는다.
    if not db_path().exists():
        return False, 0
    with closing(connect()) as conn:
        profile, count = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM profile WHERE id=1), (SELECT count(*) FROM tech)"
        ).fetchone()
    return bool(profile), count


def _panel(
    action: str, configured: bool, count: int, width: int, height: int
) -> Panel | Group:
    status = t("ui.menu.count", count=count) if configured else t("ui.menu.first")
    hint = Text(t("ui.menu.hint_" + action))
    keys = Text(t("ui.menu.keys"), style="dim")
    rows = Table.grid(expand=True, padding=(0, 1))
    rows.add_column(width=1)
    rows.add_column(ratio=1, no_wrap=True)
    if width >= 36:
        rows.add_column(justify="right", style="dim")
    # 낮은 터미널에서는 현재 항목을 따라 목록을 스크롤하고 키 안내를 남긴다.
    visible = max(1, height - 4)
    start = max(0, min(_ACTIONS.index(action) - visible // 2, len(_ACTIONS) - visible))
    for name in _ACTIONS[start : start + visible]:
        active = action == name
        cells = ["❯" if active else "", t("ui.menu." + name)]
        if width >= 36:
            cells.append("Q" if name == "quit" else name)
        rows.add_row(*cells, style="bold cyan" if active else "")
    if height < 15 or width < 30:
        return Group(rows, keys, hint)
    panel = Panel(
        Group(Text(status, style="dim"), Text(), rows, Text(), hint, keys),
        title="Expandra",
        title_align="left",
        border_style="cyan",
        width=min(64, width),
        box=box.ROUNDED,
    )
    # 로고는 메뉴 전체가 들어가고도 남는 화면에서만 얹는다. 좁거나 낮으면 메뉴가 먼저다.
    if height >= 22 and width >= 36:
        from expandra.cli.logo import header

        return Group(header(), panel)
    return panel


def _keys() -> Iterator[str]:
    # 터미널은 방향키 한 번을 여러 번에 나누거나 여러 키를 한 번에 읽을 수 있다.
    prefix = ""
    while chunk := typer.getchar():
        for char in chunk:
            if char in ("q", "Q", "ㅂ", "\x03", "\x04"):
                return
            if char in ("\x1b", "\xe0", "\x00"):
                prefix = char
                continue
            if prefix == "\x1b" and char in ("[", "O"):
                prefix += char
                continue
            if char in ("\r", "\n"):
                yield "enter"
            elif prefix in ("\x1b[", "\x1bO") and char in ("A", "B"):
                yield "up" if char == "A" else "down"
            elif prefix in ("\xe0", "\x00") and char in ("H", "P"):
                yield "up" if char == "H" else "down"
            prefix = ""


def _choose(action: str, configured: bool, count: int) -> str:
    console = Console()
    index = _ACTIONS.index(action)
    keys = _keys()
    with Live(
        console=console,
        auto_refresh=False,
        transient=True,
        redirect_stdout=False,
        redirect_stderr=False,
    ) as live:
        while True:
            action = _ACTIONS[index]
            panel = _panel(action, configured, count, *console.size)
            if console.is_interactive:
                live.update(panel, refresh=True)
            else:
                console.print(panel)
            key = next(keys, None)
            if key is None:
                return "quit"
            if key == "enter":
                return action
            delta = -1 if key == "up" else 1
            index = (index + delta) % len(_ACTIONS)


def _invoke(ctx: typer.Context, name: str, *args: str) -> None:
    # 등록한 명령의 옵션 기본값과 변환을 유지하고, 전체 CLI를 재시작하지 않는다.
    command = ctx.command.get_command(ctx, name)
    previous = get_lang()
    try:
        with command.make_context(name, list(args), parent=ctx) as child:
            command.invoke(child)
    except (typer.Exit, typer.Abort, KeyboardInterrupt, EOFError):
        # 초기 설정은 저장 전에 화면 언어를 바꾼다. 취소하면 원래 언어로 복귀한다.
        set_lang(previous)
        raise


def _detail(ctx: typer.Context) -> bool:
    while True:
        value = input(t("ui.menu.id") + " ").strip()
        if not value:
            return False
        if re.fullmatch(r"[0-9]{1,19}", value) and 0 < int(value) < 2**63:
            _invoke(ctx, "show", value)
            return True
        typer.echo(t("ui.show.invalid_id"), err=True)


def _execute(ctx: typer.Context, action: str, count: int) -> None:
    if action != "show":
        _invoke(ctx, action)
    if (action == "show" or (action == "trends" and count)) and not _detail(ctx):
        return
    input(t("ui.menu.back") + " ")


def run_menu(ctx: typer.Context) -> None:
    selected = None
    while True:
        configured, count = _status()
        if selected is None:
            selected = "init" if not configured else ("trends" if count else "sync")
        try:
            selected = _choose(selected, configured, count)
        except (KeyboardInterrupt, EOFError):
            return
        if selected == "quit":
            return

        try:
            _execute(ctx, selected, count)
        except typer.Exit as exc:
            if exc.exit_code not in (0, 1, 2, 130):
                raise
        except (KeyboardInterrupt, typer.Abort):
            typer.echo()
        except EOFError:
            return
        else:
            if selected in ("init", "sync"):
                selected = None
