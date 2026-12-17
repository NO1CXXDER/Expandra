"""UTC 시각 도구(협업 문서 §4.1의 5번, §4.4).

DB에는 `YYYY-MM-DDTHH:MM:SSZ` 형식의 UTC 문자열로 저장한다.
"""

import logging
import os
import re
from datetime import UTC, datetime

log = logging.getLogger(__name__)

UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_INTERVAL = re.compile(r"([1-9][0-9]{0,5})([mh])")


def format_utc(dt: datetime) -> str:
    """datetime을 DB 저장 형식으로 바꾼다. 시간대가 없으면 UTC로 본다."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime(UTC_FORMAT)


def now_utc() -> str:
    """지금 시각. 환경 변수 EXPANDRA_NOW가 있으면 그 값을 쓴다(시험용)."""
    fixed = os.environ.get("EXPANDRA_NOW")
    if fixed:
        parsed = parse_utc(fixed)
        if parsed is not None:
            return format_utc(parsed)
        log.warning("EXPANDRA_NOW 형식이 잘못되어 실제 시각을 씁니다.")
    return format_utc(datetime.now(UTC))


def parse_utc(ts: str) -> datetime | None:
    """ISO 8601 문자열을 UTC datetime으로 읽는다. 형식이 틀리면 None과 경고."""
    try:
        dt = datetime.fromisoformat(ts.strip())
    except (AttributeError, TypeError, ValueError):
        log.warning("시각 형식이 잘못되었습니다: %r", ts)
        return None
    if dt.tzinfo is None:
        log.warning("시간대가 없는 시각입니다: %r", ts)
        return None
    try:
        return dt.astimezone(UTC)
    except OverflowError:
        log.warning("표현할 수 없는 시각입니다: %r", ts)
        return None


def parse_interval(text: str) -> int | None:
    """탐색 주기(`15m`, `2h`)를 분으로 바꾼다. 형식이 틀리면 None.

    `init`(기본 탐색 주기)과 `watch --interval`이 같은 형식으로 검사하도록 함께 쓴다(§3.1, §3.2).
    """
    if not isinstance(text, str):
        return None
    match = _INTERVAL.fullmatch(text.strip())
    if match is None:
        return None
    value = int(match.group(1))
    return value * 60 if match.group(2) == "h" else value
