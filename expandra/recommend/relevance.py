"""관련성(B). A의 알림과 지표 갱신이 `filter_relevant()`를 부른다."""

import logging

log = logging.getLogger(__name__)


def filter_relevant(conn, tech_ids: list[int]) -> list[int]:
    """프로필의 분야 · 키워드와 맞고 필수 조건이 '충돌'이 아닌 기술만 돌려준다.

    부트스트랩의 빈 구현은 받은 목록을 그대로 돌려준다(협업 문서 §4.1의 3번).
    실제 구현에서는 프로필이 없거나 실패하면 []를 돌려주고 경고를 남긴다.
    """
    try:
        return list(tech_ids)
    except TypeError:
        log.warning("기술 ID 목록이 아닙니다: %r", type(tech_ids).__name__)
        return []
