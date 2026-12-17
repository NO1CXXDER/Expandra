"""프로필과 검색 용어(B). A의 수집기가 `search_terms()`를 부른다.

부트스트랩의 빈 구현은 프로필을 읽지 않고, 기본 수집 분야와 ai_keywords의 용어만
돌려준다(협업 문서 §4.1의 3번). 프로필 분야와 사용자 키워드는 B가 채운다.
"""

import logging

from expandra.data.fields import load_fields

log = logging.getLogger(__name__)

TERM_KEYS = ("github_topics", "hf_tasks", "keywords")


def _add(target: list[str], values) -> None:
    if not isinstance(values, list):
        return
    for value in values:
        if isinstance(value, str):
            term = value.strip().lower()
            if term and term not in target:
                target.append(term)


def search_terms(conn) -> dict[str, list[str]]:
    """수집에 쓸 검색 용어. 키는 "github_topics", "hf_tasks", "keywords".

    소문자, 중복 제거, 순서는 기본 수집 분야 → 프로필 분야 → 사용자 키워드("keywords"에만)
    → ai_keywords("keywords"에만). 프로필이 없거나 실패하면 기본 수집 분야와
    ai_keywords의 용어만 돌려준다.
    """
    terms: dict[str, list[str]] = {key: [] for key in TERM_KEYS}
    try:
        fields = load_fields()
        for field in fields["fields"].values():
            if isinstance(field, dict) and field.get("default") is True:
                for key in TERM_KEYS:
                    _add(terms[key], field.get(key))
        _add(terms["keywords"], fields["ai_keywords"])
    except Exception as exc:
        # 상대 쪽이 부르는 함수는 예외를 밖으로 던지지 않는다(§4.1의 2번).
        log.warning("검색 용어를 만들지 못했습니다: %s", exc)
    return terms
