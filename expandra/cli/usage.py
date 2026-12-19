"""맨 위 도움말과 사용법 오류를 고른 언어로 낸다(A). 협업 문서 §3.2, §4.6.

Typer가 영어로만 내는 말(Usage, Options, Commands, Try ..., Error, Aborted)을 대신한다.
종료 코드는 그대로다. 사용법 오류는 2, 입력을 중간에 그만두면 1이다.
"""

import re
import shutil
from difflib import get_close_matches

import typer
from rich.cells import cell_len
from typer.core import TyperGroup

from expandra.cli.layout import grouped
from expandra.common.text import strip_control
from expandra.i18n import t

try:  # Click을 안에 넣어 둔 Typer
    from typer._click import exceptions as click_errors
except ImportError:  # Click을 따로 쓰는 예전 Typer
    from click import exceptions as click_errors

# 오류에 되비춰 보일 입력의 최대 길이
_TYPED_MAX = 80
# Click이 옵션 종류와 관계없이 문장으로만 알리는 오류
_EXTRA_ARGS = re.compile(
    r"Got unexpected extra argument(?:s|\(s\))? \((.*)\)\Z", re.DOTALL
)


class NoSuchCommand(click_errors.UsageError):
    """없는 명령. 비슷한 이름이 있으면 함께 알린다."""

    def __init__(self, name: str, ctx: typer.Context, similar: list[str]) -> None:
        super().__init__(f"No such command {name!r}.", ctx)
        self.name = name
        self.similar = similar


def _typed(value: object) -> str:
    """사용자가 친 값을 한 줄로 보인다. ANSI와 제어 문자는 지우고, 길면 줄인다(§5.1)."""
    text = " ".join(strip_control(str(value)).split())
    return text if len(text) <= _TYPED_MAX else text[:_TYPED_MAX] + "…"


def _param_name(param: object) -> str:
    if getattr(param, "param_type_name", "") == "argument":
        # 명령 도움말의 사용법 줄(cli/layout.py)과 같은 이름으로 부른다.
        return str(getattr(param, "metavar", None) or getattr(param, "name", ""))
    return " / ".join(getattr(param, "opts", None) or [])


def usage_message(exc: click_errors.UsageError) -> str:
    """사용법 오류 하나를 고른 언어의 한 줄로 바꾼다."""
    if isinstance(exc, NoSuchCommand):
        name = _typed(exc.name)
        if exc.similar:
            similar = ", ".join(exc.similar)
            return t("collect.cli.no_command_similar", name=name, similar=similar)
        return t("collect.cli.no_command", name=name)
    if isinstance(exc, click_errors.NoSuchOption):
        return t("collect.cli.no_option", name=_typed(exc.option_name))
    if isinstance(exc, click_errors.BadOptionUsage):
        takes_none = "does not take a value" in exc.message
        key = "option_takes_no_value" if takes_none else "option_needs_value"
        return t(f"collect.cli.{key}", name=_typed(exc.option_name))
    if isinstance(exc, click_errors.MissingParameter):
        kind = exc.param_type or getattr(exc.param, "param_type_name", "")
        key = "missing_argument" if kind == "argument" else "missing_option"
        return t(f"collect.cli.{key}", name=_param_name(exc.param))
    if isinstance(exc, click_errors.BadParameter):
        # 우리 검사(callback)가 낸 문장은 이미 고른 언어다.
        name = _param_name(exc.param) if exc.param is not None else ""
        error = _typed(exc.message)
        return t("collect.cli.bad_value", name=name, error=error) if name else error
    extra = _EXTRA_ARGS.match(exc.message)
    if extra:
        return t("collect.cli.extra_args", args=_typed(extra.group(1)))
    return t("collect.cli.usage_error", error=_typed(exc.format_message()))


def _fail(exc: click_errors.UsageError, path: str) -> None:
    """오류와 도움말 보는 법을 알리고 종료 코드 2로 끝낸다.

    `path`는 오류가 어느 명령에서 났는지 스스로 알리지 않을 때 쓸 명령 이름이다.
    """
    if isinstance(exc, getattr(click_errors, "NoArgsIsHelpError", ())):
        raise exc
    if exc.ctx is not None:
        path = exc.ctx.command_path
    typer.echo(usage_message(exc), err=True)
    typer.echo(t("collect.cli.help_hint", command=f"{path} --help"), err=True)
    raise typer.Exit(2) from None


def _table(entries: list[tuple[str, str]], width: int) -> list[str]:
    """이름과 설명을 두 열로 놓는다. 설명이 길면 설명 열 안에서 줄을 바꾼다."""
    column = max(cell_len(name) for name, _ in entries)
    room = width - column - 4
    lines = []
    for name, text in entries:
        if room < 20:  # 설명 열이 너무 좁으면 이름 아래로 내린다
            lines += ["  " + name, grouped([text], " ", width, "    ")]
            continue
        first, *rest = grouped([text], " ", room, "").split("\n")
        lines.append("  " + name + " " * (column - cell_len(name) + 2) + first)
        lines += [" " * (column + 4) + part for part in rest]
    return lines


class LocalizedGroup(TyperGroup):
    """`expandra`의 맨 위 명령. 도움말과 사용법 오류를 고른 언어로 낸다."""

    def get_help(self, ctx: typer.Context) -> str:
        width = ctx.terminal_width or shutil.get_terminal_size().columns
        options = []
        for param in self.get_params(ctx):
            if getattr(param, "hidden", False):
                continue
            name = " / ".join([*param.opts, *param.secondary_opts])
            if param.name == "help":
                options.append((name, t("ui.help.help")))
                continue
            if not getattr(param, "is_flag", False):
                name += " " + (getattr(param, "metavar", None) or t("ui.help.value"))
            options.append((name, getattr(param, "help", None) or ""))
        commands = []
        for name in self.list_commands(ctx):
            command = self.get_command(ctx, name)
            if command is None or command.hidden:
                continue
            commands.append((name, " ".join((command.help or "").split())))
        path = ctx.command_path
        lines = [
            grouped([t("collect.cli.usage", command=path)], " ", width, ""),
            grouped([self.help or ""], " ", width, ""),
            "",
            t("collect.cli.options_title"),
            *_table(options, width),
        ]
        if commands:
            each = t("collect.cli.command_help", command=path)
            lines += [
                "",
                t("collect.cli.commands_title"),
                *_table(commands, width),
                "",
                grouped([each], " ", width, ""),
            ]
        return "\n".join(lines)

    def resolve_command(self, ctx: typer.Context, args: list[str]):
        name = args[0] if args else ""
        if (
            args
            and not name.startswith("-")
            and not ctx.resilient_parsing
            and self.get_command(ctx, name) is None
        ):
            similar = get_close_matches(_typed(name), self.list_commands(ctx))
            raise NoSuchCommand(name, ctx, similar)
        return super().resolve_command(ctx, args)

    def make_context(self, info_name, args, parent=None, **extra):
        try:
            return super().make_context(info_name, args, parent, **extra)
        except click_errors.UsageError as exc:
            _fail(exc, info_name or "")

    def invoke(self, ctx: typer.Context):
        try:
            return super().invoke(ctx)
        except click_errors.UsageError as exc:
            path = " ".join(filter(None, [ctx.command_path, ctx.invoked_subcommand]))
            _fail(exc, path)
        except (typer.Abort, EOFError):
            # 입력을 기다리다 Ctrl+C나 입력 끝을 만났다. 물음 줄 다음 줄에 알린다.
            typer.echo("\n" + t("collect.cli.aborted"), err=True)
            raise typer.Exit(1) from None
