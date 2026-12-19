"""화면 문자열(협업 문서 §4.6). 담당은 B이고, A의 명령과 알림도 쓴다.

문자열 파일은 `i18n/<언어>/collect.json`(A)과 `i18n/<언어>/ui.json`(B)이다.
형식은 중첩 없는 JSON 객체 하나이고, 키는 파일 이름으로 시작한다.
"""

import json
import logging
from importlib.resources import files

log = logging.getLogger(__name__)

LANGS = ("ko", "en")
SOURCE_NAMES = {
    "github": "GitHub",
    "huggingface": "Hugging Face",
    "arxiv": "arXiv",
    "hackernews": "Hacker News",
}
_FILES = ("collect.json", "ui.json")

_lang = "ko"
_cache: dict[str, dict[str, str]] = {}


def set_lang(lang: str) -> None:
    """화면 언어를 정한다. "ko" 또는 "en"이고, 그 밖의 값은 "ko"."""
    global _lang
    _lang = lang if lang in LANGS else "ko"


def get_lang() -> str:
    return _lang


def _strings(lang: str) -> dict[str, str]:
    if lang not in _cache:
        merged: dict[str, str] = {}
        for name in _FILES:
            try:
                path = files("expandra").joinpath("i18n").joinpath(lang).joinpath(name)
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log.warning(
                    "문자열 파일을 읽지 못했습니다: %s/%s (%s)", lang, name, exc
                )
                continue
            if not isinstance(data, dict):
                log.warning("문자열 파일 형식이 잘못되었습니다: %s/%s", lang, name)
                continue
            merged.update({k: v for k, v in data.items() if isinstance(v, str)})
        _cache[lang] = merged
    return _cache[lang]


def t(key: str, **kwargs) -> str:
    """키에 맞는 문자열을 고른 언어로 돌려준다.

    고른 언어에 없으면 다른 언어의 값을, 둘 다 없으면 키 문자열을 돌려준다.
    자리표시자가 맞지 않으면 채우지 않은 템플릿을 돌려주고 경고를 남긴다.
    """
    template = None
    for lang in (_lang, *(other for other in LANGS if other != _lang)):
        template = _strings(lang).get(key)
        if template is not None:
            break
    if template is None:
        return key
    try:
        return template.format(**kwargs)
    except Exception as exc:  # 자리표시자 오류는 종류가 많다. 밖으로 던지지 않는다.
        log.warning("문자열 자리표시자가 맞지 않습니다: %s (%s)", key, exc)
        return template
