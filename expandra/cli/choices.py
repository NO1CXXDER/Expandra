"""대화형 설정에서 쓰는 선택 목록과 메인 메뉴의 공통 키 입력."""

from collections.abc import Iterator

import typer
from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from expandra.i18n import t


def read_keys() -> Iterator[str]:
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
            if char == " ":
                yield "space"
            elif char in ("\r", "\n"):
                yield "enter"
            elif prefix in ("\x1b[", "\x1bO") and char in ("A", "B"):
                yield "up" if char == "A" else "down"
            elif prefix in ("\xe0", "\x00") and char in ("H", "P"):
                yield "up" if char == "H" else "down"
            prefix = ""


def _line(value, style=""):
    return Text(value, style=style, no_wrap=True, overflow="ellipsis")


def _panel(title, options, index, selected, note, width, height):
    multi = selected is not None
    compact = width < 48 or height < 12
    controls = t("ui.pick.multi" if multi else "ui.pick.single")
    if multi:
        title = (
            f"[{len(selected)}] " + title
            if compact
            else title + "  ·  " + t("ui.pick.count", count=len(selected))
        )
    rows = [_line(title, "bold cyan")]
    if note and height >= 7:
        rows.append(_line(note, "dim"))
    if not compact:
        rows.append(Text())
    # 틀이 두 줄, 안내가 한 줄을 차지한다. 긴 목록은 선택한 행을 따라 스크롤한다.
    room = max(1, height - len(rows) - (2 if compact else 5))
    start = max(0, min(index - room // 2, len(options) - room))
    for i, (key, label) in enumerate(options.items()):
        if not start <= i < start + room:
            continue
        active = i == index
        mark = ""
        if multi:
            mark = "◉ " if key in selected else "○ "
            if key == "+":
                mark = "+ "
        rows.append(
            _line(
                ("❯ " if active else "  ") + mark + label,
                "bold cyan"
                if active
                else ("green" if multi and key in selected else ""),
            )
        )
    if not compact:
        rows.append(Text())
    if width < 52:
        controls = t("ui.pick.compact" if multi else "ui.pick.short")
    rows.append(_line(controls, "dim"))
    if compact:
        return Group(*rows)
    return Panel(
        Group(*rows),
        title="Expandra",
        title_align="left",
        width=min(width, 78),
        border_style="cyan",
        box=box.ROUNDED,
    )


class Picker:
    def __init__(self):
        self.console = Console()
        self.keys = read_keys()

    def pick(
        self,
        title: str,
        options: dict[str, str],
        current: str = "",
        *,
        selected: list[str] | None = None,
        note: str = "",
    ) -> str:
        """다중 선택에서는 체크 순서를 유지한다. 수집기가 관심 분야 순서를 사용한다."""
        keys = list(options)
        index = keys.index(current) if current in keys else 0
        with Live(
            console=self.console,
            auto_refresh=False,
            transient=True,
            redirect_stdout=False,
            redirect_stderr=False,
        ) as live:
            while True:
                panel = _panel(
                    title, options, index, selected, note, *self.console.size
                )
                if self.console.is_interactive:
                    live.update(panel, refresh=True)
                else:
                    self.console.print(panel)
                key = next(self.keys, None)
                if key is None:
                    raise typer.Exit(1)
                if key == "enter":
                    return keys[index]
                if key == "space" and selected is not None:
                    value = keys[index]
                    if value == "+":
                        return value
                    if value in selected:
                        selected.remove(value)
                    else:
                        selected.append(value)
                elif key in ("up", "down"):
                    index = (index + (1 if key == "down" else -1)) % len(keys)
