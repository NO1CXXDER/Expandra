"""README와 모델 카드에서 기술별 실행 조건을 확인한다(협업 문서 §3.2)."""

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from itertools import groupby

from markdown_it import MarkdownIt


class Status(StrEnum):
    MATCH = "match"
    CONFLICT = "conflict"
    CHECK = "check"


@dataclass(frozen=True)
class Evidence:
    item_id: int
    source: str
    kind: str
    line: int
    rule: str
    quote: str
    status: Status


@dataclass(frozen=True)
class Condition:
    status: Status
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True)
class Requirements:
    tech_id: int
    os: Condition
    memory: Condition
    accelerator: Condition
    remote_api: Condition
    # HF item_id별 16비트 가중치 추정치. 실행에 필요한 최소 RAM과 구별한다.
    estimated_bytes: dict[int, int]

    @property
    def excluded(self) -> bool:
        return any(
            c.status == Status.CONFLICT
            for c in (self.os, self.memory, self.accelerator, self.remote_api)
        )


@dataclass(frozen=True)
class _Environment:
    os: str
    memory_gb: int
    accelerator: str
    allow_remote_api: int


_INSTALL = re.compile(r"^(?:installation|install|setup|getting started)\b", re.I)
_SKIP = re.compile(
    r"\b(?:optional(?:ly)?|training|fine[- ]?tuning|benchmarks?|comparison)\b", re.I
)
_OS = r"(?:mac\s?os|apple silicon|windows|linux)"
# 지원하는 세 OS까지만 묶어 긴 반복 입력에서도 탐색 범위를 제한한다.
_OS_LIST = rf"{_OS}(?:(?:, *(?:(?:and|or) )?| (?:and|or) |/){_OS}){{0,2}}"
_ONLY = re.compile(
    rf"\b({_OS_LIST}) only\b|\bonly (?:supports?|works? on) ({_OS_LIST})\b", re.I
)
_UNSUPPORTED = re.compile(rf"\bnot supported on ({_OS_LIST})\b", re.I)
_PLATFORM = re.compile(rf"\b{_OS}\b", re.I)
_RAM = re.compile(
    r"\b(?:at least|minimum|requires?)[: ]+([0-9]{1,6}(?:\.[0-9]+)?) *GB (?:of )?(?:RAM|memory)\b",
    re.I,
)
# 최소량 뒤의 별도 권장량과 스왑 조건은 부정·권장 여부를 볼 때만 제외한다.
# 근거 인용에는 조건을 포함한 원문을 남긴다.
_RAM_NOTE = re.compile(
    r"\b(RAM|memory)\b\s*"
    r"(?:without swap\b|\(\s*\d+(?:\.\d+)?\s*GB(?: (?:of )?(?:RAM|memory))? recommended\s*\))",
    re.I,
)
_GPU = re.compile(
    r"\b(?:requires? (?:an? )?(?:nvidia )?(?:gpu|cuda)|cuda (?:is )?required)\b",
    re.I,
)
_DEVICES = {
    "none": re.compile(r"\bcpu\b", re.I),
    "apple": re.compile(r"\b(?:cpu|mps|metal|apple silicon)\b", re.I),
    "nvidia": re.compile(r"\b(?:cpu|cuda)\b", re.I),
}
_KEY = re.compile(r"\b(?:[a-z]+_API_KEY|api key (?:is )?required)\b", re.I)
_NEGATIVE = re.compile(
    r"\b(?:not|never|no|without|unsupported|unnecessary|doesn[’']t|don[’']t|isn[’']t)\b",
    re.I,
)
# 부정·선택 표현이 같은 줄의 독립된 다른 조건을 지우지 않게 절을 나눈다.
_CLAUSE = re.compile(
    r"(?<=[.!?;])\s+|,?\s+(?:but|however)\s+"
    r"|(?:,\s+|\s+and\s+)(?=(?:no|not|without|optional|requires?|minimum|"
    r"(?:does|do|is)(?: not|n[’']t)|"
    r"at least|api key|[a-z]+_api_key|[0-9]+\s*gb|cpu (?:inference|is supported))\b)",
    re.I,
)
_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([a-z]+_API_KEY)\s*=", re.I)
_MARKDOWN = MarkdownIt("commonmark")


def _sentences(body: str) -> Iterator[tuple[int, str, bool]]:
    """설치 절은 같은 깊이 이상의 다음 제목까지다. 링크 주소, 이미지와 주석은 읽지 않는다."""
    sections: dict[int, str] = {}
    heading = 0
    for token in _MARKDOWN.parse(body):
        if token.type == "heading_open":
            heading = int(token.tag[1:])
            sections = {k: v for k, v in sections.items() if k < heading}
            continue
        if token.type == "heading_close":
            heading = 0
            continue
        if not token.map:
            continue
        if token.type in ("fence", "code_block"):
            # 코드 예시의 내용은 판정하지 않는다. 환경 변수 선언은 이름만 읽는다.
            if not any(_SKIP.search(title) for title in sections.values()):
                start = token.map[0] + (2 if token.type == "fence" else 1)
                for line, raw in enumerate(token.content.splitlines(), start):
                    if (key := _ASSIGNMENT.match(raw)) and not _SKIP.search(raw):
                        yield line, key[1], False
            continue
        if token.type != "inline":
            continue
        parts = []
        for child in token.children or ():
            if child.type in ("text", "code_inline"):
                parts.append(child.content)
            elif child.type in ("softbreak", "hardbreak"):
                parts.append("\n")
            elif child.type in ("html_inline", "image"):
                parts.append(" ")
        text = "".join(parts)
        if heading:
            sections[heading] = text.strip()
        if any(_SKIP.search(title) for title in sections.values()):
            continue
        install = any(_INSTALL.search(title) for title in sections.values())
        for line, raw in enumerate(text.splitlines(), token.map[0] + 1):
            for sentence in _CLAUSE.split(" ".join(raw.split())):
                if not sentence or _SKIP.search(sentence):
                    continue
                # 다른 조건과 키 할당이 한 문장에 있어도 값은 근거에 포함하지 않는다.
                if key := _KEY.search(sentence):
                    if re.match(r"\s*[:=]", sentence[key.end() :]):
                        sentence = sentence[: key.end()]
                yield line, sentence, install


