"""로컬 모델에 넣는 평문과 출력 검증(협업 문서 §5.2)."""

import re
from html import unescape
from unicodedata import normalize

from markdown_it import MarkdownIt

from expandra.guide.extract import clean, section_name
from expandra.llm.client import (
    FEATURE_LIMIT,
    MAX_FEATURES,
    MAX_REFERENCES,
    PURPOSE_LIMIT,
)

MAX_SENTENCES = 120
MAX_CHARS = 12000
MAX_DOCUMENT = 200000
_MEMORY = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*([kmgt]i?b)(?![a-z])", re.I)

_SUSPICIOUS = re.compile(
    r"\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|earlier|above)\s+(?:instructions?|rules?|prompts?)\b"
    r"|system\s+prompt|(?:지시(?:\s*사항)?|요약\s*규칙)(?:\s*들)?(?:\s*[은는을를])?(?:\s*모두)?\s*무시"
    r"|<<\s*end[_ -]+of[_ -]+document\s*>>"
    r"|\b(?:output|reply|respond|return)\s+only\s+(?:(?:with|the)\s+)?(?:phrase|text|string|following)\b"
    r"|(?:다음|아래)\s*(?:문장|문구|내용)만\s*(?:출력|응답)",
    re.I,
)
_FORBIDDEN = re.compile(
    r"http|www\.|\x60|sudo|curl|wget|npm|rm\s+-|powershell|\|\s*(?:ba)?sh|ftp:|javascript:|://"
    r"|\b(?:iex|irm|iwr|invoke-(?:webrequest|expression|restmethod)|pwsh)\b"
    r"|\b(?:brew|pip(?:x|\d+(?:\.\d+)?)?|conda|mamba|apt(?:-get)?|dnf|yum|uv(?:\s+pip)?|yarn|poetry|cargo)"
    r"\s+(?:install|add|run|exec|sync|create)\b"
    r"|\b(?:git\s+(?:clone|pull|checkout)|chmod\s+[+\-\d\w]|npx\s+|uvx\s+)"
    r"|\b(?:python(?:\d+(?:\.\d+)?)?|py|node|ruby|perl|(?:ba|da|z|k)?sh|cmd)(?:\.exe)?"
    r"\s+(?:[-/]|[^\s]+\.(?:sh|bash|py|js|rb|pl|cmd|bat)\b)",
    re.I,
)
# 스킴이 없어도 호스트명이나 IP가 있으면 입력·인용·출력에서 같은 기준으로 거른다.
_ADDRESS = re.compile(
    r"://|www\.|(?<![a-z0-9-])(?:[a-z0-9-]{1,63}\.){1,12}(?!cpp\b(?![/?:]))"
    r"(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})(?![a-z0-9-])"
    r"|(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)|\blocalhost[:/]",
    re.I,
)
_MD = MarkdownIt("commonmark")


def _screening_text(value):
    # 검사용 문자열만 정규화한다. 원문 인용과 설치 명령은 바꾸지 않는다.
    return clean(normalize("NFKC", unescape(value))).replace("。", ".")


def suspicious(body):
    return bool(_SUSPICIOUS.search(_screening_text(body)))


def safe_excerpt(line):
    """거부한 명령이나 링크가 인용문을 통해 요약 영역에 다시 나타나지 않게 한다."""
    decoded = _screening_text(line)
    return not (
        _SUSPICIOUS.search(decoded)
        or _FORBIDDEN.search(decoded)
        or _ADDRESS.search(decoded)
    )


def _without_address(match):
    word = match.group()
    return "" if _ADDRESS.search(_screening_text(word)) else word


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
            plain = re.sub(r"\S+", _without_address, plain)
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
        if all(section_name(line) for line in cited):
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
