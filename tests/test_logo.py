"""대화형 메뉴의 로고. 넉넉한 화면에서만 보이고 기존 명령의 출력에는 나오지 않는다."""

import re

import pytest
from rich.cells import cell_len
from rich.console import Console
from typer.testing import CliRunner

from expandra import cli
from expandra.cli import logo, menu
from expandra.i18n import set_lang, t

BLOCKS = "▀▄█"


ROWS = [chars + logo._GAP + word for (chars, _), word in zip(logo._ICON, logo._WORD)]


def render(console, action="trends", configured=True):
    with console.capture() as capture:
        console.print(menu._panel(action, configured, 3, *console.size))
    return capture.get()


def test_logo_rows_match_their_colors():
    assert (logo.WIDTH, logo.HEIGHT) == (50, 4) and len(logo._WORD) == logo.HEIGHT
    for (chars, colors), word in zip(logo._ICON, logo._WORD, strict=True):
        assert len(chars) == 8 and set(chars + word) <= set(BLOCKS + " ")
        assert len(colors.split()) == len(chars.replace(" ", ""))
        assert len(word) == len(logo._WORD[0])
    assert logo.logo().plain.splitlines() == ROWS


# 이름 글자의 점 그림. 한 칸이 위아래 두 점이므로 4줄이 8행이 된다.
WORD_PIXELS = """
.......................................
####........................#..........
#....#..#.###...##..###...###.#.##..##.
###..#..#.#..#....#.#..#.#..#.##......#
#.....##..#..#..###.#..#.#..#.#.....###
#....#..#.#..#.#..#.#..#.#..#.#....#..#
####.#..#.###...###.#..#..###.#.....###
..........#............................
""".split()


def test_word_spells_expandra():
    halves = {" ": "..", "▀": "#.", "▄": ".#", "█": "##"}
    pixels = []
    for row in logo._WORD:
        pixels += ["".join(halves[char][half] for char in row) for half in (0, 1)]
    assert pixels == WORD_PIXELS


def test_icon_art_is_the_reviewed_one():
    assert [chars for chars, _ in logo._ICON] == [
        "███  ▄██",
        " ▀▄▄███▀",
        "█████▀▄▄",
        "███▀  ██",
    ]


@pytest.mark.parametrize("lang", ["ko", "en"])
# Windows의 옛 콘솔에서는 Rich가 폭을 한 칸 줄여 쓰므로 경계보다 한 칸 넓게 잡는다.
@pytest.mark.parametrize("size", [(80, 24), (53, 20), (120, 40)])
@pytest.mark.parametrize("configured", [True, False])
def test_roomy_terminal_shows_logo_above_the_whole_menu(lang, size, configured):
    set_lang(lang)
    console = Console(width=size[0], height=size[1], color_system=None)
    for name in menu._ACTIONS:
        lines = render(console, name, configured).splitlines()
        assert len(lines) <= console.height
        assert max(map(cell_len, lines)) <= console.width
        assert [line.rstrip() for line in lines[: logo.HEIGHT]] == [
            row.rstrip() for row in ROWS
        ]
        body = "\n".join(lines[logo.HEIGHT :])
        assert "❯ " + t("ui.menu." + name) in body and "Enter" in body
        for other in menu._ACTIONS:
            assert t("ui.menu." + other) in body


@pytest.mark.parametrize("size", [(80, 19), (51, 30), (32, 7), (80, 14)])
def test_tight_terminal_keeps_the_menu_without_logo(size):
    set_lang("ko")
    console = Console(width=size[0], height=size[1], color_system=None)
    out = render(console)
    assert not set(out) & set(BLOCKS)
    assert "❯ " + t("ui.menu.trends") in out


def sgr_kinds(output):
    """출력의 SGR 코드를 전경색(fg) · 배경색(bg) · 그 밖(other)으로 나눈다."""
    kinds = set()
    for params in re.findall(r"\x1b\[([0-9;]*)m", output):
        codes = [int(code or 0) for code in params.split(";")]
        while codes:
            code = codes.pop(0)
            if code in (38, 48):
                # 38;5;n 또는 38;2;r;g;b. 뒤따르는 값은 색 번호라서 건너뛴다.
                del codes[: 2 if codes[:1] == [5] else 4]
            if code == 38 or 30 <= code <= 37 or 90 <= code <= 97:
                kinds.add("fg")
            elif code == 48 or 40 <= code <= 47 or 100 <= code <= 107:
                kinds.add("bg")
            else:
                kinds.add("other")
    return kinds


def test_logo_keeps_its_shape_without_color_and_uses_no_background():
    plain = render(Console(width=80, height=24, color_system=None))
    assert "\x1b" not in plain and "█" in plain
    # Rich는 처음 계산한 색 코드를 프로세스 안에서 재사용한다. 어떤 색 체계로 나오든
    # 전경색만 쓰는지를 본다.
    for system in ("standard", "256", "truecolor"):
        colored = render(
            Console(width=80, height=24, color_system=system, force_terminal=True)
        )
        kinds = sgr_kinds(colored)
        assert "fg" in kinds and "bg" not in kinds


@pytest.mark.parametrize(
    "args", [[], ["--help"], ["--lang", "en"], ["trends", "--help"], ["sync", "--help"]]
)
def test_commands_and_help_print_no_logo(args):
    set_lang(cli.decide_lang(args))
    app = cli.create_app()
    cli.register_commands(app)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0
    assert not set(result.output) & set(BLOCKS)
