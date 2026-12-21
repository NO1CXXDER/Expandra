"""대화형 메뉴 머리에 보이는 로고. 아이콘 옆에 이름을 점 글꼴로 쓴다.

반칸 문자(▀ ▄ █)와 전경색만 쓴다. 배경색을 쓰지 않으므로 색이 꺼진 터미널에서도 모양이 남는다.
"""

from rich.text import Text

# 아이콘 한 줄은 (8칸 글자, 빈칸이 아닌 칸의 색을 왼쪽부터). 원본 그림을 가로 8 · 세로 8점으로
# 줄여 위아래 두 점을 한 칸에 담았다.
_ICON = (
    ("███  ▄██", "6787de 7396f7 6989e2 98e9f7 9cf0f5 91dfe4"),
    (" ▀▄▄███▀", "6f91ef 5875b1 7db2f5 86c9fa 90dbfe 92dff4 8fdbe1"),
    ("█████▀▄▄", "736dac 6b76da 7c94f8 7ea1fa 7ba9f2 7ab5e9 72b6e8 6aa9d9"),
    ("███▀  ██", "6754d7 7167eb 7272e9 7180e4 76bdf1 71b4e7"),
)
# 'Expandra'. 세로 8점 글꼴이다(대문자 6점, 소문자 5점, p의 꼬리 1점). 터미널의 기본 글자색을 쓴다.
_WORD = (
    "▄▄▄▄                        ▄          ",
    "█▄▄  █  █ █▀▀▄  ▀▀▄ █▀▀▄ ▄▀▀█ █▄▀▀  ▀▀▄",
    "█    ▄▀▀▄ █  █ ▄▀▀█ █  █ █  █ █    ▄▀▀█",
    "▀▀▀▀ ▀  ▀ █▀▀   ▀▀▀ ▀  ▀  ▀▀▀ ▀     ▀▀▀",
)
_GAP = "   "
WIDTH = len(_ICON[0][0]) + len(_GAP) + len(_WORD[0])
HEIGHT = len(_ICON)


def logo() -> Text:
    art = Text(no_wrap=True)
    for index, ((chars, colors), word) in enumerate(zip(_ICON, _WORD, strict=True)):
        color = iter(colors.split())
        if index:
            art.append("\n")
        for char in chars:
            art.append(char, style="" if char == " " else "#" + next(color))
        art.append(_GAP + word)
    return art
