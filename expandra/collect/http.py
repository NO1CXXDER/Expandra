"""HTTP 처리(A): 한도 · 재시도 · 안전한 검색어 · 오프라인 모드.

부트스트랩에는 `safe_query()`만 있다. 나머지는 수집기 작업 때 채운다.
"""

import getpass
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

MAX_QUERY_LEN = 50
_ALLOWED = re.compile(r"[A-Za-z0-9 .\-]+")


def _personal_strings() -> set[str]:
    names: set[str] = set()
    try:
        names.add(getpass.getuser())
    except Exception:  # 환경에 따라 사용자 이름을 못 읽을 수 있다
        pass
    try:
        names.add(Path.home().name)
    except Exception:
        pass
    # 길이와 관계없이 모두 검사한다. 1~2자 이름도 독립된 단어로 들어가면 막는다.
    return {n.strip().lower() for n in names if n and n.strip()}


def safe_query(text: str) -> str | None:
    """외부로 보낼 검색어를 검사한다(협업 문서 §5.1). 통과하지 못하면 None.

    통과 조건: 영문 · 숫자 · 공백 · `-` · `.`만 쓰고, 50자 이하이고,
    사용자 이름이나 홈 폴더 이름이 독립된 단어로 들어 있지 않다(길이와 관계없이 검사하고,
    `xylophone` 속의 `xy`처럼 다른 단어의 일부이면 통과). 경로(`/`, `\\`, `~`, `C:`)와
    이메일(`@`)은 허용 문자 검사에서 걸린다.
    """
    if not isinstance(text, str):
        return None
    query = text.strip()
    if not query or len(query) > MAX_QUERY_LEN or not _ALLOWED.fullmatch(query):
        log.warning("안전 검사를 통과하지 못한 검색어를 보내지 않습니다.")
        return None
    lowered = query.lower()
    for name in _personal_strings():
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", lowered):
            log.warning("사용자 정보가 든 검색어를 보내지 않습니다.")
            return None
    return query
