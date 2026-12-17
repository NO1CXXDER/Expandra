"""분야 사전 읽기(B). 형식은 협업 문서 §4.5. A가 HN 관련성 판정에 쓴다."""

import json
import logging
from importlib.resources import files

log = logging.getLogger(__name__)


def _empty() -> dict:
    return {"ai_keywords": [], "fields": {}}


def load_fields() -> dict:
    """data/fields.json을 읽는다. 읽기 실패 시 {"ai_keywords": [], "fields": {}}."""
    try:
        text = (
            files("expandra")
            .joinpath("data")
            .joinpath("fields.json")
            .read_text(encoding="utf-8")
        )
        data = json.loads(text)
    except (OSError, ValueError) as exc:
        log.warning("분야 사전을 읽지 못했습니다: %s", exc)
        return _empty()
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("ai_keywords"), list)
        or not isinstance(data.get("fields"), dict)
    ):
        log.warning("분야 사전 형식이 잘못되었습니다.")
        return _empty()
    return data
