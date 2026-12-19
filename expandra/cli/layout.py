"""사용자 명령의 한영 도움말과 터미널 너비에 맞춘 일반 텍스트 출력."""

import shutil
import sys
from collections.abc import Iterable

import typer
from rich.cells import cell_len
from typer.core import TyperArgument, TyperCommand

from expandra.i18n import t


def output_width() -> int | None:
    """터미널에서만 추천 목록에 줄바꿈을 추가한다."""
    return shutil.get_terminal_size().columns if sys.stdout.isatty() else None


def grouped(
    parts: Iterable[str], separator: str, width: int | None, indent="   "
) -> str:
    """항목 경계에서 먼저 줄을 나눈다. 한 항목도 길면 단어 단위로 나눈다."""
    lines = []
    current = ""
    for part in parts:
        candidate = current + separator + part if current else indent + part
        if width is None or cell_len(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = ""
        for word in part.split():
            candidate = current + " " + word if current else indent + word
            if current and cell_len(candidate) > width:
                lines.append(current)
                current = indent + word
            else:
                current = candidate
    return "\n".join([*lines, current])


class UserCommand(TyperCommand):
    """init, trends, show의 옵션 이름과 설명을 표에서 생략하지 않는다."""

    def get_help(self, ctx: typer.Context) -> str:
        width = ctx.terminal_width or shutil.get_terminal_size().columns
        usage = t("ui.help.usage", command=ctx.command_path)
        entries = []
        for param in self.params:
            if param.hidden:
                continue
            if isinstance(param, TyperArgument):
                name = param.metavar or param.name
                usage += " " + name
            else:
                name = " / ".join([*param.opts, *param.secondary_opts])
                if not param.is_flag:
                    name += " " + t("ui.help.value")
            entries.append((name, param.help))
        entries.append(("--help", t("ui.help.help")))
        lines = [usage, grouped([self.help], " ", width, ""), ""]
        # 긴 양방향 스위치는 별도 줄로 내려 다른 옵션의 설명 공간을 확보한다.
        column = max(cell_len(name) for name, _ in entries if " / " not in name)
        for name, description in entries:
            gap = column - cell_len(name)
            if gap >= 0 and column + 4 + cell_len(description) <= width:
                lines.append("  " + name + " " * (gap + 2) + description)
            else:
                lines.append(grouped([name], " ", width, "  "))
                lines.append(grouped([description], " ", width, "    "))
        return "\n".join(lines)

    def parse_args(self, ctx: typer.Context, args: list[str]) -> list[str]:
        try:
            return super().parse_args(ctx, args)
        except typer.BadParameter as exc:
            key = {
                "limit": "ui.trends.invalid_limit",
                "tech_id": "ui.show.invalid_id",
            }.get(getattr(exc.param, "name", None))
            if key is None:
                raise
            typer.echo(t(key), err=True)
            raise typer.Exit(2) from None
