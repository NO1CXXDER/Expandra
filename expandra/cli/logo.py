"""대화형 메뉴 머리에 보이는 로고.

반칸 문자(▀ ▄ █)와 전경색만 쓴다. 배경색을 쓰지 않으므로 색이 꺼진 터미널에서도 모양이 남는다.
"""

from rich.table import Table
from rich.text import Text

# 한 줄은 (12칸 글자, 빈칸이 아닌 칸의 색을 왼쪽부터). 원본 그림을 가로 12 · 세로 12점으로 줄여
# 위아래 두 점을 한 칸에 담았다.
_ROWS = (
    ("▄███▄   ▄██▄", "607ed0 6b8ce6 7396f6 6989e1 607ed0 94e4ea 97e8ec 95e6ea 92e1e6"),
    (
        "▀███▀ ▄█████",
        "6685db 6b8ce6 7396f6 6989e1 6685db 80c2e9 8dd7f2 9bedff a0f5ff a2faff 91dee3",
    ),
    ("    ▄█████▀ ", "739de3 7cb5f3 85c6fe 8ad0fe 8fdafe 8edaf3 8fdbe6"),
    ("▀ ██████▀   ", "9890aa 6170c5 7c97f9 7ea0fa 7faafb 80b2fc 7db6f4 7ab7e6"),
    (
        "▄█████▀ ▄███",
        "5e50c4 736dee 797bf6 7a84f7 7b8cf8 768fed 7699e9 73b8ec 75bbef 79c2f7 6caddd",
    ),
    ("▀███▀   ▀██▀", "624ece 6f5ae7 7064ea 716ce8 7175e6 66a2d0 73b8eb 78c1f6 70b3e6"),
)
WIDTH = 12
HEIGHT = len(_ROWS)


def logo() -> Text:
    art = Text(no_wrap=True)
    for index, (chars, colors) in enumerate(_ROWS):
        color = iter(colors.split())
        if index:
            art.append("\n")
        for char in chars:
            art.append(char, style="" if char == " " else "#" + next(color))
    return art


def header() -> Table:
    """로고 옆에 이름을 세로 가운데로 놓는다."""
    grid = Table.grid(padding=(0, 2))
    grid.add_column(no_wrap=True)
    grid.add_column(vertical="middle")
    grid.add_row(logo(), Text("Expandra", style="bold"))
    return grid
