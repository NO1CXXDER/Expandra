"""문서의 제목을 기준으로 설치 절과 실행 예시를 인용한다."""

import re
from dataclasses import dataclass
from html import unescape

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
_HTML_HEADING = re.compile(r" {0,3}<h([1-6])(?:\s+[^>]*)?>(.*?)</h\1>\s*", re.I)
_TITLES = {title: section for section, names in SECTIONS.items() for title in names}


def clean(text: str) -> str:
    return _INVISIBLE.sub("", strip_control(text))


def section_name(heading: str) -> str | None:
    """장식과 번호를 제외하고, 같은 절의 이름을 묶은 제목까지 인식한다."""
    title = " ".join(clean(unescape(heading)).casefold().split()).strip(" *_:")
    title = re.sub(r"^[\W_]*(?:\d+(?:\.\d+)*[.)]\s*)?", "", title).strip(" *_")
    names = re.split(r"\s*(?:&|/|\band\b)\s*", title)
    section = _TITLES.get(names[0])
    return section if all(_TITLES.get(name) == section for name in names) else None


def _html_heading(state, start, end, silent):
    """한 줄짜리 HTML 제목만 인식한다. 코드 블록과 주석은 파서에 맡긴다."""
    if state.is_code_block(start):
        return False
    match = _HTML_HEADING.fullmatch(
        state.src[state.bMarks[start] : state.eMarks[start]]
    )
    if not match:
        return False
    if not silent:
        state.line = start + 1
        tag = "h" + match[1]
        state.push("heading_open", tag, 1).map = [start, state.line]
        state.push("inline", "", 0).content = match[2]
        state.push("heading_close", tag, -1)
    return True


_MD.block.ruler.before(
    "html_block", "html_heading", _html_heading, {"alt": ["paragraph", "reference"]}
)


@dataclass(frozen=True)
class Excerpt:
    parts: tuple[tuple[bool, str], ...]
    removed: bool

    @property
    def body(self) -> str:
        return "\n".join(content for _, content in self.parts)


def extract(body: str) -> dict[str, Excerpt]:
    """절 경계는 마크다운 파서로 찾는다. 코드의 들여쓰기와 줄바꿈을 보존한다."""
    sections = {}
    active = None
    depth = 0
    pending = {}
    tokens = _MD.parse(body)
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.level == 0:
            level = int(token.tag[1:])
            section = section_name(tokens[index + 1].content)
            if section or level <= depth:
                active = section
                depth = level
                pending.clear()
            else:
                # 본문이 없는 소제목은 다음 운영체제의 명령에 붙이지 않는다.
                pending = {k: v for k, v in pending.items() if k < level}
        elif active and token.type in {"fence", "code_block", "inline"}:
            if token.type == "inline":
                content = "".join(
                    c.content
                    if c.type in {"text", "code_inline"}
                    else "\n"
                    if c.type in {"softbreak", "hardbreak"}
                    else ""
                    for c in token.children
                )
                prev = tokens[index - 1]
                if prev.type == "heading_open":
                    level = int(prev.tag[1:])
                    if prev.level == 0 and level > depth and content.strip():
                        pending[level] = "#" * level + " " + content
                    continue
            else:
                content = token.content.removesuffix("\n")
            if content.strip():
                parts = sections.setdefault(active, [])
                parts.extend((False, title) for title in pending.values())
                pending.clear()
                parts.append((token.type != "inline", content))
    result = {}
    for key, parts in sections.items():
        cleaned = tuple((code, clean(content)) for code, content in parts)
        result[key] = Excerpt(cleaned, cleaned != tuple(parts))
    return result
