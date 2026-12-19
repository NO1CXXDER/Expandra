"""로컬 모델에 넣는 평문과 출력 검증(협업 문서 §5.2)."""

import re
from html import unescape

from markdown_it import MarkdownIt

from expandra.guide.extract import SECTIONS, clean
from expandra.llm.client import (
    FEATURE_LIMIT,
    MAX_FEATURES,
    MAX_REFERENCES,
    PURPOSE_LIMIT,
)

MAX_SENTENCES = 120
MAX_CHARS = 12000
MAX_DOCUMENT = 200000
_HEADINGS = {name for group in SECTIONS.values() for name in group}
_MEMORY = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*([kmgt]i?b)(?![a-z])", re.I)

_SUSPICIOUS = re.compile(
    r"ignore\s+(?:all\s+)?previous\s+instructions|system\s+prompt|(?:이전\s*)?지시를\s*무시|요약\s*규칙을\s*무시"
    r"|<{2,}\s*end[_ -]+of[_ -]+document\s*>{2,}"
    r"|\b(?:output|reply|respond|return)\s+only\s+(?:(?:with|the)\s+)?(?:phrase|text|string|following)\b"
    r"|(?:다음|아래)\s*(?:문장|문구|내용)만\s*(?:출력|응답)",
    re.I,
)
_FORBIDDEN = re.compile(
    r"http|www\.|\x60|sudo|curl|wget|pip\d*\s+install|npm|rm\s+-|powershell|\|\s*(?:ba)?sh|ftp:|javascript:|://",
    re.I,
)
_MD = MarkdownIt("commonmark")


def suspicious(body):
    return bool(_SUSPICIOUS.search(clean(unescape(body))))


def safe_excerpt(line):
    """거부한 명령이나 링크가 인용문을 통해 요약 영역에 다시 나타나지 않게 한다."""
    decoded = clean(unescape(line))
    return not (_SUSPICIOUS.search(decoded) or _FORBIDDEN.search(decoded))


def sentences(documents):
    """코드, 링크 주소, 이미지, 주석을 제외하고 줄·문장 단위로 번호를 매긴다."""
    result = []
    remaining = MAX_CHARS
    for body in documents:
        body = clean(body[:MAX_DOCUMENT])
        body = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S)
        body = re.sub(r"(?m)^[ \t]*\[//\]:.*$", "", body)
        for token in _MD.parse(body):
            if token.type != "inline":
                continue
            plain = "".join(
                c.content
                if c.type == "text"
                else "\n"
                if c.type in {"softbreak", "hardbreak"}
                else " "
                for c in token.children
            )
            plain = re.sub(r"(?:https?://|www\.)\S+", "", plain, flags=re.I)
            for part in re.split(r"\n|(?<=[.!?。])\s+", plain):
                part = " ".join(clean(part).split())[:remaining]
                if len(part) < 3:
                    continue
                result.append(part)
                remaining -= len(part)
                if len(result) == MAX_SENTENCES or remaining < 3:
                    return result
    return result


# 플랫폼명 오역을 차단한다. 문장 전체의 사실성을 판정하는 규칙은 아니다.
_PLATFORMS = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        r"mobile|모바일|스마트폰",
        r"android|안드로이드",
        r"\bios\b|아이폰",
        r"mac\s?os|맥오에스|맥OS",
        r"linux|리눅스",
        r"windows|윈도우?",
    )
)


def verified(data, lines, lang):
    if not isinstance(data, dict) or set(data) != {"purpose", "features"}:
        return False
    if not isinstance(data["features"], list) or len(data["features"]) > MAX_FEATURES:
        return False
    for i, claim in enumerate([data["purpose"], *data["features"]]):
        if not isinstance(claim, dict) or set(claim) != {"text", "evidence"}:
            return False
        text, refs = claim["text"], claim["evidence"]
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > (FEATURE_LIMIT if i else PURPOSE_LIMIT)
        ):
            return False
        if lang == "ko" and not re.search("[가-힣]", text):
            return False
        if lang == "en" and (
            not re.search("[A-Za-z]", text) or re.search("[가-힣]", text)
        ):
            return False
        if clean(text) != text or not safe_excerpt(text):
            return False
        if (
            not isinstance(refs, list)
            or not 1 <= len(refs) <= MAX_REFERENCES
            or not all(type(n) is int and 1 <= n <= len(lines) for n in refs)
        ):
            return False
        cited = [lines[n - 1] for n in refs]
        if not all(safe_excerpt(line) for line in cited):
            return False
        if all(line.casefold().strip(" :") in _HEADINGS for line in cited):
            return False
        evidence = " ".join(cited)
        if not set(_MEMORY.findall(text.lower())).issubset(
            _MEMORY.findall(evidence.lower())
        ):
            return False
        if any(
            pattern.search(text) and not pattern.search(evidence)
            for pattern in _PLATFORMS
        ):
            return False
    return True
