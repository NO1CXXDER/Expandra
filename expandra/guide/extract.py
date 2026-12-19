"""문서의 제목을 기준으로 설치 절과 실행 예시를 인용한다."""

import re
from dataclasses import dataclass

from markdown_it import MarkdownIt

from expandra.common.text import strip_control

SECTIONS = {
    "requirements": ("requirements", "dependencies", "prerequisites"),
    "install": ("installation", "install", "setup", "getting started"),
    "example": ("quick start", "usage", "example"),
    "verify": ("verify", "test", "check"),
}
_INVISIBLE = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef\u115f\u1160\u3164\uffa0]")
_MD = MarkdownIt("commonmark")


def clean(text: str) -> str:
    return _INVISIBLE.sub("", strip_control(text))


@dataclass(frozen=True)
class Excerpt:
    body: str
    removed: bool


def extract(body: str) -> dict[str, Excerpt]:
    """절 경계는 마크다운 파서로 찾는다. 코드의 들여쓰기와 줄바꿈을 보존한다."""
    sections = {}
    active = None
    depth = 0
    tokens = _MD.parse(body)
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.level == 0:
            level = int(token.tag[1:])
            heading = tokens[index + 1].content.strip(" *_:").casefold()
            title = " ".join(heading.split())
            section = next((k for k, names in SECTIONS.items() if title in names), None)
            if section or level <= depth:
                active = section
                depth = level
        elif active and token.type in {"fence", "code_block", "inline"}:
            if token.type == "inline":
                if tokens[index - 1].type == "heading_open":
                    continue
                content = "".join(
                    c.content
                    if c.type in {"text", "code_inline"}
                    else "\n"
                    if c.type in {"softbreak", "hardbreak"}
                    else ""
                    for c in token.children
                )
            else:
                content = token.content.removesuffix("\n")
            if content.strip():
                sections.setdefault(active, []).append(content)
    result = {}
    for key, parts in sections.items():
        raw = "\n".join(parts)
        cleaned = clean(raw)
        result[key] = Excerpt(cleaned, cleaned != raw)
    return result
