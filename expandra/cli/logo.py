"""대화형 메뉴 머리에 보이는 로고. 작은 아이콘 옆에 이름을 쓴다.

아이콘은 반칸 문자(▀ ▄ █)와 전경색만 쓴다. 배경색을 쓰지 않으므로 색이 꺼진 터미널에서도
모양이 남는다.
"""

from rich.text import Text

# 아이콘 한 줄은 (6칸 글자, 빈칸이 아닌 칸의 색을 왼쪽부터). 원본 그림을 가로 6 · 세로 6점으로
# 줄여 위아래 두 점을 한 칸에 담았다.
_ICON = (
    ("██ ▄██", "6888e0 6f92f0 85cae7 97e8f1 93e3e7"),
    ("▄▄██▀ ", "7e7998 7287e5 79a5f0 83c0fb 8fd9f8"),
    ("██▀ ██", "685ad8 7473ef 7a8ff5 70b3e5 72b6e9"),
)
NAME = "Expandra"
_GAP = "  "
WIDTH = len(_ICON[0][0]) + len(_GAP) + len(NAME)
HEIGHT = len(_ICON)


def logo() -> Text:
    """아이콘 가운데 줄 옆에 이름을 놓는다."""
    art = Text(no_wrap=True)
    for index, (chars, colors) in enumerate(_ICON):
        color = iter(colors.split())
        if index:
            art.append("\n")
        for char in chars:
            art.append(char, style="" if char == " " else "#" + next(color))
        if index == HEIGHT // 2:
            art.append(_GAP)
            art.append(NAME, style="bold")
    return art
