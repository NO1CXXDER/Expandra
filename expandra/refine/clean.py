"""제목과 설명 정제(A). 협업 문서 §3.1 "정제".

제목과 설명에만 쓴다. README와 모델 카드 원문은 건드리지 않는다(§4.1의 6번).
"""

import re

from expandra.common.text import strip_control

TITLE_MAX = 200
SUMMARY_MAX = 1000

# 이보다 긴 입력은 먼저 자른다. 어차피 위 길이에서 자르므로 결과가 달라지는 일은 거의 없다.
_INPUT_MAX = 5_000

# 낱말을 나누는 태그는 공백으로, 나머지는 빈 문자열로 바꾼다.
_BLOCK_TAGS = (
    "address|article|aside|blockquote|body|br|center|dd|details|div|dl|dt|figcaption|figure|"
    "footer|form|h[1-6]|head|header|hr|html|li|main|nav|ol|option|p|pre|section|summary|table|tbody|"
    "td|tfoot|th|thead|tr|ul"
)
_INLINE_TAGS = (
    "a|abbr|audio|b|bdi|bdo|big|button|canvas|cite|code|data|del|dfn|em|embed|font|i|iframe|"
    "img|input|ins|kbd|label|link|mark|math|meta|noscript|object|picture|q|rp|rt|ruby|s|samp|"
    "script|select|small|source|span|strike|strong|style|sub|sup|svg|textarea|time|title|tt|"
    "u|var|video|wbr"
)
# 이름을 아는 HTML 태그만 지운다. `List<T>`나 `a < b` 같은 글은 남긴다.
_BLOCK = re.compile(rf"</?(?:{_BLOCK_TAGS})(?:[\s/][^<>]*)?>", re.IGNORECASE)
_INLINE = re.compile(rf"</?(?:{_INLINE_TAGS})(?:[\s/][^<>]*)?>", re.IGNORECASE)
_SPACES = re.compile(r"\s+")


def drop_comments(text: str) -> str:
    """HTML 주석을 지운다. 닫히지 않은 주석은 끝까지 주석으로 본다."""
    parts = []
    pos = 0
    while True:
        start = text.find("<!--", pos)
        if start < 0:
            parts.append(text[pos:])
            return "".join(parts)
        parts.append(text[pos:start])
        end = text.find("-->", start + 4)
        if end < 0:
            return "".join(parts)
        pos = end + 3


def _clean(text: str | None, limit: int) -> str:
    if not isinstance(text, str):
        return ""
    # 보이지 않는 문자를 먼저 지운다. 태그 이름 사이에 숨기면 태그로 보이지 않기 때문이다.
    text = drop_comments(strip_control(text[:_INPUT_MAX]))
    while True:  # 지운 자리에 새 태그가 생길 수 있다(`<<b>b>`)
        stripped = _INLINE.sub("", _BLOCK.sub(" ", text))
        if stripped == text:
            break
        text = stripped
    return _SPACES.sub(" ", text).strip()[:limit].rstrip()


def clean_title(text: str | None, fallback: str) -> str:
    """제목. 정제하고 남는 것이 없으면 `fallback`(출처의 고유 ID)을 쓴다."""
    return _clean(text, TITLE_MAX) or fallback[:TITLE_MAX]


def clean_summary(text: str | None) -> str | None:
    """설명. 정제하고 남는 것이 없으면 None."""
    return _clean(text, SUMMARY_MAX) or None
