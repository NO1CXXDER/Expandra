"""수집한 자료의 분야 판정. 검색 질의 확장과 별개로 원문에서 근거를 찾는다."""

import json
import re
import sqlite3
from collections.abc import Iterable
from functools import lru_cache

# 영문 키워드 뒤에서 흔히 쓰이는 조사만 허용한다. 조사 뒤에도 단어 경계가 필요하다.
_PARTICLE = r"(?:(?:에서|에게|으로|로|에|와|과|부터|까지)(?:는|도|만)?|은|는|이|가|을|를|의|도|만)?"


def _normalize(text: str) -> str:
    return " ".join(text.casefold().replace("-", " ").replace("_", " ").split())


@lru_cache(maxsize=512)
def _keyword_pattern(term: str) -> re.Pattern[str]:
    """영문 구문의 마지막 단어에만 규칙 복수형을 허용한다."""
    variants = [term]
    last = term.split()[-1]
    if last.isascii() and last.isalpha() and len(last) > 1:
        if last.endswith("y") and last[-2] not in "aeiou":
            variants.append(term[:-1] + "ies")
        elif last.endswith(("ch", "sh", "s", "x", "z")):
            variants.append(term + "es")
        else:
            variants.append(term + "s")
    alternatives = "|".join(map(re.escape, variants))
    return re.compile(rf"(?<!\w)(?:{alternatives}){_PARTICLE}(?!\w)")


def _matches_any(texts: Iterable[str], keyword: str) -> bool:
    term = _normalize(keyword)
    if not term:
        return False
    pattern = _keyword_pattern(term)
    return any(pattern.search(text) for text in texts)


def matches_keyword(text: str, keyword: str) -> bool:
    """단어 단위로 비교한다. 'awesome_llm'과 'LLM을'에서 llm을 찾고 storage에서 rag를 제외한다."""
    return _matches_any((_normalize(text),), keyword)


def _unique_fields(fields: dict, key: str, codes: Iterable[str]) -> set[str]:
    result = set()
    for code in {v.casefold() for v in codes if v}:
        owners = [
            name
            for name, field in fields.items()
            if any(v.casefold() == code for v in field[key])
        ]
        if len(owners) == 1:
            result.add(owners[0])
    return result


def match_fields(
    catalog: dict,
    source: str,
    *,
    title: str,
    tags: Iterable[str] = (),
    pipeline_tag: str | None = None,
    summary: str | None = None,
) -> set[str]:
    """load_fields()로 한 번 읽은 사전을 여러 자료에 재사용한다.

    여러 분야에 공통인 작업이나 분류는 단독 근거로 쓰지 않는다. 제목·태그의
    키워드와 고유한 출처별 분류를 보고, GitHub는 설명의 키워드도 본다.
    """
    fields = catalog["fields"]
    labels = tuple(tags)
    if source == "huggingface":
        # 작업 코드를 일반 키워드로 다시 읽으면 공통 작업도 특정 분야로 오인한다.
        tasks = {
            code.casefold() for field in fields.values() for code in field["hf_tasks"]
        }
        task = (pipeline_tag or "").strip()
        task_codes = (task,) if task else labels
        labels = tuple(label for label in labels if label.casefold() not in tasks)
    texts = [_normalize(text) for text in (title, *labels)]
    if source == "github" and summary:
        texts.append(_normalize(summary))
    result = {
        name
        for name, field in fields.items()
        if any(_matches_any(texts, keyword) for keyword in field["keywords"])
    }
    if source in {"github", "huggingface"}:
        # HF 모델 태그에도 분야를 특정할 수 있는 토픽(예: quantization)이 있다.
        result.update(_unique_fields(fields, "github_topics", labels))
    if source == "huggingface":
        # 대표 작업이 없을 때만 태그에서 분야를 특정할 수 있는 작업명을 찾는다.
        result.update(_unique_fields(fields, "hf_tasks", task_codes))
    if source == "arxiv":
        result.update(_unique_fields(fields, "arxiv_categories", labels))
    return result


def classify_item(
    catalog: dict, item: sqlite3.Row
) -> tuple[frozenset[str], tuple[str, ...]]:
    """성장 비교와 개인화에서 같은 방식으로 저장된 항목의 분야와 태그를 읽는다."""
    try:
        raw = json.loads(item["tags"])
    except ValueError:
        raw = []
    tags = tuple(t for t in raw if isinstance(t, str)) if isinstance(raw, list) else ()
    try:
        extra = json.loads(item["extra"])
    except ValueError:
        extra = {}
    pipeline = extra.get("pipeline_tag") if isinstance(extra, dict) else None
    fields = match_fields(
        catalog,
        item["source"],
        title=item["title"],
        tags=tags,
        pipeline_tag=pipeline if isinstance(pipeline, str) else None,
        summary=item["summary"],
    )
    return frozenset(fields), tags
