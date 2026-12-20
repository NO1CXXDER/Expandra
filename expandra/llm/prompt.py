"""근거 문장의 구조를 읽고 번호와 미리 정한 표현만 지시에 사용한다."""

import re

NUMBERED = re.compile(r"^\[([1-9][0-9]{0,2})\] (.+)$", re.M)
TASK_LIST = re.compile(
    r"\bneural network models? for [^.;]{0,130}\b(?:named entity recognition|text classification)\b"
    r"[^.;]{0,90}[,;] (?:and )?multi[- ]task learning with pre[- ]?trained transformers?\b",
    re.I,
)
PASSAGE_ALTERNATIVES = re.compile(
    r"\b(?:one|first)\b[^.;]{0,70}\b(?:on|uses?) the same (?:retrieved )?passages?\b"
    r"[^.;]{0,90}\b(?:other|second) (?:can|may) use different passages? per token\b",
    re.I,
)
EXCLUSIVE_BASIS = re.compile(
    r"(?<!not )\b(?:based|rel(?:y|ies|ying)) (?:solely|exclusively|only) on\b", re.I
)
ATTENTION_ONLY = re.compile(
    r"(?<!not )\b(?:solely|exclusively|only) (?:on )?(?:self[- ])?attention\b", re.I
)
OMITTED_LAYERS = re.compile(
    r"\b(?:dispensing with|without) (?:recurrence and convolutions?|convolutions? and recurrence)\b",
    re.I,
)
COMPONENT_INTRO = re.compile(
    r"\b(?:offers?|provides?|includes?|has|consists of) "
    r"(?:the following|two|three|four|five|\d+) (?:core |main )?components?\s*[:：]$",
    re.I,
)


def component_hint(numbered):
    """목록 도입부 대신 뒤따르는 실제 항목의 번호를 제시한다."""
    lines = NUMBERED.findall(numbered)
    for i, (heading, line) in enumerate(lines[:-1]):
        if not COMPONENT_INTRO.search(line):
            continue
        refs = []
        for n, body in lines[i + 1 : i + 3]:
            if body.endswith((":", "：")) or len(body.split()) < 3:
                break
            refs.append(f"[{n}]")
        if refs:
            return (
                f"\nEnd of document. [{heading}] is a list heading, not evidence. "
                f"For features, copy one short component name from each of {' and '.join(refs)}. "
                "Cite only the number of the line containing that component."
            )
    return ""


def exclusive_hint(numbered, contribution):
    """한 문장에 함께 나온 배제와 한정만 용도로 안내한다."""
    if contribution:
        for n, line in NUMBERED.findall(numbered):
            if n != contribution[1] or not OMITTED_LAYERS.search(line):
                continue
            basis = EXCLUSIVE_BASIS.search(line)
            if basis and re.match(r" attention\b", line[basis.end() :], re.I):
                return (
                    f"\n원문 끝. purpose는 [{n}]만 인용해 모델 이름과 구조를 한국어 한 문장으로 쓰세요."
                    " ‘순환과 합성곱 없이’와 ‘어텐션만’을 모두 포함하세요."
                    " ‘구조입니다.’로 문장을 끝내세요. 사용처, 연구 배경, 효과를 덧붙이지 마세요."
                    " text에는 번호를 넣지 마세요. features는 빈 배열로 두세요."
                )
    return ""