def _platforms(text: str) -> set[str]:
    names = (s.lower() for s in _PLATFORM.findall(text))
    return {n if n in ("windows", "linux") else "macos" for n in names}


def _rules(
    env: _Environment, text: str, install: bool
) -> Iterator[tuple[str, str, bool, str]]:
    """조건, 규칙, 사용자 환경 충족 여부, 인용할 근거를 돌려준다."""
    unsupported = _UNSUPPORTED.search(text)
    if unsupported and env.os in _platforms(unsupported[1]):
        yield "os", "unsupported", False, text
    ram_text = _RAM_NOTE.sub(r"\1", text)
    if not _NEGATIVE.search(ram_text) and not re.search(
        r"\brecommended\b", ram_text, re.I
    ):
        for minimum in _RAM.finditer(ram_text):
            yield "memory", "minimum_ram", float(minimum[1]) <= env.memory_gb, text
    if _NEGATIVE.search(text):
        return

    only = _ONLY.search(text)
    if only:
        yield "os", "only", env.os in _platforms(only[1] or only[2]), text
    elif install and env.os in _platforms(text):
        yield "os", "installation", True, text

    alternative = re.search(
        r"\bor (?:an? )?(?:cpu|mps|metal|apple silicon)\b", text, re.I
    )
    if _GPU.search(text) and not alternative:
        # §3.2는 일반 GPU 필수 표현도 NVIDIA 조건으로 정의한다.
        yield "accelerator", "requires_gpu", env.accelerator == "nvidia", text
    elif _DEVICES[env.accelerator].search(text):
        yield "accelerator", "device_support", True, text

    if key := _KEY.search(text):
        # 할당된 값은 인용하지 않는다.
        yield "remote_api", "api_key", bool(env.allow_remote_api), key[0]


def _condition(evidence: list[Evidence]) -> Condition:
    # 서로 모순되는 근거도 함께 반환한다. 추측으로 제외하지 않는다.
    states = {e.status for e in evidence}
    return Condition(
        states.pop() if len(states) == 1 else Status.CHECK, tuple(evidence)
    )


def _estimate(extra: str) -> int | None:
    try:
        metadata = json.loads(extra)
    except ValueError:
        return None
    params = metadata.get("params") if isinstance(metadata, dict) else None
    return params * 2 if type(params) is int and params > 0 else None


def _evaluate(
    tech_id: int, env: _Environment, rows: Iterable[sqlite3.Row]
) -> Requirements:
    evidence = {name: [] for name in ("os", "memory", "accelerator", "remote_api")}
    estimates = {}
    for row in rows:
        source = row["source"]
        if source == "huggingface" and (size := _estimate(row["extra"])):
            estimates[row["id"]] = size
        if not row["body"]:
            continue
        for line, text, install in _sentences(row["body"]):
            for name, rule, matches, quote in _rules(env, text, install):
                evidence[name].append(
                    Evidence(
                        row["id"],
                        source,
                        row["kind"],
                        line,
                        rule,
                        quote,
                        Status.MATCH if matches else Status.CONFLICT,
                    )
                )
    return Requirements(
        tech_id,
        _condition(evidence["os"]),
        _condition(evidence["memory"]),
        _condition(evidence["accelerator"]),
        _condition(evidence["remote_api"]),
        estimates,
    )


def check_requirements(
    conn: sqlite3.Connection, tech_ids: Iterable[int]
) -> dict[int, Requirements]:
    """지정한 기술의 소속 문서만 읽는다. 프로필이나 기술이 없으면 결과에 넣지 않는다.

    결과는 호출 중에만 사용한다. CLI는 원문 인용을 출력하기 직전에 for_terminal()로 정리한다.
    """
    ids = list(dict.fromkeys(tech_ids))
    if not ids:
        return {}
    row = conn.execute(
        "SELECT os, memory_gb, accelerator, allow_remote_api FROM profile WHERE id=1"
    ).fetchone()
    if row is None:
        return {}
    env = _Environment(*row)
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    results = {}
    # SQLite 바인딩 수 제한보다 작은 단위로 묶어 조회한다.
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        marks = ",".join("?" for _ in batch)
        rows = cursor.execute(
            f"""
            SELECT i.tech_id, i.id, i.source, i.extra, d.kind, d.body
            FROM item AS i LEFT JOIN document AS d ON d.item_id = i.id
              AND ((i.source='github' AND d.kind='readme')
                OR (i.source='huggingface' AND d.kind='model_card'))
            WHERE i.tech_id IN ({marks}) ORDER BY i.tech_id, i.id
        """,
            batch,
        )
        for tech_id, group in groupby(rows, key=lambda r: r["tech_id"]):
            results[tech_id] = _evaluate(tech_id, env, group)
    return {k: results[k] for k in ids if k in results}
