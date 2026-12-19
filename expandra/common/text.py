"""화면 출력 정리(협업 문서 §4.4, §5.2 ⑦). 두 쪽의 화면 출력이 모두 쓴다."""

import re
import unicodedata

from rich.markup import escape

_ANSI = re.compile(
    r"""
      \x1b\[[0-?]*[ -/]*[@-~]            # CSI
    | \x1b\][^\x07\x1b]*(?:\x07|\x1b\\)  # OSC
    | \x1b[PX^_][^\x1b]*\x1b\\           # DCS, SOS, PM, APC
    | \x1b[@-Z\\-_]                      # 두 글자 ESC
    | \x9b[0-?]*[ -/]*[@-~]              # C1 CSI
    """,
    re.VERBOSE,
)

_KEEP = {"\n", "\t"}
_DROP_CATEGORIES = {"Cc", "Cf", "Cs"}


def strip_control(text: str) -> str:
    """ANSI 이스케이프, 제어 문자(줄바꿈 · 탭 제외), 서식 문자(Cf)를 지운다.

    `refine/clean.py`가 저장할 제목과 설명에 쓴다. 마크업은 건드리지 않는다.
    """
    text = _ANSI.sub("", text)
    return "".join(
        ch
        for ch in text
        if ch in _KEEP or unicodedata.category(ch) not in _DROP_CATEGORIES
    )


def for_terminal(text: str) -> str:
    """외부 텍스트를 터미널에 안전하게 보이도록 정리한다.

    ANSI 이스케이프, 제어 문자(줄바꿈 · 탭 제외), 서식 문자(Cf)를 지우고
    Rich 마크업을 이스케이프한다.
    """
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    return escape(strip_control(text))
